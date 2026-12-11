"""Phase 3 Directing & Production Craft tests:
- Pillar A: Executable Director's Treatment (`director_treatment_v1`)
- Pillar B: Cinematography Craft v3.5 (`frame_within_frame_static`, `short_sided_tension_static`,
  `depth_layer_two_shot_static`) + Gate 3E `vertical_tilt_up_face_free` architectural roll calibration
- Pillar C: Performance Prose, Editorial Metronome, Post-Turn Reactions & Gate 9C (`directing_craft_audit_v1`)
- Pillar D: Spotted Score, True-Zero Silence Pockets & Per-Cut Sound Bridges (`sound_spotting_v1`)
"""
from __future__ import annotations

import json
import wave
from pathlib import Path

import cv2
import numpy as np

from muse_studio.core import cinema_grammar_v3 as cg3
from muse_studio.core import cinema_staging_v2 as cs2
from muse_studio.core import director_treatment as dt
from muse_studio.core import production_design as pd
from muse_studio.core.cinema_audio_engine import CinemaAudioEngine
from muse_studio.core.film_qc_engine import FilmQCEngine
from muse_studio.core.screenplay_compiler import ScreenplayCompiler


def _sample_bible(*, extra_rules: dict | None = None, treatment: dict | None = None) -> dict:
    wr = {
        "cinema_staging_v2": True,
        "cinema_camera_craft_v3": True,
        **(extra_rules or {}),
    }
    b = {
        "story_id": "phase3_craft_test",
        "film_title": "Phase 3 Craft Test",
        "world_rules": wr,
        "characters": [
            {
                "id": "CHAR_WALTER",
                "name": "Walter Mercer",
                "role": "retired elder",
                "axis_gaze": "looking screen-left",
                "anchor_image": "CHAR_WALTER.png",
                "look_verbatim": "78-year-old Black man, white mustache, gold-rimmed glasses, oatmeal cardigan.",
            },
            {
                "id": "CHAR_GAVIN",
                "name": "Gavin Mercer",
                "role": "nephew",
                "axis_gaze": "looking screen-right",
                "anchor_image": "CHAR_GAVIN.png",
                "look_verbatim": "42-year-old Black man, camel overcoat over black turtleneck.",
            },
            {
                "id": "CHAR_MIRIAM",
                "name": "Miriam Hollis",
                "role": "charge nurse",
                "axis_gaze": "looking screen-left",
                "anchor_image": "CHAR_MIRIAM.png",
                "look_verbatim": "49-year-old Black woman, low scrub bun, deep-navy scrubs.",
            },
        ],
        "locations": [
            {
                "id": "LOC_ROOM_214",
                "name": "Hospital Room 214",
                "archetype": "patient_room",
                "look_verbatim": "Dim night hospital patient room with single bed on left, sole olive armchair on right, rain window.",
                "bank_cast_locks": {"left": ["CHAR_GAVIN"], "right": ["CHAR_WALTER", "CHAR_MIRIAM"]},
            },
            {
                "id": "LOC_CORRIDOR",
                "name": "Hospital Wing Corridor",
                "archetype": "corridor",
                "look_verbatim": "Long quiet hospital wing corridor at night.",
            },
        ],
        "props_ledger": [],
    }
    if treatment is not None:
        b["director_treatment"] = treatment
    return b


def _read_wav_rms(path: Path, t0_s: float, t1_s: float) -> float:
    with wave.open(str(path), "rb") as wf:
        sr = wf.getframerate()
        ch = wf.getnchannels()
        raw = wf.readframes(wf.getnframes())
    arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    if ch > 1:
        arr = arr.reshape(-1, ch)
    i0 = max(0, int(round(t0_s * sr)))
    i1 = min(len(arr), int(round(t1_s * sr)))
    seg = arr[i0:i1]
    return float(np.sqrt(np.mean(seg ** 2))) if len(seg) > 0 else 0.0


def _write_vertical_tilt_test_video(out_path: Path, *, roll_deg_end: float = 0.0) -> Path:
    """Render a 640x360 vertical tilt-up past an architectural doorframe & moving central torso/door leaf."""
    W, H = 640, 360
    cw, ch = 800, 620
    canvas = np.full((ch, cw, 3), 72, dtype=np.uint8)
    # Non-aliasing architectural horizontal moldings & vertical doorframe jambs across the wall
    for y in (90, 210, 370, 510):
        cv2.line(canvas, (30, y), (cw - 30, y), (165, 160, 150), 3)
    for x in (90, 140, cw - 140, cw - 90):
        cv2.line(canvas, (x, 20), (x, ch - 20), (195, 188, 175), 4)
    # Distinct multi-color textured markers on outer corridor walls for non-aliased optical flow
    rng = np.random.default_rng(1211)
    for _ in range(180):
        px = int(rng.choice([int(rng.integers(45, 185)), int(rng.integers(cw - 185, cw - 45))]))
        py = int(rng.integers(30, ch - 30))
        col = tuple(int(c) for c in rng.integers(50, 225, size=3))
        cv2.rectangle(canvas, (px - 7, py - 7), (px + 7, py + 7), col, -1)

    vw = cv2.VideoWriter(str(out_path), cv2.VideoWriter_fourcc(*"mp4v"), 24.0, (W, H))
    assert vw.isOpened()
    try:
        n_fr = 72
        ox = (cw - W) // 2
        for fi in range(n_fr):
            u = fi / float(n_fr - 1)
            # Camera tilts UP -> crop window moves UP on tall canvas -> features shift DOWN (+Y) in frame
            oy = int(round((ch - H - 40) * (1.0 - u) + 20))
            frm = canvas[oy : oy + H, ox : ox + W].copy()
            # Draw moving central limb/door-panel parallax strictly inside center corridor [30%..70% W]
            arm_x = int(W * 0.42 + u * 35)
            cv2.rectangle(frm, (arm_x, 80), (arm_x + 90, 300), (45, 58, 92), -1)
            if abs(roll_deg_end) > 0.1:
                ang = u * roll_deg_end
                M = cv2.getRotationMatrix2D((W * 0.5, H * 0.5), ang, 1.0)
                frm = cv2.warpAffine(frm, M, (W, H), borderMode=cv2.BORDER_REFLECT)
            vw.write(frm)
    finally:
        vw.release()
    return out_path


