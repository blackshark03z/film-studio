"""T1 long shots: silent/action beats generate 10 s clips with an 8 s trim behind `long_shots`; legacy 5 s / 3.5 s
otherwise. Beat-level `duration_s` / `target_trim_duration_s` bounds, the trim fallback and the animatic follow it."""

import json
import math

import pytest

from muse_studio.core import preprod as pp
from muse_studio.core.animatic_builder import AnimaticBuilder
from muse_studio.core.film_qc_engine import FilmQCEngine
from muse_studio.core.screenplay_compiler import ScreenplayCompiler


def _bible(**world_rules):
    return {
        "world_rules": dict(world_rules),
        "characters": [{"id": "T", "name": "Todd", "look_verbatim": "Todd wears a pale blue shirt.",
                        "anchor_image": "t.png"}],
        "locations": [{"id": "GATE", "look_verbatim": "An airport gate lounge."}],
    }


def _beat(n, **extra):
    return {"beat_id": f"B{n}", "shot_id": f"S{n}", "chapter_id": "CH01", "location": "GATE",
            "characters_present": ["T"], "action_summary": f"Todd looks across the lounge ({n}).", **extra}


def _beats():
    return [
        _beat(1), _beat(2), _beat(3),                                    # plain silent beats
        _beat(4, dialogue="We wait here.", speaker="Todd"),               # dialogue: 10 s regardless
        _beat(5, duration_s=5),                                           # authored short clip
        _beat(6, target_trim_duration_s=3.0),                             # legacy short trim from a chunker
        _beat(7, target_trim_duration_s=7.0),                             # authored long trim
        _beat(8, cutaway_type="prop_insert"),                             # insert: short by design
    ]


def _compile(beats=None, bible=None, **kw):
    return ScreenplayCompiler.compile_shots(bible or _bible(), beats or _beats(), strict_bible=False, **kw)


def _by_id(manifest):
    return {s["shot_id"]: s for s in manifest["shots"]}


def _durations(manifest):
    return {sid: (s["duration_s"], s["target_trim_duration_s"]) for sid, s in _by_id(manifest).items()}


# ------------------------------------------------------------------------------------------------ compile


def test_default_compile_keeps_5s_clip_and_3_5s_trim():
    manifest = _compile()
    d = _durations(manifest)
    assert [d["S1"], d["S2"], d["S3"]] == [(5.0, 3.5)] * 3
    assert d["S4"] == (10.0, None)
    assert "long_shots" not in manifest
    assert "exactly 5 seconds" in _by_id(manifest)["S1"]["compiled_prompt"]


def test_long_shots_argument_makes_silent_beats_10s_with_8s_trim():
    short, long = _compile(), _compile(long_shots=True)
    d = _durations(long)
    assert [d["S1"], d["S2"], d["S3"]] == [(10.0, 8.0)] * 3
    assert d["S4"] == (10.0, None)                    # dialogue is unchanged
    assert long["long_shots"] is True and len(long["shots"]) == len(short["shots"])
    assert long["target_duration_s"] > short["target_duration_s"]
    # same screen time needs fewer clips: three silent beats = 24 s kept at 8 s each vs 3.5 s each
    kept = 3 * 8.0
    assert math.ceil(kept / 8.0) < math.ceil(kept / 3.5)


def test_world_rules_setting_enables_long_shots_and_argument_overrides_it():
    bible = _bible(long_shots=True)
    assert _durations(_compile(bible=bible))["S1"] == (10.0, 8.0)
    assert _compile(bible=bible)["long_shots"] is True
    assert _durations(_compile(bible=bible, long_shots=False))["S1"] == (5.0, 3.5)
    assert _durations(_compile(bible=_bible(), long_shots=None))["S1"] == (5.0, 3.5)


def test_prompt_says_exactly_10_seconds_and_timeline_matches_the_clip():
    prompt = _by_id(_compile(long_shots=True))["S1"]["compiled_prompt"]
    assert "exactly 10 seconds" in prompt and "must end after 10 seconds" in prompt
    assert "exactly 5 seconds" not in prompt
    assert "[0.5-9.5s]" in prompt and "[9.5-10s] Posture settles" in prompt
    for cam in ("static", "slow dolly"):                # camera clause for a moving shot says 10 s too
        beat = _beat(1, camera_motion=cam)
        assert "10 seconds" in _by_id(_compile([beat], long_shots=True))["S1"]["compiled_prompt"]


