"""Tests for `genre_directing_v1`, DI genre looks, solo-reaction sanitizer fix, preflight RED guard,
empty_scene isolation, and addressee_v1 coverage checks.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from PIL import Image

from muse_studio import cli
from muse_studio.core import genre_directing as gd
from muse_studio.core import jl_speech as jl
from muse_studio.core import live_action_grammar as lag
from muse_studio.core import scene_grade as sg
from muse_studio.core.cinematic_camera_v2 import sanitize_absent_cast_touch
from muse_studio.core.master_assembler import MasterAssembler
from muse_studio.core.screenplay_compiler import ScreenplayCompiler


def _png(path: Path, rgb=(64, 48, 36)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (160, 90), rgb)
    for x in range(160):
        img.putpixel((x, x % 90), ((rgb[0] + x * 17) % 256, (rgb[1] + x * 31) % 256, (rgb[2] + x * 43) % 256))
    img.save(path, compress_level=0)
    return path


def _tea_room_bible(*, world_rules=None, genre="psychological_drama"):
    return {
        "project_title": "Genre Directing Unit",
        "genre": genre,
        "world_rules": dict(world_rules or {}),
        "characters": [
            {
                "id": "CHAR_MARA",
                "name": "Mara Vance",
                "anchor_image": "mara.png",
                "look_verbatim": "mid-30s woman with dark pinned hair and sharp hazel eyes",
                "axis_gaze": "looking screen-right",
            },
            {
                "id": "CHAR_KANE",
                "name": "Kane Mercer",
                "anchor_image": "kane.png",
                "look_verbatim": "50s man with silver-streaked hair and weathered square jaw",
                "axis_gaze": "looking screen-left",
            },
        ],
        "locations": [
            {
                "id": "LOC_ROOM",
                "name": "Tea Room",
                "look_verbatim": "dimly lit cedar tea room with rain-streaked window",
                "ambient_sound": "quiet rain against glass",
            }
        ],
    }


def test_genre_directing_flag_off_keeps_compile_untouched(tmp_path: Path) -> None:
    anchors = tmp_path / "anchors"
    _png(anchors / "mara.png")
    _png(anchors / "kane.png", (20, 40, 90))
    bible_off = _tea_room_bible(world_rules={"genre_directing_v1": False}, genre="psychological_drama")
    bible_none = _tea_room_bible(world_rules={}, genre="psychological_drama")
    beats = [
        {
            "beat_id": "B01",
            "chapter_id": "CH01",
            "location": "LOC_ROOM",
            "framing": "Close-up",
            "characters_present": ["CHAR_MARA"],
            "speaker": "Mara Vance",
            "dialogue": "You signed the transfer order.",
            "action_summary": "Mara watches Kane calmly, hands out of frame.",
        }
    ]
    m_off = ScreenplayCompiler.compile_shots(bible_off, beats, anchors_dir=anchors)
    m_none = ScreenplayCompiler.compile_shots(bible_none, beats, anchors_dir=anchors)
    assert m_off["shots"][0]["compiled_prompt"] == m_none["shots"][0]["compiled_prompt"]
    assert "Genre visual grammar" not in m_off["shots"][0]["compiled_prompt"]
    assert "genre_resolved" not in m_off["shots"][0]


def test_psychological_drama_cu_hoarding_aversion_and_prompt_compilation(tmp_path: Path) -> None:
    anchors = tmp_path / "anchors"
    _png(anchors / "mara.png")
    _png(anchors / "kane.png", (20, 40, 90))
    bible = _tea_room_bible(
        world_rules={"genre_directing_v1": True, "live_action_grammar_v1": True, "addressee_v1": True},
        genre="psychological_drama",
    )
    beats = [
        {
            "beat_id": "B01",
            "chapter_id": "CH01",
            "scene_id": "SC01",
            "location": "LOC_ROOM",
            "framing": "Close-up",
            "characters_present": ["CHAR_MARA"],
            "speaker": "Mara Vance",
            "addressee": "Kane Mercer",
            "dialogue": "You signed the order.",
            "subtext": "withholding proof while testing Kane",
            "action_summary": "Mara refuses to meet Kane's gaze, jaw tightening, hands out of frame.",
            "dramatic_intensity": 2.5,
        },
        {
            "beat_id": "B02",
            "chapter_id": "CH01",
            "scene_id": "SC01",
            "location": "LOC_ROOM",
            "framing": "Close-up",
            "characters_present": ["CHAR_KANE"],
            "dialogue": "",
            "is_scene_turn": True,
            "action_summary": "Kane silently watches Mara across the cedar table, his jaw tightening firmly, hands out of frame.",
            "dramatic_intensity": 5.0,
        },
    ]

    lag.apply_live_action_cinematography_pass(
        beats, bible, char_names={"CHAR_MARA": "Mara", "CHAR_KANE": "Kane"}
    )
    # Non-turn premature Close-up is hoarded/downgraded to MCU; true turn keeps Close-up + silence flag
    assert beats[0]["framing"] == "Medium Close-up"
    assert beats[0]["cu_hoarded_downgrade"] is True
    assert beats[0]["look_room_grammar"] == "off_axis_aversion"
    assert beats[1]["framing"] == "Close-up"
    assert beats[1]["silence_before_snap"] is True
    assert beats[1]["audio_rhythm_hint"] == "pensive_lingering"

    manifest = ScreenplayCompiler.compile_shots(bible, beats, anchors_dir=anchors, prompt_style="sixpart")
    s1, s2 = manifest["shots"]
    assert s1["genre_resolved"] == "psychological_drama"
    assert s1["audio_rhythm_hint"] == "pensive_lingering"
    assert "4.5:1 chiaroscuro" in s1["compiled_prompt"]
    assert "off-axis gaze" in s1["compiled_prompt"]
    assert "zero theatrical weeping" in s1["compiled_prompt"]
    # Regression guard: Kane watching Mara with 'hands out of frame' must NOT be collapsed to generic posture boilerplate!
    assert "his jaw tightening firmly" in s2["compiled_prompt"]


def test_martial_arts_action_4beat_decomposition_vector_and_prompts(tmp_path: Path) -> None:
    anchors = tmp_path / "anchors"
    _png(anchors / "mara.png")
    _png(anchors / "kane.png", (20, 40, 90))
    bible = _tea_room_bible(
        world_rules={"genre_directing_v1": True, "live_action_grammar_v1": True},
        genre="martial_arts_action",
    )
    combo_beat = {
        "beat_id": "B_DUEL",
        "chapter_id": "CH01",
        "scene_id": "SC02",
        "location": "LOC_ROOM",
        "characters_present": ["CHAR_MARA", "CHAR_KANE"],
        "action_summary": "Mara and Kane exchange blows with a spinning kick and rapid parry-counter flurry.",
        "dramatic_intensity": 4.5,
    }
    raw_warns = gd.audit_genre_craft([combo_beat], bible)
    assert any(w["class"] == "ACTION_COMBO_UNDECOMPOSED" for w in raw_warns)

    micro = gd.decompose_martial_arts_beat(
        combo_beat,
        attack_direction="screen-left -> screen-right",
        char_names={"CHAR_MARA": "Mara", "CHAR_KANE": "Kane"},
    )
    assert [m["shot_craft"] for m in micro] == [
        "combat_coiled_anticipation",
        "combat_single_vector_strike",
        "combat_impact_recoil_insert",
        "combat_standoff_breather",
    ]
    assert all(m["action_vector"] == "screen-left -> screen-right" for m in micro)
    assert not gd.audit_genre_craft(micro, bible)

    lag.apply_live_action_cinematography_pass(
        micro, bible, char_names={"CHAR_MARA": "Mara", "CHAR_KANE": "Kane"}
    )
    manifest = ScreenplayCompiler.compile_shots(bible, micro, anchors_dir=anchors)
    for sh in manifest["shots"]:
        assert sh["genre_resolved"] == "martial_arts_action"
        assert sh["audio_rhythm_hint"] == "staccato_impact"
        assert sh["color_mood"] == "action_kinetic"
        assert "screen-left -> screen-right" in sh["compiled_prompt"]
        assert "zero entangled extra limbs" in sh["compiled_prompt"]

    # Momentum reversal between strike & recoil must be caught by audit_genre_craft
    flipped = [dict(micro[1]), dict(micro[2], action_vector="screen-right -> screen-left")]
    flip_warns = gd.audit_genre_craft(flipped, bible)
    assert any(w["class"] == "ACTION_VECTOR_FLIP" for w in flip_warns)


def test_scene_grade_genre_looks_build_valid_filters() -> None:
    stats = (120.0, 120.0, 120.0, 120.0)
    for mood in ("noir_isolation", "action_kinetic"):
        assert sg.look_name(mood) == mood
        vf = MasterAssembler._build_di_grade_vf(stats, stats, mood, False, False, clip_dur=2.0, scene_grade=True)
        assert "maskedmerge" in vf


def test_sanitize_absent_cast_touch_preserves_solo_gaze_reaction_with_hands_out_of_frame() -> None:
    char_map = {
        "CHAR_MARA": {"id": "CHAR_MARA", "name": "Mara Vance"},
        "CHAR_KANE": {"id": "CHAR_KANE", "name": "Kane Mercer"},
    }
    raw = "Kane silently watches Mara across the dark cedar table, his jaw tightening firmly, hands out of frame."
    out = sanitize_absent_cast_touch(raw, in_frame_ids=["CHAR_KANE"], char_map=char_map, has_enter=False)
    assert out == raw

    # True absent-actor shoulder contact MUST still be caught
    touch = "Mara rests her hand on Kane's shoulder across the bench."
    touch_out = sanitize_absent_cast_touch(touch, in_frame_ids=["CHAR_KANE"], char_map=char_map, has_enter=False)
    assert "untouched" in touch_out.lower()


def test_empty_scene_addressee_and_preflight_red_conversion(tmp_path: Path) -> None:
    anchors = tmp_path / "assets" / "anchors"
    _png(anchors / "mara.png")
    _png(anchors / "kane.png", (20, 40, 90))
    bible = _tea_room_bible(
        world_rules={"addressee_v1": True, "strict_generability_preflight_v1": True},
        genre="psychological_drama",
    )
    beats = [
        {
            "beat_id": "B01_EMPTY_VO",
            "shot_id": "S01_EMPTY_VO",
            "chapter_id": "CH01",
            "location": "LOC_ROOM",
            "framing": "Wide Shot",
            "characters_present": [],
            "audio_mode": "HYBRID_VO",
            "speaker": "Mara Vance",
            "narration": "Nobody stepped inside before midnight.",
            "action_summary": "Steam curls steadily above the empty table.",
        },
        {
            "beat_id": "B02_DLG",
            "shot_id": "S02_DLG",
            "chapter_id": "CH01",
            "location": "LOC_ROOM",
            "framing": "Medium Two-Shot",
            "characters_present": ["CHAR_MARA", "CHAR_KANE"],
            "speaker": "Mara Vance",
            "dialogue": "We stay.",
            "action_summary": "Mara speaks steadily while facing Kane.",
        },
        {
            "beat_id": "B03_POUR_RED",
            "shot_id": "S03_POUR_RED",
            "chapter_id": "CH01",
            "location": "LOC_ROOM",
            "framing": "Medium Shot",
            "characters_present": ["CHAR_MARA"],
            "action_summary": "Mara lifts the kettle for a steady pour of hot tea into the cup.",
        },
    ]
    manifest = ScreenplayCompiler.compile_shots(bible, beats, anchors_dir=anchors)
    s_empty, s_dlg, _ = manifest["shots"]
    assert s_empty.get("empty_scene") is True
    assert s_empty["primary_character_id"] is None
    assert s_empty["anchor_ref"] == ""
    assert "mid-30s woman" not in s_empty["compiled_prompt"]
    assert s_dlg["addressee"] == "CHAR_KANE"

    cov_warns = ScreenplayCompiler.audit_coverage(
        [
            {
                "shot_id": "S_MISS",
                "chapter_id": "CH01",
                "framing": "Medium Two-Shot",
                "is_multi_person": True,
                "characters_present": ["CHAR_MARA", "CHAR_KANE"],
                "dialogue": "Missing?",
                "audio_mode": "NATIVE_DIALOGUE",
            },
            {
                "shot_id": "S_VO",
                "chapter_id": "CH01",
                "framing": "Medium Two-Shot",
                "is_multi_person": True,
                "characters_present": ["CHAR_MARA", "CHAR_KANE"],
                "dialogue": "Voiceover",
                "audio_mode": "HYBRID_VO",
            },
        ],
        bible=bible,
    )
    assert any(w.startswith("DIALOGUE_MISSING_ADDRESSEE (S_MISS)") for w in cov_warns)
    assert not any("S_VO" in w for w in cov_warns)

    # Strict preflight must FAIL HARD on un-restaged RED 'pour' beat (failure-to-check conversion from T2_A3)
    (tmp_path / "story_bible.json").write_text(json.dumps(bible, indent=2), encoding="utf-8")
    (tmp_path / "beats.json").write_text(json.dumps(beats, indent=2), encoding="utf-8")
    (tmp_path / "shots_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    rc = cli.cmd_preflight(
        argparse.Namespace(project_dir=str(tmp_path), no_srt_gate=True, strict_face=False, no_strict_face=True, srt=None, chapters=None)
    )
    rep = json.loads((tmp_path / "preflight_report.json").read_text(encoding="utf-8"))
    assert rc != 0
    assert rep["passed"] is False
    assert any("GENERABILITY_RED_UNRESTAGED (S03_POUR_RED)" in e["error"] for e in rep["errors"])


def test_jl_speech_genre_rhythm_hints_adjust_cut_laps() -> None:
    base_job_staccato = [
        {
            "words": [],
            "trim_in": 1.0,
            "clip_dur": 2.0,
            "raw_dur": 5.0,
            "shot": {"shot_id": "K1", "audio_rhythm_hint": "staccato_impact"},
        }
    ]
    stac = jl.laps_for_boundaries(base_job_staccato, editorial_v5=True)
    assert stac[0]["pre_lap_max_s"] <= 0.14
    assert stac[0]["post_lap_max_s"] <= 0.14

    pensive_jobs = [
        {
            "words": [],
            "trim_in": 1.0,
            "clip_dur": 3.0,
            "raw_dur": 7.0,
            "shot": {"shot_id": "D1", "scene_id": "SC01", "dialogue": "Look at me.", "audio_rhythm_hint": "pensive_lingering"},
        },
        {
            "words": [],
            "trim_in": 0.5,
            "clip_dur": 2.5,
            "raw_dur": 5.0,
            "shot": {"shot_id": "D2", "scene_id": "SC01", "dialogue": ""},
        },
    ]
    pens = jl.laps_for_boundaries(pensive_jobs, editorial_v5=True)
    assert pens[0]["post_lap_max_s"] >= 0.85

    # silence_before_snap zeroes outgoing L-cut into the quiet emotional turn; pensive_lingering works with editorial_v5=False too
    pens_no_ed5 = jl.laps_for_boundaries(pensive_jobs, editorial_v5=False)
    assert pens_no_ed5[0]["post_lap_max_s"] >= 0.85
    snap_jobs = [
        dict(pensive_jobs[0]),
        {**pensive_jobs[1], "shot": {"shot_id": "D2", "scene_id": "SC01", "silence_before_snap": True}},
    ]
    assert jl.laps_for_boundaries(snap_jobs, editorial_v5=True)[0]["post_lap_max_s"] == 0.0


def test_review_regressions_shot_id_blocking_no_face_sixpart_and_aliases(tmp_path: Path) -> None:
    # Finding #1: decompose_martial_arts_beat suffixes shot_id, updates blocking.in_frame, drops narration/staging on K1..K3
    combo = {
        "beat_id": "B05",
        "shot_id": "S05",
        "chapter_id": "CH01",
        "location": "LOC_ROOM",
        "characters_present": ["CHAR_MARA", "CHAR_KANE"],
        "blocking": {"in_frame": ["CHAR_MARA", "CHAR_KANE"], "enters": ["CHAR_MARA"]},
        "narration": "A single breath before steel meets bone.",
        "staging": {"kind": "source_action"},
        "action_summary": "Mara and Kane exchange blows in a rapid parry-counter flurry.",
    }
    micro = gd.decompose_martial_arts_beat(combo)
    assert [m["shot_id"] for m in micro] == ["S05_K1", "S05_K2", "S05_K3", "S05_K4"]
    assert micro[0]["blocking"] == {"in_frame": ["CHAR_MARA"]}
    assert micro[2]["blocking"] == {"in_frame": ["CHAR_KANE"]}
    assert micro[3]["blocking"] == {"in_frame": ["CHAR_MARA", "CHAR_KANE"]}
    assert all("narration" not in m and "staging" not in m for m in micro[:3])
    assert micro[3]["narration"] == "A single breath before steel meets bone."

    # Finding #2: sanitize_absent_cast_touch catches contact alongside gaze verbs & preserves solo actor's own hands
    cm = {
        "CHAR_KANE": {"id": "CHAR_KANE", "name": "Kane Mercer"},
        "CHAR_MARA": {"id": "CHAR_MARA", "name": "Mara Vance"},
    }
    assert "untouched" in sanitize_absent_cast_touch(
        "Kane watches the door while Mara hugs him.", in_frame_ids=["CHAR_KANE"], char_map=cm
    )
    assert "untouched" in sanitize_absent_cast_touch(
        "Across the room, Mara looks at Kane and grips his arm.", in_frame_ids=["CHAR_KANE"], char_map=cm
    )
    own_hands = "While Mara waits outside, Kane clenches his own hands."
    assert sanitize_absent_cast_touch(own_hands, in_frame_ids=["CHAR_KANE"], char_map=cm) == own_hands

    # Finding #3 & #9b: standalone compile_shots runs apply_genre_directing_pass (ECU downgraded, no duplicate Performance)
    anchors = tmp_path / "assets" / "anchors"
    _png(anchors / "mara.png")
    _png(anchors / "kane.png", (20, 40, 90))
    bible_solo = _tea_room_bible(
        world_rules={"genre_directing_v1": True, "persona_v1": True, "gap_g3_v1": True},
        genre="psychological_drama",
    )
    beats_solo = [
        {
            "beat_id": "B_ECU",
            "chapter_id": "CH01",
            "location": "LOC_ROOM",
            "framing": "ECU",
            "characters_present": ["CHAR_MARA"],
            "action_summary": "Mara stands quietly.",
        },
        {
            "beat_id": "B_NOFACE",
            "chapter_id": "CH01",
            "location": "LOC_ROOM",
            "framing": "Insert Shot",
            "lead_face_required": False,
            "characters_present": ["CHAR_MARA"],
            "action_summary": "A brass key lies still on the dark cedar wood.",
        },
    ]
    m_solo = ScreenplayCompiler.compile_shots(bible_solo, beats_solo, anchors_dir=anchors)
    sh_ecu, sh_nf = m_solo["shots"]
    assert sh_ecu["framing"] == "Medium Close-up"
    assert sh_ecu["genre_resolved"] == "psychological_drama"
    assert sh_ecu["compiled_prompt"].count("restrained internal stillness") == 1
    # Finding #4a: gap_g3_v1 no_face insert must contain zero face/eye/head-nodding words
    nf_low = sh_nf["compiled_prompt"].lower()
    assert "head nodding" not in nf_low and "eye" not in nf_low and "face" not in nf_low

    # Finding #4b: sixpart fixture with genre_directing_v1 stays strictly <= SIXPART_MAX_CHARS (2800)
    from muse_studio.core.screenplay_compiler import SIXPART_MAX_CHARS

    fx = Path(__file__).resolve().parent / "fixtures" / "sixpart"
    b6 = json.loads((fx / "story_bible.json").read_text(encoding="utf-8"))
    beats6 = json.loads((fx / "beats.json").read_text(encoding="utf-8"))
    b6_gd = {**b6, "genre": "psychological_drama", "world_rules": {**(b6.get("world_rules") or {}), "genre_directing_v1": True}}
    m6 = ScreenplayCompiler.compile_shots(b6_gd, beats6, anchors_dir=fx / "anchors", prompt_style="sixpart")
    assert all(len(s["compiled_prompt"]) <= SIXPART_MAX_CHARS for s in m6["shots"])

    # Finding #5: resolve_genre longest token-boundary matching & no everyday-verb combat hijacking
    assert gd.resolve_genre({"genre": "live_action_thriller"}) == "tactical_suspense"
    assert gd.resolve_genre({"genre": "dark_melodrama"}) == "intimate_grief"
    assert gd.resolve_genre({"genre": "character_reaction"}) is None
    assert gd.resolve_genre({"action_summary": "He blocks the doorway quietly."}) is None

    # Finding #6, #7, #10: empty_scene NATIVE_DIALOGUE isolation, omit/waiver preflight exemption, scene_cast addressee fallback
    bible_pref = _tea_room_bible(
        world_rules={"addressee_v1": True, "strict_generability_preflight_v1": True},
        genre="psychological_drama",
    )
    beats_pref = [
        {
            "beat_id": "B_EMPTY_DLG",
            "shot_id": "S_EMPTY_DLG",
            "chapter_id": "CH01",
            "location": "LOC_ROOM",
            "framing": "Wide Shot",
            "empty_scene": True,
            "characters_present": ["CHAR_MARA", "CHAR_KANE"],
            "speaker": "Mara Vance",
            "dialogue": "Wait outside.",
            "action_summary": "Rain runs down the dark window of the empty room.",
        },
        {
            "beat_id": "B_SCENECAST",
            "shot_id": "S_SCENECAST",
            "chapter_id": "CH01",
            "location": "LOC_ROOM",
            "framing": "Medium Close-up",
            "characters_present": ["CHAR_MARA"],
            "scene_cast": ["CHAR_MARA", "CHAR_KANE"],
            "dialogue": "I heard you.",
            "action_summary": "Mara speaks quietly.",
        },
        {
            "beat_id": "B_OMIT_RESTAGED",
            "shot_id": "S_OMIT_RESTAGED",
            "chapter_id": "CH01",
            "location": "LOC_ROOM",
            "framing": "Medium Shot",
            "characters_present": ["CHAR_MARA"],
            "staging": {
                "kind": "omit",
                "purpose": "cut around pour",
                "source_field": "action_summary",
                "source_excerpt": "pours hot tea",
            },
            "action_summary": "Mara pours hot tea into the cup.",
        },
    ]
    m_pref = ScreenplayCompiler.compile_shots(bible_pref, beats_pref, anchors_dir=anchors)
    sh_edlg, sh_sc, _ = m_pref["shots"]
    assert sh_edlg["empty_scene"] is True
    assert sh_edlg["characters_present"] == []
    assert "Only this character in frame" not in sh_edlg["compiled_prompt"]
    assert "From off screen in English" in sh_edlg["compiled_prompt"]
    assert not any("DIALOGUE_MISSING_ADDRESSEE" in w and "S_EMPTY_DLG" in w for w in m_pref["coverage_warnings"])
    assert sh_sc["addressee"] == "CHAR_KANE"

    (tmp_path / "story_bible.json").write_text(json.dumps(bible_pref, indent=2), encoding="utf-8")
    (tmp_path / "beats.json").write_text(json.dumps(beats_pref, indent=2), encoding="utf-8")
    (tmp_path / "shots_manifest.json").write_text(json.dumps(m_pref, indent=2), encoding="utf-8")
    rc_ok = cli.cmd_preflight(
        argparse.Namespace(project_dir=str(tmp_path), no_srt_gate=True, strict_face=False, no_strict_face=True, srt=None, chapters=None)
    )
    rep_ok = json.loads((tmp_path / "preflight_report.json").read_text(encoding="utf-8"))
    assert rc_ok == 0 and rep_ok["passed"] is True