# --------------------------------------------------------------------------- Pillar A: Director's Treatment Contract
def test_director_treatment_loader_precedence_and_contract_audits(tmp_path: Path) -> None:
    # 1. Precedence: story_bible["director_treatment"] > treatment.json > treatment.md
    (tmp_path / "treatment.md").write_text(
        '# Treatment\n```json\n{"treatment_version": 1, "theme": "from_md", "scenes": []}\n```\n',
        encoding="utf-8",
    )
    assert dt.load_director_treatment({}, project_dir=tmp_path)["theme"] == "from_md"
    (tmp_path / "treatment.json").write_text(
        json.dumps({"treatment_version": 1, "theme": "from_json", "scenes": []}),
        encoding="utf-8",
    )
    assert dt.load_director_treatment({}, project_dir=tmp_path)["theme"] == "from_json"
    assert dt.load_director_treatment({"director_treatment": {"theme": "from_bible"}}, project_dir=tmp_path)["theme"] == "from_bible"

    # 2. Bad treatment triggers flat value charge, unmotivated jump, motif errors, and early reserved device
    bad_treatment = {
        "treatment_version": 1,
        "scenes": [
            {"scene_id": "S01", "value_charge": "-", "intensity_start": 1, "intensity_end": 1},
            {"scene_id": "S02", "value_charge": "-", "intensity_start": 4, "intensity_end": 4},  # delta=3 without cause!
            {"scene_id": "S03", "value_charge": "-", "intensity_start": 4, "intensity_end": 5},  # 3rd flat '-'
            {"scene_id": "S04", "value_charge": "+", "intensity_start": 5, "intensity_end": 3},
        ],
        "motifs": [
            {"id": "M_SEAL", "payoff_scene": "S04"},  # missing plant -> HARD
            {"id": "M_BAD_ORD", "plant_scene": "S04", "payoff_scene": "S02"},  # plant after payoff -> HARD
            {"id": "M_NO_DEV", "plant_scene": "S01", "payoff_scene": "S04"},  # spans 3 scenes w/o develop -> WARN
            {"id": "M_ORPHAN", "plant_scene": "S01"},  # orphan plant -> WARN
        ],
        "reserved_devices": {
            "first_closeup": {"scene_id": "S04"},
            "first_dolly_push_in": "S04",
        },
    }
    shots = [
        {"shot_id": "SH1", "scene_id": "S01", "framing": "Close-Up", "lens_mm": 85},  # consumes first_closeup early!
        {"shot_id": "SH2", "scene_id": "S02", "framing": "Medium Shot", "lens_mm": 50, "camera_craft": {"technique": "dolly_push_in_slow"}},
    ]
    findings = dt.audit_director_treatment(bad_treatment, shots=shots)
    codes = {f["code"] for f in findings}
    assert "TREATMENT_FLAT_VALUE_CHARGE" in codes
    assert "TREATMENT_UNMOTIVATED_INTENSITY_JUMP" in codes
    assert "TREATMENT_MOTIF_PAYOFF_WITHOUT_PLANT" in codes
    assert "TREATMENT_MOTIF_ORDER_INVALID" in codes
    assert "TREATMENT_MOTIF_MISSING_DEVELOP" in codes
    assert "TREATMENT_MOTIF_ORPHAN_PLANT" in codes
    assert "TREATMENT_RESERVED_DEVICE_USED_EARLY" in codes

    # 3. Motivated treatment passes cleanly with 0 findings
    good_treatment = {
        "treatment_version": 1,
        "scenes": [
            {"scene_id": "S01", "value_charge": "+", "intensity_start": 1, "intensity_end": 2, "color_mood": "cinematic_neutral"},
            {"scene_id": "S02", "value_charge": "-", "intensity_start": 4.5, "intensity_end": 5, "jump_cause_beat": "B005_REVEAL"},
            {"scene_id": "S03", "value_charge": "+-", "intensity_start": 3, "intensity_end": 4},
            {"scene_id": "S04", "value_charge": "+", "intensity_start": 4, "intensity_end": 5},
        ],
        "motifs": [
            {"id": "M_SEAL", "plant_scene": "S01", "development_scenes": ["S02"], "payoff_scene": "S04"},
        ],
        "reserved_devices": {"first_closeup": "S04", "first_silence": "S04"},
    }
    good_shots = [
        {"shot_id": "SH1", "scene_id": "S01", "framing": "Wide Shot", "lens_mm": 35},
        {"shot_id": "SH4", "scene_id": "S04", "framing": "Close-Up", "lens_mm": 85, "music_cue": "drop_to_silence"},
    ]
    assert dt.audit_director_treatment(good_treatment, shots=good_shots) == []