def test_beat_overrides_win_over_the_long_default():
    d = _durations(_compile(long_shots=True))
    assert d["S5"] == (5.0, 3.5)       # duration_s 5
    assert d["S6"] == (10.0, 8.0)      # bare legacy 2-5 s trim is replaced; duration_s: 5 keeps it short
    assert d["S7"] == (10.0, 7.0)      # authored trim kept
    assert d["S8"] == (5.0, 3.5)       # cutaway insert never takes the long default


def test_explicit_beat_duration_applies_without_the_flag():
    d = _durations(_compile([_beat(1, duration_s=10), _beat(2, duration_s=10, target_trim_duration_s=9.0)]))
    assert d["S1"] == (10.0, 8.0) and d["S2"] == (10.0, 9.0)


def test_staged_cutaways_stay_short_in_long_mode():
    from muse_studio.tests.test_compiler_source_behavior import _bible as cs_bible, _reaction_beats

    beats = _reaction_beats(visible_behavior="Pamela silently takes in the line and holds still.")
    plain = ScreenplayCompiler.compile_shots(cs_bible(), beats, cinematic_cutaways=True, long_shots=True)
    cut = [s for s in plain["shots"] if s.get("cutaway_type")]
    assert cut and all(s["duration_s"] == 5.0 for s in cut)


@pytest.mark.parametrize("extra", [
    {"shot_role": "insert"}, {"shot_role": "reaction"}, {"shot_role": "cutaway"},
    {"framing": "Insert - the boarding pass"}, {"framing": "Extreme Close-Up"}, {"framing": "Close-Up"},
    {"staging": {"kind": "state_insert"}},
])
def test_author_inserts_reactions_and_close_ups_stay_short_in_long_mode(extra):
    shot = _by_id(_compile([_beat(1, target_trim_duration_s=2.5, **extra)], long_shots=True))["S1"]
    assert (shot["duration_s"], shot["target_trim_duration_s"]) == (5.0, 2.5)


def test_medium_and_wide_silent_beats_still_take_the_long_default():
    beats = [_beat(1, framing="Medium Shot"), _beat(2, framing="Wide Shot", shot_role="establishing"),
             _beat(3, framing="Medium Close-Up", target_trim_duration_s=3.0)]
    d = _durations(_compile(beats, long_shots=True))
    assert d == {"S1": (10.0, 8.0), "S2": (10.0, 8.0), "S3": (10.0, 8.0)}


def test_explicit_duration_10_on_a_short_only_beat_is_clamped_to_5s():
    d = _durations(_compile([
        _beat(1, duration_s=10, shot_role="insert", target_trim_duration_s=2.5),
        _beat(2, duration_s=10, framing="Close-Up"),
        _beat(3, duration_s=10, shot_role="reaction", target_trim_duration_s=9.0),
    ], long_shots=True))
    assert d == {"S1": (5.0, 2.5), "S2": (5.0, 3.5), "S3": (5.0, 3.5)}


@pytest.mark.parametrize("trim, want", [(5.0, 3.5), (4.8, 3.5), (4.5, 4.5), (2.5, 2.5)])
def test_clamped_short_only_beat_keeps_the_explicit_duration_trim_bound(trim, want):
    manifest = _compile([_beat(1, duration_s=10, shot_role="insert", target_trim_duration_s=trim)], long_shots=True)
    shot = _by_id(manifest)["S1"]
    assert (shot["duration_s"], shot["target_trim_duration_s"]) == (5.0, want)
    assert any(w.startswith("BEAT_DURATION_CLAMPED (B1)") for w in manifest["coverage_warnings"])


def test_no_clamp_warning_for_a_normal_long_beat_or_a_flag_off_project():
    assert not any("CLAMPED" in w for w in _compile([_beat(1, duration_s=10)], long_shots=True)["coverage_warnings"])
    assert not any("CLAMPED" in w for w in _compile()["coverage_warnings"])


def test_qc_engine_version_was_bumped_for_the_fallback_change():
    from muse_studio.core.film_qc_engine import QC_ENGINE_VERSION
    assert QC_ENGINE_VERSION >= "2026-11-25.5"


def _legacy_chunk_errors(bible, **beat_kw):
    beat = {"scene_id": "S1", "location": "LOC_X", "characters_present": ["CHAR_A"], "framing": pp.FRAMINGS[0],
            "action_summary": "A looks up.", "opening_state": "A seated.", "dialogue": [], "narration": [],
            "sound": [], **beat_kw}
    return pp.validate_chunk({"chunk_id": "c1", "beats": [beat]}, {"chunk_id": "c1", "segment_ids": []}, {}, bible)[0]


def test_flag_off_validate_chunk_keeps_the_old_unchecked_trim():
    """An old answer with a 2.0 s trim (no duration_s) is not rejected when long_shots is off."""
    bible = {"characters": [{"id": "CHAR_A"}], "locations": [{"id": "LOC_X"}], "props": [], "world_rules": {}}
    assert not any("target_trim_duration_s" in e for e in _legacy_chunk_errors(bible, target_trim_duration_s=2.0))
    assert not any("target_trim_duration_s" in e for e in _legacy_chunk_errors(bible, target_trim_duration_s=9.9))
    # a duration_s-bearing beat, or the flag on, gets the new bounds
    assert any("target_trim_duration_s" in e for e in _legacy_chunk_errors(bible, duration_s=10, target_trim_duration_s=9.9))
    on = {**bible, "world_rules": {**bible["world_rules"], "long_shots": True}}
    assert any("target_trim_duration_s" in e for e in _legacy_chunk_errors(on, target_trim_duration_s=2.0))


@pytest.mark.parametrize("beat, bad", [
    ({"duration_s": 7}, "duration_s"), ({"target_trim_duration_s": 9.9}, "target_trim_duration_s"),
    ({"target_trim_duration_s": 2.0}, "target_trim_duration_s"),
    ({"duration_s": 5, "target_trim_duration_s": 4.8}, "duration_s - 0.5"),
])
def test_invalid_beat_values_fall_back_to_defaults_and_warn(beat, bad):
    manifest = _compile([_beat(1, **beat)], long_shots=True)
    shot = manifest["shots"][0]
    assert shot["duration_s"] in (5.0, 10.0) and 0 < shot["target_trim_duration_s"] <= shot["duration_s"] - 0.5
    warns = [w for w in manifest["coverage_warnings"] if w.startswith("BEAT_DURATION_INVALID (B1)")]
    assert warns and bad in warns[0]


# ------------------------------------------------------------------------------------------------ schema bounds


def test_beat_duration_issues_bounds():
    ok = ScreenplayCompiler.beat_duration_issues
    assert ok({}) == [] and ok({"duration_s": 5}) == [] and ok({"duration_s": 10, "target_trim_duration_s": 9.5}) == []
    assert ok({"target_trim_duration_s": 2.5}) == [] and ok({"duration_s": 5, "target_trim_duration_s": 4.5}) == []
    assert ok({"duration_s": 5, "target_trim_duration_s": 4.6})           # > duration - 0.5
    assert ok({"duration_s": 10, "target_trim_duration_s": 9.6})          # > 9.5
    assert ok({"target_trim_duration_s": 2.4}) and ok({"duration_s": 8}) and ok({"duration_s": True})
    assert ok({"target_trim_duration_s": "8"})


def test_chunk_schema_bounds():
    props = pp.chunk_schema()["properties"]["beats"]["items"]["properties"]
    assert props["duration_s"] == {"enum": [5, 10]}
    assert props["target_trim_duration_s"] == {"type": "number", "minimum": 2.5, "maximum": 9.5}


def _chunk_errors(**beat_extra):
    bible = {"characters": [{"id": "CHAR_A"}], "locations": [{"id": "LOC_X"}], "props": []}
    beat = {"scene_id": "S1", "location": "LOC_X", "characters_present": ["CHAR_A"], "framing": pp.FRAMINGS[0],
            "action_summary": "A looks up.", "opening_state": "A seated.", "dialogue": [], "narration": [],
            "sound": [], **beat_extra}
    errors, _ = pp.validate_chunk({"chunk_id": "c1", "beats": [beat]}, {"chunk_id": "c1", "segment_ids": []}, {}, bible)
    return errors