def test_director_treatment_guidance_populates_unset_fields_and_respects_flag_off() -> None:
    tr = {
        "scenes": [
            {"scene_id": "S01", "value_charge": "-", "intensity_start": 5, "intensity_end": 5, "color_mood": "chiaroscuro_contrast", "sound_bridge_prelap_s": 0.65},
        ]
    }
    beats_off = [{"beat_id": "B01", "scene_id": "S01", "is_scene_turn": True, "dialogue": ""}]
    bible_off = _sample_bible(extra_rules={"director_treatment_v1": False}, treatment=tr)
    res_off = dt.apply_treatment_guidance(beats_off, bible_off)
    assert res_off["applied"] is False and "music_cue" not in beats_off[0]

    beats_on = [
        {"beat_id": "B01", "scene_id": "S01", "is_scene_turn": True, "dialogue": ""},
        {"beat_id": "B02", "scene_id": "S01", "lens_mm": 35, "music_cue": "enter"},  # authored overrides preserved
    ]
    bible_on = _sample_bible(extra_rules={"director_treatment_v1": True}, treatment=tr)
    res_on = dt.apply_treatment_guidance(beats_on, bible_on)
    assert res_on["applied"] is True and res_on["updated_beats"] == 2
    assert beats_on[0]["music_cue"] == "drop_to_silence"
    assert beats_on[0]["silence_pocket_s"] == 1.2
    assert beats_on[0]["color_mood"] == "chiaroscuro_contrast"
    assert beats_on[0]["sound_bridge_prelap_s"] == 0.65
    # Authored values untouched
    assert beats_on[1]["lens_mm"] == 35 and beats_on[1]["music_cue"] == "enter"


# --------------------------------------------------------------------------- Pillar B: Camera Craft v3.5 & Gate 3E Roll
def test_camera_craft_v3_5_profiles_resolve_stage_and_fail_closed() -> None:
    bible = _sample_bible()
    loc = bible["locations"][0]

    # Fail-closed unknown view_id rejected across all 3 new profiles
    for tech in ("frame_within_frame_static", "short_sided_tension_static", "depth_layer_two_shot_static"):
        bad_v = pd.resolve_craft_camera_view(loc, tech, "NONEXISTENT_VIEW_999")
        assert bad_v["supported"] is False

    # Valid staging across 15 beats (3 specialty = 20.0% <= 20% cap, non-adjacent)
    beats = []
    for i in range(1, 16):
        b = {
            "beat_id": f"B{i:03d}",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_ROOM_214",
            "time_of_day": "NIGHT",
            "characters_present": ["CHAR_GAVIN", "CHAR_WALTER", "CHAR_MIRIAM"],
            "speaker_id": "CHAR_GAVIN" if i % 2 else "CHAR_WALTER",
            "addressee": "CHAR_WALTER" if i % 2 else "CHAR_GAVIN",
            "dialogue": f"Line {i} stays brief.",
            "action_summary": "Steady poised exchange in Room 214.",
            "target_trim_duration_s": 3.5,
        }
        if i == 3:
            b["camera_craft"] = {
                "version": 3,
                "technique": "frame_within_frame_static",
                "view_id": "DOORWAY_JAMB_FRAME",
                "motivation": "Architectural entrapment through door jamb.",
            }
        elif i == 8:
            b["camera_craft"] = {
                "version": 3,
                "technique": "short_sided_tension_static",
                "view_id": "SHORT_SIDED_TENSION",
                "motivation": "Entrapment and pressure before ultimatum.",
            }
        elif i == 13:
            b["camera_craft"] = {
                "version": 3,
                "technique": "depth_layer_two_shot_static",
                "view_id": "DEPTH_FG_BG_TWO_SHOT",
                "motivation": "Foreground Walter with background witness Miriam in deep focus.",
            }
        beats.append(b)

    cn = {c["id"]: c["name"] for c in bible["characters"]}
    cs2.apply_cinema_staging_v2_pass(beats, bible, char_names=cn)

    b_fwf = next(x for x in beats if x.get("beat_id") == "B003")
    b_ss = next(x for x in beats if x.get("beat_id") == "B008")
    b_dl = next(x for x in beats if x.get("beat_id") == "B013")

    assert cg3.is_frame_within_frame(b_fwf) and "doorway jamb" in str(b_fwf.get("foreground_element") or "").lower()
    assert cg3.is_short_sided_tension(b_ss) and b_ss.get("look_room_grammar") == "short_sided_tension"
    assert cg3.is_depth_layer_two_shot(b_dl)
    assert len((b_dl.get("blocking") or {}).get("in_frame") or []) == 2
    assert set(((b_dl.get("blocking") or {}).get("z_depth") or {}).values()) == {"fore", "back"}

    v3_findings = cg3.audit_cinema_grammar_v3(beats, bible)
    hard_v3 = [f for f in v3_findings if f.get("severity") == "HARD"]
    assert hard_v3 == [], hard_v3