def test_validate_chunk_checks_duration_and_trim_bounds():
    assert _chunk_errors() == []
    assert _chunk_errors(duration_s=10, target_trim_duration_s=8.0) == []
    assert any("duration_s" in e for e in _chunk_errors(duration_s=7))
    assert any("target_trim_duration_s" in e for e in _chunk_errors(duration_s=10, target_trim_duration_s=9.9))
    assert any("<= duration_s" in e for e in _chunk_errors(duration_s=5, target_trim_duration_s=5.0))


# ------------------------------------------------------------------------------------------------ trim fallback


def test_trim_fallback_follows_clip_length_and_audio_mode():
    f = FilmQCEngine.fallback_trim_target_s
    assert f({}, 5.0) == 3.5                                              # legacy short clip
    assert f({"audio_mode": "SILENT_ACTION"}, 10.0) == 7.5                # flag-off fallback unchanged
    assert f({"audio_mode": "HYBRID_VO"}, 10.0) == 7.5                    # narration constant unchanged
    assert f({}, 10.0) == 7.5
    assert f({"target_trim_duration_s": 6.0, "audio_mode": "SILENT_ACTION"}, 10.0) == 6.0


def test_min_duration_follows_the_trim_target_of_a_long_silent_clip():
    m = FilmQCEngine.min_duration_for_shot
    sil = {"audio_mode": "SILENT_ACTION"}
    assert m({**sil, "duration_s": 5.0, "target_trim_duration_s": 3.5}) == 2.5   # legacy
    assert m({**sil, "duration_s": 10.0, "target_trim_duration_s": 7.5}) == 4.5
    assert m({**sil, "duration_s": 10.0, "target_trim_duration_s": 8.0}) == 4.8
    assert m({**sil, "duration_s": 10.0, "target_trim_duration_s": 9.5}) == 5.0  # capped
    assert m({**sil, "duration_s": 10.0, "target_trim_duration_s": 4.0}) == 3.0  # short trim: no raise


def test_min_duration_is_unchanged_for_dialogue_narrated_and_legacy_silent_shots():
    """Flag off: the values the QC always used (2.5 s for a <=5.5 s shot, 3.0 s otherwise)."""
    m = FilmQCEngine.min_duration_for_shot
    assert m({"audio_mode": "NATIVE_DIALOGUE", "duration_s": 10.0}) == 3.0
    assert m({"audio_mode": "NATIVE_DIALOGUE", "duration_s": 10.0, "target_trim_duration_s": None}) == 3.0
    assert m({"audio_mode": "HYBRID_VO", "duration_s": 10.0, "target_trim_duration_s": 7.5}) == 3.0
    assert m({"audio_mode": "SILENT_ACTION", "duration_s": 5.0, "target_trim_duration_s": 3.5}) == 2.5
    # and straight from the compiler: a flag-off hybrid_narrated project
    manifest = ScreenplayCompiler.compile_shots(
        _bible(), [_beat(1, narration="Todd waited."), _beat(2), _beat(3, dialogue="Hi.", speaker="Todd")],
        strict_bible=False, audio_mode="hybrid_narrated")
    assert {s["audio_mode"] for s in manifest["shots"]} >= {"HYBRID_VO", "SILENT_ACTION", "NATIVE_DIALOGUE"}
    got = {s["audio_mode"]: FilmQCEngine.min_duration_for_shot(s) for s in manifest["shots"]}
    assert got == {"HYBRID_VO": 3.0, "SILENT_ACTION": 2.5, "NATIVE_DIALOGUE": 3.0}


def test_engine_trims_a_long_silent_clip_to_its_trim_and_keeps_the_old_fallback(tmp_path):
    import subprocess

    clip = tmp_path / "hold.mp4"
    subprocess.run([
        "ffmpeg", "-v", "error", "-f", "lavfi",
        "-i", "testsrc2=s=640x360:r=24,trim=end_frame=1,tpad=stop_mode=clone:stop_duration=10",
        "-t", "10", "-c:v", "libx264", "-g", "1", "-threads", "2", "-pix_fmt", "yuv420p", str(clip),
    ], check=True)
    for spec, want in (({"audio_mode": "SILENT_ACTION", "duration_s": 10.0}, 7.5),                 # old fallback
                       ({"audio_mode": "SILENT_ACTION", "duration_s": 10.0, "target_trim_duration_s": 8.0}, 8.0)):
        res = FilmQCEngine.evaluate_generated_clip(clip, spec, min_duration_s=4.8)   # verdict is irrelevant (frozen clip)
        tw = res["metrics"]["trim_window"]
        assert (tw["trim_in_s"], tw["trim_out_s"]) == (0.0, want)