def test_gate_3e_vertical_tilt_up_roll_calibration_passes_level_and_rejects_dutch_roll(tmp_path: Path) -> None:
    shot_tilt = {
        "shot_id": "SHOT_TILT_TEST",
        "resolved_camera_craft": {
            "version": 3,
            "technique": "arrival_tilt_feet_to_hand",
            "direction": "up",
            "allow_native_motion": True,
        },
    }
    # 1. Level-horizon vertical tilt-up with moving central door/limb parallax -> roll <= 2.5 deg (ZERO roll defect)
    p_level = _write_vertical_tilt_test_video(tmp_path / "tilt_level.mp4", roll_deg_end=0.0)
    r_level = FilmQCEngine.analyze_camera_trajectory(p_level, shot_tilt, min_t=0.0, max_t=3.0)
    assert r_level["valid"] is True
    assert r_level["ty_cum_px"] > 10.0 and r_level["roll_max_deg"] <= 2.5, r_level
    assert not any("DEFECT_CAMERA_HORIZON_ROLL" in d for d in r_level["defects"]), r_level

    # 2. Real >= 8 deg camera Dutch roll during vertical tilt-up -> STILL CAUGHT by DEFECT_CAMERA_HORIZON_ROLL
    p_roll = _write_vertical_tilt_test_video(tmp_path / "tilt_dutch_8deg.mp4", roll_deg_end=8.0)
    r_roll = FilmQCEngine.analyze_camera_trajectory(p_roll, shot_tilt, min_t=0.0, max_t=3.0)
    assert r_roll["valid"] is True
    assert r_roll["roll_max_deg"] > 2.5, r_roll
    assert any("DEFECT_CAMERA_HORIZON_ROLL" in d for d in r_roll["defects"]), r_roll

    # 3. Re-verify real live arrival_4beat_pilot SHOT_003 (0.0..2.9s) when present on disk
    live_shot3 = Path(r"D:\film-work\_pilots\projects\arrival_4beat_pilot\verified_clips\SHOT_003_CH01.mp4")
    if live_shot3.is_file():
        r_live = FilmQCEngine.analyze_camera_trajectory(live_shot3, shot_tilt, min_t=0.0, max_t=2.9)
        assert r_live["roll_max_deg"] <= 2.5, r_live
        assert not any("DEFECT_CAMERA_HORIZON_ROLL" in d for d in r_live["defects"]), r_live


# --------------------------------------------------------------------------- Pillar C: Performance, Rhythm & Gate 9C
def test_directing_craft_audit_catches_unfilmable_prose_metronome_missing_reaction_and_gate9c() -> None:
    bible = _sample_bible(extra_rules={"directing_craft_audit_v1": True})
    shots = [
        {
            "shot_id": "S1",
            "scene_id": "S01",
            "location": "LOC_ROOM_214",
            "lens_mm": 50,
            "target_trim_duration_s": 3.5,
            "opening_state": "Walter sits quietly.",
            "action_summary": "Walter feels deeply betrayed and secretly wishes Gavin would leave.",
            "blocking": {"plate": "side_right", "in_frame": ["CHAR_WALTER", "CHAR_MIRIAM"]},
            "characters_present": ["CHAR_WALTER", "CHAR_MIRIAM"],
            "compiled_prompt": "50mm two-shot.",
        },
        # Identical plate multi-person axial jump-cut (<1.75x) -> Gate 9C HARD
        {
            "shot_id": "S2",
            "scene_id": "S01",
            "location": "LOC_ROOM_214",
            "lens_mm": 50,
            "target_trim_duration_s": 3.6,
            "is_scene_turn": True,
            "dialogue": "Sign the transfer papers now.",
            "action_summary": "Jaw tightens once as Gavin speaks.",
            "blocking": {"plate": "side_right", "in_frame": ["CHAR_WALTER", "CHAR_MIRIAM"]},
            "characters_present": ["CHAR_WALTER", "CHAR_MIRIAM"],
            "compiled_prompt": "50mm two-shot.",
        },
        # Cuts straight into spoken line after S2 turn with no reaction shot/hold -> WARN
        {
            "shot_id": "S3",
            "scene_id": "S01",
            "location": "LOC_ROOM_214",
            "lens_mm": 50,
            "target_trim_duration_s": 3.5,
            "dialogue": "No.",
            "action_summary": "Walter answers calmly.",
            "blocking": {"plate": "side_left", "in_frame": ["CHAR_GAVIN"]},
            "characters_present": ["CHAR_GAVIN"],
            "compiled_prompt": "50mm single.",
        },
        {
            "shot_id": "S4",
            "scene_id": "S01",
            "location": "LOC_ROOM_214",
            "lens_mm": 35,
            "target_trim_duration_s": 3.7,
            "action_summary": "Steady gaze.",
            "blocking": {"plate": "side_right", "in_frame": ["CHAR_WALTER"]},
            "characters_present": ["CHAR_WALTER"],
            "compiled_prompt": "35mm shot.",
        },
        {
            "shot_id": "S5",
            "scene_id": "S01",
            "location": "LOC_ROOM_214",
            "lens_mm": 50,
            "target_trim_duration_s": 3.6,
            "action_summary": "Steady gaze.",
            "blocking": {"plate": "side_left", "in_frame": ["CHAR_GAVIN"]},
            "characters_present": ["CHAR_GAVIN"],
            "compiled_prompt": "50mm shot.",
        },
    ]

    # Directing craft audit catches all 3 craft warnings
    craft_f = dt.audit_manifest_and_treatment(shots, bible)
    craft_codes = {f["code"] for f in craft_f}
    assert "CRAFT_UNFILMABLE_INTERNAL_PROSE" in craft_codes, craft_f
    assert "CRAFT_EDITORIAL_METRONOME" in craft_codes, craft_f
    assert "CRAFT_MISSING_POST_TURN_REACTION" in craft_codes, craft_f
    prose_item = next(f for f in craft_f if f["code"] == "CRAFT_UNFILMABLE_INTERNAL_PROSE")
    assert "jaw tightens" in prose_item["suggestion"]

    # Gate 9C in cinema_staging_v2 catches multi-person identical-plate axial jump cut
    cs2_f = cs2.audit_cinema_staging_v2(shots, bible)
    assert any(f["code"] == "CS2_AXIAL_JUMPCUT_MULTI_SUBJECT" and f["severity"] == "HARD" for f in cs2_f), cs2_f

    # Flag OFF -> zero Gate 9C / craft audit findings
    bible_off = _sample_bible(extra_rules={"directing_craft_audit_v1": False})
    assert dt.audit_manifest_and_treatment(shots, bible_off) == []
    assert not any(f["code"] == "CS2_AXIAL_JUMPCUT_MULTI_SUBJECT" for f in cs2.audit_cinema_staging_v2(shots, bible_off))