# ------------------------------------------------------------------------------------------------ animatic


def _animatic_shots():
    return [
        {"shot_id": "S1", "chapter_id": "CH01", "location_name": "Gate", "framing": "Medium Shot",
         "action_summary": "Todd looks over.", "duration_s": 10.0, "target_trim_duration_s": 8.0,
         "first_frame_path": "missing.png"},
        {"shot_id": "S2", "chapter_id": "CH01", "location_name": "Gate", "framing": "Medium Close-up",
         "speaker": "Todd", "dialogue": "We wait.", "action_summary": "Todd waits.", "duration_s": 10.0,
         "target_trim_duration_s": None, "first_frame_path": "missing.png"},
    ]


def _animatic_len(tmp_path, name, **manifest_extra):
    pdir = tmp_path / name
    pdir.mkdir()
    (pdir / "shots_manifest.json").write_text(
        json.dumps({"project_title": "T", "shots": _animatic_shots(), **manifest_extra}), encoding="utf-8")
    return float(AnimaticBuilder.build_animatic(project_dir=pdir, fps=6)["duration_s"])


def test_animatic_uses_the_trim_and_not_the_4s_clamp_when_long_shots_is_on(tmp_path):
    legacy = _animatic_len(tmp_path, "legacy")
    long = _animatic_len(tmp_path, "long", long_shots=True)
    assert 11.8 <= legacy <= 12.6         # 8 s trim + 4 s clamp for the untrimmed dialogue shot
    assert 15.3 <= long <= 16.1           # 8 s trim + 7.5 s for the untrimmed dialogue shot


def test_animatic_fractional_cuts_share_one_audio_clock(tmp_path):
    import subprocess

    shots = [dict(_animatic_shots()[0], shot_id=f"S{i}", target_trim_duration_s=0.6)
             for i in range(10)]
    (tmp_path / "shots_manifest.json").write_text(json.dumps({"shots": shots}), encoding="utf-8")
    preview = AnimaticBuilder.build_animatic(tmp_path, fps=12, scratch_audio=False)
    streams = json.loads(subprocess.check_output([
        "ffprobe", "-v", "error", "-show_streams", "-of", "json", preview["animatic_mp4"],
    ]))["streams"]
    video, audio = streams
    assert int(video["nb_frames"]) == 72
    assert abs(float(video["duration"]) - 6) < 0.01
    assert abs(float(audio["duration"]) - 6) < 0.002
    assert int(audio["nb_frames"]) <= 2 + 6 * AnimaticBuilder.SAMPLE_RATE // 1024


# ------------------------------------------------------------------------------------------------ director_pass
def test_director_pass_fills_stay_short_when_long_shots_is_on():
    from muse_studio.core.director_pass import run_director_pass
    from muse_studio.tests import test_director_pass as tdp

    beats = [tdp._beat(1, "Anna studies the report.", framing="Close-up"),
             tdp._beat(2, "Ivan, bored, has just tossed the coffee cup onto the desk.", chars=("CHAR_IVAN",)),
             tdp._beat(3, "Anna faces Ivan.", speaker="Captain Anna Reyes", line="Pick it up.",
                       chars=("CHAR_ANNA", "CHAR_IVAN"), framing="Medium Close-up")]
    report = run_director_pass(beats, tdp._bible())
    fills = [b for b in report["beats"] if "director_pass" in b and b["director_pass"].get("inserted")]
    assert fills and all(b["duration_s"] == 5 and b["target_trim_duration_s"] <= 4.5 for b in fills)
    assert not any(ScreenplayCompiler.beat_duration_issues(b) for b in fills)
    shots = {s["beat_id"]: s for s in ScreenplayCompiler.compile_shots(
        tdp._bible(), report["beats"], strict_bible=False, long_shots=True)["shots"]}
    for b in fills:
        s = shots[b["beat_id"]]
        assert (s["duration_s"], s["target_trim_duration_s"]) == (5.0, b["target_trim_duration_s"]), b["beat_id"]