# --------------------------------------------------------------------------- Pillar D: Sound Spotting & Silence Pockets
def test_sound_spotting_v1_silence_before_entry_true_zero_pocket_and_per_cut_prelap(tmp_path: Path) -> None:
    timeline = [
        {"shot_id": "SH1", "start_s": 0.0, "duration_s": 2.0},
        {"shot_id": "SH2", "start_s": 2.0, "duration_s": 2.5},
        {"shot_id": "SH3", "start_s": 4.5, "duration_s": 2.5},
        {"shot_id": "SH4", "start_s": 7.0, "duration_s": 2.0},
    ]
    shots = [
        {"shot_id": "SH1", "location": "LOC_ROOM_214", "music_cue": "silent"},
        {"shot_id": "SH2", "location": "LOC_ROOM_214", "music_cue": "enter"},
        {"shot_id": "SH3", "location": "LOC_CORRIDOR", "music_cue": "drop_to_silence", "silence_pocket_s": 2.0, "sound_bridge_prelap_s": 0.85},
        {"shot_id": "SH4", "location": "LOC_CORRIDOR", "music_cue": "swell"},
    ]
    plan = CinemaAudioEngine.resolve_score_spotting_plan(timeline, shots)
    assert plan["active_spotting"] is True
    assert plan["per_location_prelaps"] == [0.85]
    assert (4.5, 6.5) in plan["silence_pockets"]

    # Build constant-tone test score WAV so amplitude measurement is exact
    sr = 48000
    t_arr = np.arange(int(9.0 * sr), dtype=np.float32) / float(sr)
    tone = 0.25 * np.sin(2.0 * np.pi * 220.0 * t_arr)
    raw_wav = tmp_path / "raw_score.wav"
    with wave.open(str(raw_wav), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        pcm = np.clip(np.stack([tone, tone], axis=1) * 32767.0, -32768, 32767).astype(np.int16)
        wf.writeframes(pcm.tobytes())

    out_wav = tmp_path / "spotted_score.wav"
    CinemaAudioEngine.apply_score_spotting_envelope(raw_wav, plan, out_wav, sr=sr)

    # 1. Silent before first `enter` cue (0.2s..1.7s -> RMS < 1e-6)
    assert _read_wav_rms(out_wav, 0.2, 1.7) < 1e-6
    # 2. Active during `enter` (2.5s..4.0s -> audible RMS > 0.12)
    assert _read_wav_rms(out_wav, 2.5, 4.0) > 0.12
    # 3. Strict true-zero 0.0 across `silence_pocket_s` (4.6s..6.4s -> RMS < 1e-6!)
    assert _read_wav_rms(out_wav, 4.6, 6.4) < 1e-6
    # 4. Swell re-entry after silence pocket (7.5s..8.8s -> louder than normal `enter`!)
    rms_enter = _read_wav_rms(out_wav, 2.5, 4.0)
    rms_swell = _read_wav_rms(out_wav, 7.5, 8.8)
    assert rms_swell > rms_enter * 1.08

    # 5. Per-cut ambience pre-lap builds cleanly without disturbing zero-prelap baseline
    amb_no = CinemaAudioEngine.build_scene_ambience_track(
        [(0.0, 4.5, "LOC_ROOM_214"), (4.5, 4.5, "LOC_CORRIDOR")],
        tmp_path / "amb_zero.wav",
        total_duration_s=9.0,
        pre_lap_s=0.0,
    )
    amb_pre = CinemaAudioEngine.build_scene_ambience_track(
        [(0.0, 4.5, "LOC_ROOM_214"), (4.5, 4.5, "LOC_CORRIDOR")],
        tmp_path / "amb_prelap.wav",
        total_duration_s=9.0,
        pre_lap_s=0.0,
        pre_lap_per_cut=plan["per_location_prelaps"],
    )
    assert amb_no.is_file() and amb_pre.is_file()
    assert amb_no.read_bytes() != amb_pre.read_bytes()


def test_sound_spotting_v1_end_to_end_master_assembler_preserves_me_stem_null_sum(tmp_path: Path) -> None:
    """End-to-end MasterAssembler integration with sound_spotting_v1=True preserves M&E stem null-sum & loudness."""
    import subprocess
    from muse_studio.core.master_assembler import MasterAssembler

    clips_dir = tmp_path / "clips"
    clips_dir.mkdir(parents=True)
    clips_by_shot = {}
    for idx, (sid, freq) in enumerate([("S01", 260), ("S02", 330), ("S03", 294)], start=1):
        mp4 = clips_dir / f"{sid}.mp4"
        subprocess.run(
            [
                "ffmpeg", "-y", "-v", "error",
                "-f", "lavfi", "-i", f"color=c=#3a3530:s=640x360:r=24:d=3.0",
                "-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=48000:duration=3.0",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-ac", "2", "-ar", "48000",
                "-af", "volume=0.15", str(mp4),
            ],
            check=True,
        )
        clips_by_shot[sid] = mp4

    bible = _sample_bible(extra_rules={"sound_spotting_v1": True, "editorial_continuity_v5": True})
    manifest = {
        "shots": [
            {"shot_id": "S01", "order": 1, "scene_id": "S01", "location": "LOC_ROOM_214", "duration_s": 3.0, "target_trim_duration_s": 2.5, "music_cue": "silent", "dialogue": "Stay calm."},
            {"shot_id": "S02", "order": 2, "scene_id": "S01", "location": "LOC_ROOM_214", "duration_s": 3.0, "target_trim_duration_s": 2.5, "music_cue": "enter", "dialogue": "We need to talk."},
            {"shot_id": "S03", "order": 3, "scene_id": "S02", "location": "LOC_CORRIDOR", "duration_s": 3.0, "target_trim_duration_s": 2.5, "music_cue": "drop_to_silence", "silence_pocket_s": 1.8, "sound_bridge_prelap_s": 0.6, "dialogue": "Not tonight."},
        ]
    }
    out_mp4 = tmp_path / "MASTER" / "final_spotted.mp4"
    rep = MasterAssembler.assemble_project(
        shots_manifest=manifest,
        clip_paths_by_shot=clips_by_shot,
        output_mp4=out_mp4,
        story_bible=bible,
        work_dir=tmp_path / "work",
        export_stems=True,
        enable_voice_timbre_lock=False,
        music_policy="score",
    )
    assert rep["success"] is True and out_mp4.is_file()
    assert rep.get("loudness_ok") is True, rep
    stems = rep.get("stems") or {}
    if "stem_ok" in stems:
        assert stems["stem_ok"] is True, stems
    elif "stem_ok" in rep:
        assert rep["stem_ok"] is True, rep
    spotting_rep = (rep.get("music_policy") or {}).get("sound_spotting") or {}
    assert spotting_rep.get("active_spotting") is True
    assert spotting_rep.get("per_location_prelaps") == [0.6]


# --------------------------------------------------------------------------- TechLead Review Regression Guards
def _write_sparse_line_tilt_video(out_path: Path, *, roll_deg_end: float = 0.0) -> Path:
    """Render a 640x360 vertical tilt-up with non-linear blob/dot texture (zero straight architectural lines)."""
    W, H = 640, 360
    cw, ch = 800, 620
    canvas = np.full((ch, cw, 3), 68, dtype=np.uint8)
    rng = np.random.default_rng(2026)
    for _ in range(220):
        px = int(rng.choice([int(rng.integers(45, 200)), int(rng.integers(cw - 200, cw - 45))]))
        py = int(rng.integers(30, ch - 30))
        rad = int(rng.integers(5, 13))
        col = tuple(int(c) for c in rng.integers(55, 220, size=3))
        cv2.circle(canvas, (px, py), rad, col, -1)

    vw = cv2.VideoWriter(str(out_path), cv2.VideoWriter_fourcc(*"mp4v"), 24.0, (W, H))
    assert vw.isOpened()
    try:
        n_fr = 72
        ox = (cw - W) // 2
        for fi in range(n_fr):
            u = fi / float(n_fr - 1)
            oy = int(round((ch - H - 40) * (1.0 - u) + 20))
            frm = canvas[oy : oy + H, ox : ox + W].copy()
            # Moving central silhouette parallax strictly in center [30%..70% W]
            cx = int(W * 0.45 + u * 28)
            cv2.ellipse(frm, (cx, 200), (42, 95), 0, 0, 360, (44, 52, 74), -1)
            if abs(roll_deg_end) > 0.1:
                ang = u * roll_deg_end
                M = cv2.getRotationMatrix2D((W * 0.5, H * 0.5), ang, 1.0)
                frm = cv2.warpAffine(frm, M, (W, H), borderMode=cv2.BORDER_REFLECT)
            vw.write(frm)
    finally:
        vw.release()
    return out_path


def test_techlead_m1_sound_spotting_prelap_works_when_assemble_fast_v1_false(tmp_path: Path) -> None:
    """MEDIUM 1 regression: MasterAssembler honors per-cut sound_bridge_prelap_s when assemble_fast_v1=False."""
    import subprocess
    from muse_studio.core.master_assembler import MasterAssembler

    clips_dir = tmp_path / "clips"
    clips_dir.mkdir(parents=True)
    clips_by_shot = {}
    for sid, freq in [("S01", 260), ("S02", 330)]:
        mp4 = clips_dir / f"{sid}.mp4"
        subprocess.run(
            [
                "ffmpeg", "-y", "-v", "error",
                "-f", "lavfi", "-i", "color=c=#3a3530:s=640x360:r=24:d=3.0",
                "-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=48000:duration=3.0",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-ac", "2", "-ar", "48000",
                "-af", "volume=0.12", str(mp4),
            ],
            check=True,
        )
        clips_by_shot[sid] = mp4

    bible = _sample_bible(extra_rules={"sound_spotting_v1": True, "assemble_fast_v1": False})

    def _run_with_prelap(tag: str, prelap: float) -> bytes:
        manifest = {
            "shots": [
                {"shot_id": "S01", "order": 1, "scene_id": "S01", "location": "LOC_ROOM_214", "duration_s": 3.0, "target_trim_duration_s": 2.5, "music_cue": "silent", "dialogue": "Stay."},
                {"shot_id": "S02", "order": 2, "scene_id": "S02", "location": "LOC_CORRIDOR", "duration_s": 3.0, "target_trim_duration_s": 2.5, "music_cue": "enter", "sound_bridge_prelap_s": prelap, "dialogue": "Go."},
            ]
        }
        wdir = tmp_path / f"work_{tag}"
        rep = MasterAssembler.assemble_project(
            shots_manifest=manifest,
            clip_paths_by_shot=clips_by_shot,
            output_mp4=tmp_path / f"out_{tag}.mp4",
            story_bible=bible,
            work_dir=wdir,
            export_stems=False,
            enable_voice_timbre_lock=False,
            music_policy="none",
        )
        assert rep["success"] is True, rep
        amb_wav = wdir / "audio" / "scene_ambience.wav"
        assert amb_wav.is_file()
        return amb_wav.read_bytes()

    assert _run_with_prelap("zero", 0.0) != _run_with_prelap("prelap", 1.15)


def test_techlead_m2_preflight_accepts_project_dir_for_treatment_json(tmp_path: Path) -> None:
    """MEDIUM 2 regression: validate_manifest_preflight loads <project_dir>/treatment.json via project_dir kwarg."""
    (tmp_path / "treatment.json").write_text(
        json.dumps(
            {
                "theme": "Dignity vs convenience",
                "scenes": [
                    {"scene_id": "S01", "value_start": "+", "value_end": "-", "intensity": 1},
                    {"scene_id": "S02", "value_start": "-", "value_end": "+", "intensity": 5},
                ],
                "motifs": [],
                "reserved_devices": {},
            }
        ),
        encoding="utf-8",
    )
    bible = _sample_bible(extra_rules={"director_treatment_v1": True})
    manifest = {
        "shots": [
            {"shot_id": "S1", "order": 1, "scene_id": "S01", "location": "LOC_ROOM_214", "lens_mm": 50, "compiled_prompt": "50mm room shot."},
            {"shot_id": "S2", "order": 2, "scene_id": "S02", "location": "LOC_CORRIDOR", "lens_mm": 50, "compiled_prompt": "50mm corridor shot."},
        ]
    }
    ok, issues_list = FilmQCEngine.validate_manifest_preflight(manifest, bible=bible, project_dir=tmp_path)
    assert ok is False
    issues = " ".join(str(x) for x in (issues_list or []))
    assert "TREATMENT_UNMOTIVATED_INTENSITY_JUMP" in issues, issues_list


def test_techlead_m3_sparse_line_vertical_tilt_passes_level_and_catches_dutch_roll(tmp_path: Path) -> None:
    """MEDIUM 3 regression: Sparse-line (non-linear texture) vertical tilt-up passes at 0 deg and fails at 4 & 6 deg roll."""
    shot_tilt = {
        "shot_id": "SHOT_SPARSE_TILT",
        "resolved_camera_craft": {
            "version": 3,
            "technique": "arrival_tilt_feet_to_hand",
            "direction": "up",
            "allow_native_motion": True,
        },
    }
    p_level = _write_sparse_line_tilt_video(tmp_path / "sparse_level.mp4", roll_deg_end=0.0)
    r_level = FilmQCEngine.analyze_camera_trajectory(p_level, shot_tilt, min_t=0.0, max_t=3.0)
    assert r_level["valid"] is True
    assert r_level["ty_cum_px"] > 10.0 and r_level["roll_max_deg"] <= 2.5, r_level
    assert not any("DEFECT_CAMERA_HORIZON_ROLL" in d for d in r_level["defects"]), r_level

    for deg in (4.0, 6.0):
        p_dutch = _write_sparse_line_tilt_video(tmp_path / f"sparse_dutch_{int(deg)}deg.mp4", roll_deg_end=deg)
        r_dutch = FilmQCEngine.analyze_camera_trajectory(p_dutch, shot_tilt, min_t=0.0, max_t=3.0)
        assert r_dutch["valid"] is True
        assert r_dutch["roll_max_deg"] > 2.5, r_dutch
        assert any("DEFECT_CAMERA_HORIZON_ROLL" in d for d in r_dutch["defects"]), r_dutch


def test_techlead_m4_swell_only_entry_and_enter_with_silence_pocket(tmp_path: Path) -> None:
    """MEDIUM 4 regression: swell-only first entry mutes prior shot, and enter+silence_pocket_s carves zero pocket."""
    timeline = [
        {"shot_id": "SH1", "start_s": 0.0, "duration_s": 2.0},
        {"shot_id": "SH2", "start_s": 2.0, "duration_s": 3.0},
    ]
    # 1. Swell-only first cue activates spotting and silences SH1
    shots_swell = [
        {"shot_id": "SH1", "location": "LOC_ROOM_214"},
        {"shot_id": "SH2", "location": "LOC_ROOM_214", "music_cue": "swell"},
    ]
    plan_s = CinemaAudioEngine.resolve_score_spotting_plan(timeline, shots_swell)
    assert plan_s["active_spotting"] is True

    sr = 48000
    t_arr = np.arange(int(5.0 * sr), dtype=np.float32) / float(sr)
    tone = 0.25 * np.sin(2.0 * np.pi * 220.0 * t_arr)
    raw_wav = tmp_path / "raw_m4.wav"
    with wave.open(str(raw_wav), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        pcm = np.clip(np.stack([tone, tone], axis=1) * 32767.0, -32768, 32767).astype(np.int16)
        wf.writeframes(pcm.tobytes())

    out_s = tmp_path / "out_swell_first.wav"
    CinemaAudioEngine.apply_score_spotting_envelope(raw_wav, plan_s, out_s, sr=sr)
    assert _read_wav_rms(out_s, 0.2, 1.7) < 1e-6
    assert _read_wav_rms(out_s, 2.5, 4.5) > 0.14

    # 2. `enter` cue paired with `silence_pocket_s` holds true zero during pocket then enters
    shots_ep = [
        {"shot_id": "SH1", "location": "LOC_ROOM_214", "music_cue": "silent"},
        {"shot_id": "SH2", "location": "LOC_ROOM_214", "music_cue": "enter", "silence_pocket_s": 1.2},
    ]
    plan_ep = CinemaAudioEngine.resolve_score_spotting_plan(timeline, shots_ep)
    assert (2.0, 3.2) in plan_ep["silence_pockets"]
    out_ep = tmp_path / "out_enter_pocket.wav"
    CinemaAudioEngine.apply_score_spotting_envelope(raw_wav, plan_ep, out_ep, sr=sr)
    assert _read_wav_rms(out_ep, 2.1, 3.1) < 1e-6
    assert _read_wav_rms(out_ep, 3.7, 4.8) > 0.12


def test_techlead_low1_low2_rack_focus_closeup_motif_scene_and_v35_post_compile_view_check() -> None:
    """LOW 1 & LOW 2 regression: rack_focus_static excluded from first_closeup, unknown motif scene warned,
    and post-compile audit_cinema_grammar_v3 rejects invalid view_id on v3.5 profiles."""
    bible = _sample_bible(
        extra_rules={"director_treatment_v1": True},
        treatment={
            "theme": "Trust",
            "scenes": [
                {"scene_id": "S01", "value_start": "+", "value_end": "-", "intensity": 2},
                {"scene_id": "S02", "value_start": "-", "value_end": "+", "intensity": 3},
            ],
            "motifs": [
                {"name": "clipboard", "plant_scene": "S01", "develop_scene": "S99_MISSING", "payoff_scene": "S02"},
            ],
            "reserved_devices": {"first_closeup": "S02"},
        },
    )
    shots = [
        {
            "shot_id": "S1",
            "scene_id": "S01",
            "location": "LOC_ROOM_214",
            "lens_mm": 85,
            "shot_size": "MS",
            "resolved_camera_craft": {"version": 3, "technique": "rack_focus_static", "view_id": "RACK_FG_TO_BG"},
            "compiled_prompt": "85mm rack focus from foreground glass to Walter.",
        },
        {
            "shot_id": "S2",
            "scene_id": "S02",
            "location": "LOC_ROOM_214",
            "lens_mm": 50,
            "resolved_camera_craft": {"version": 3, "technique": "frame_within_frame_static", "view_id": "BOGUS_VIEW_ID"},
            "compiled_prompt": "50mm doorway shot.",
        },
    ]
    findings = dt.audit_manifest_and_treatment(shots, bible)
    codes = {f["code"] for f in findings}
    # rack_focus_static at 85mm must NOT trip first_closeup premature breach
    assert "TREATMENT_RESERVED_DEVICE_USED_EARLY" not in codes, findings
    assert "TREATMENT_MOTIF_UNKNOWN_SCENE" in codes, findings

    # Post-compile audit_cinema_grammar_v3 fails closed on bogus view_id for v3.5 profile
    v3_f = cg3.audit_cinema_grammar_v3(shots, bible)
    assert any(
        f.get("code") == "CGV3_INVALID_CRAFT_REQUEST" and f.get("shot_id") == "S2" and f.get("severity") == "HARD"
        for f in v3_f
    ), v3_f


