"""Open Mediums of the WP-C/R/I compiler review (#1 #2 #5 #6) plus the #9 Low. Offline: compile_shots on in-memory
bibles, tmp_path only. Flag-off byte identity is covered by the golden / flag-off tests of the phase 2 suites."""
import copy
import json

import blocking_fixture as fx
from muse_studio.core import director_pass as dp
from muse_studio.core.screenplay_compiler import ScreenplayCompiler

A, B = "CHAR_ANDRE", "CHAR_BRYCE"
PERSONA = {"traits": ["quiet, slow to anger", "stands with weight on the heels"],
           "emotion_line": "anger: goes still, jaw tight, never shouts"}
DERIVED = "Performance: goes still, jaw tight, never shouts."
LOCK = "Camera is locked off throughout."


def _bible(persona=(), **rules):
    bible = fx.bible(extra_rules=rules)
    for cid, fields in dict(persona).items():
        next(c for c in bible["characters"] if c["id"] == cid).update(copy.deepcopy(fields))
    return bible


def _beat(**extra):
    return {"beat_id": "B1", "chapter_id": "CH01", "location": "LOC_YARD", "scene_id": "S1", "characters_present": [A],
            "framing": "Wide Shot", "action_summary": "Andre arrives at the farm gate.", **extra}


def _line(present=(A, B), framing="Medium Two-Shot", **extra):
    return _beat(speaker="Andre", dialogue="It is my farm.", characters_present=list(present), framing=framing,
                 action_summary="Andre does not move, anger rising.", **extra)


def _compile(bible, beat, **kw):
    return ScreenplayCompiler.compile_shots(bible, [copy.deepcopy(beat)], strict_bible=False, **kw)


def _shot(bible, beat, **kw):
    return _compile(bible, beat, **kw)["shots"][0]


def _treatment(tmp_path, *rules):
    data = {"treatment_version": 1, "grammar": {"restraint_rules": [{"rule": r, "why": "test"} for r in rules]}}
    (tmp_path / "treatment.md").write_text("# Treatment\n\n```json\n" + json.dumps(data) + "\n```\n", encoding="utf-8")
    return tmp_path


# ------------------------------------------------------------------------------------------- #1 locked-off restraint
def test_locked_off_restraint_stops_the_derived_and_the_authored_motion(tmp_path):
    proj = _treatment(tmp_path, LOCK)
    grammar = _bible(shot_grammar_v1=True)
    for beat in (_beat(), _line(framing="Wide Shot")):   # a wide used to get post drift_right
        shot = _shot(grammar, beat, treatment_dir=proj)
        assert (shot["camera_motion"], shot["post_camera_motion"]) == ("static", "static")
    authored = _beat(camera_motion="slow pan", post_camera_motion="push_in")
    for bible in (grammar, _bible(shot_grammar_v1=True, treatment_v1=True)):
        out = _compile(bible, authored, treatment_dir=proj)
        shot = out["shots"][0]
        assert (shot["camera_motion"], shot["post_camera_motion"]) == ("static", "static")
        assert "slow pan" not in shot["compiled_prompt"] and "Locked-off static tripod" in shot["compiled_prompt"]
        for code in ("TREATMENT_CAMERA_LOCKED (B1)", "TREATMENT_POST_LOCKED (B1)"):
            warning = next(w for w in out["coverage_warnings"] if w.startswith(code))
            assert LOCK in warning
    forced = _line(camera_motion="slow pan", force_native_camera_motion=True)
    assert _shot(grammar, forced, treatment_dir=proj)["camera_motion"] == "static"


def test_restraint_stays_behind_its_flags(tmp_path):
    proj = _treatment(tmp_path, LOCK)
    beat = _beat(camera_motion="slow pan")
    plain = _shot(_bible(), beat)
    assert _shot(_bible(), beat, treatment_dir=proj) == plain
    assert _shot(_bible(), _beat(), treatment_dir=proj)["post_camera_motion"] == "drift_right"
    only_post = _shot(_bible(treatment_v1=True), beat, treatment_dir=proj)   # treatment_v1 governs post motion only
    assert (only_post["camera_motion"], only_post["post_camera_motion"]) == ("slow pan", "static")
    free = _treatment(tmp_path, "Never handheld.")
    assert _shot(_bible(shot_grammar_v1=True), beat, treatment_dir=free)["camera_motion"] == "slow pan"


# ------------------------------------------------------------------------------------------- #2 authored static camera
def test_grammar_keeps_every_authored_static_value(tmp_path):
    proj = _treatment(tmp_path, "Slow push on arrivals.")
    bible = _bible(shot_grammar_v1=True)
    for value in ("static", "locked", "locked-off", "none", "Static"):
        shot = _shot(bible, _beat(camera_motion=value), treatment_dir=proj)
        assert shot["camera_motion"] == "static" and "slow push in" not in shot["compiled_prompt"], value
    for beat in (_beat(), _beat(camera_motion=None), _beat(camera_motion="  ")):
        assert _shot(bible, beat, treatment_dir=proj)["camera_motion"] == "slow push in"


def test_grammar_still_fills_the_default_static_of_a_director_pass_fill(tmp_path):
    proj = _treatment(tmp_path, "Slow push on arrivals.")
    anchor = _beat()
    fill = dp._base_fill(anchor, "establish", 1, dp.DirectorPassConfig(), framing="Wide Shot",
                         action="Andre arrives at the farm gate.", characters=[A], reason="test", lead_face=False,
                         generability=("GREEN", "test"))
    assert fill["camera_motion"] == "static"
    assert _shot(_bible(shot_grammar_v1=True), fill, treatment_dir=proj)["camera_motion"] == "slow push in"


# ------------------------------------------------------------------------------------------- #5 dialogue persona cue
def test_dialogue_prompts_carry_the_derived_and_the_authored_cue_in_both_styles():
    on = _bible({A: PERSONA}, persona_v1=True)
    for beat in (_line(), _line(present=(A,), framing="Medium Shot")):
        for style in ({}, {"prompt_style": "sixpart"}):
            assert _shot(on, beat, **style)["compiled_prompt"].count(DERIVED) == 1
            authored = _shot(on, dict(beat, performance="Taps the rail once."), **style)["compiled_prompt"]
            assert authored.count("Performance: Taps the rail once.") == 1 and DERIVED not in authored
    off = _shot(_bible({A: PERSONA}), _line(performance="Taps the rail once."))["compiled_prompt"]
    assert "Performance:" not in off and off == _shot(_bible(), _line())["compiled_prompt"]


def test_an_off_screen_speaker_gets_no_body_cue():
    bible = fx.bible(blocking=True, extra_rules={"persona_v1": True})
    next(c for c in bible["characters"] if c["id"] == A).update(copy.deepcopy(PERSONA))
    beat = _line(present=(B, "CHAR_KID"), performance="Taps the rail once.")   # Andre speaks and is not present
    prompt = _shot(bible, beat)["compiled_prompt"]
    assert "Andre speaks from off screen and is never shown." in prompt and "Performance:" not in prompt


# ------------------------------------------------------------------------------------------- #6 authored behaviour
def _staged_reaction(bible, subtext="", **direction):
    """The reaction insert that staging builds for Andre while Bryce speaks (budget: 1 insert per 5 source beats)."""
    line = _beat(speaker="Bryce", dialogue="You are finished.", characters_present=[A, B], framing="Medium Two-Shot",
                 action_summary="Bryce points at the barn.", subtext=subtext,
                 staging={"kind": "reaction", "purpose": "listener", "source_field": "dialogue",
                          "source_excerpt": "You are finished.", "character_id": A, **direction})
    beats = [line] + [_beat(beat_id=f"B{i}") for i in range(2, 6)]
    out = ScreenplayCompiler.compile_shots(bible, beats, strict_bible=False, cinematic_cutaways=True)
    return next(s for s in out["shots"] if "__st_" in s["shot_id"])


def test_authored_visible_behavior_suppresses_the_derived_cue():
    behaviour = "Andre shouts in anger and slaps the rail once."
    prompt = _staged_reaction(_bible({A: PERSONA}, persona_v1=True), visible_behavior=behaviour)["compiled_prompt"]
    assert "slaps the rail once" in prompt and "Performance:" not in prompt
    plain = _staged_reaction(_bible({A: PERSONA}, persona_v1=True))["compiled_prompt"]
    assert "Performance:" not in plain                      # the stock line names no emotion
    off = _staged_reaction(_bible({A: PERSONA}), visible_behavior=behaviour)["compiled_prompt"]
    assert off == _staged_reaction(_bible(), visible_behavior=behaviour)["compiled_prompt"]


# ------------------------------------------------------------------------------------------- #9 silent two-shot
def test_silent_two_shot_carries_the_second_characters_traits():
    persona = {A: PERSONA, B: {"traits": ["rocks on his feet"]}}
    beat = _beat(characters_present=[A, B], framing="Medium Two-Shot")
    for style in ({}, {"prompt_style": "sixpart"}):
        prompt = _shot(_bible(persona, persona_v1=True), beat, **style)["compiled_prompt"]
        assert prompt.count("Also in frame, Bryce: rocks on his feet.") == 1
    off = _shot(_bible(persona), beat)["compiled_prompt"]
    assert "rocks on his feet" not in off and off == _shot(_bible(), beat)["compiled_prompt"]
    solo = _beat(characters_present=[A], framing="Medium Shot")
    assert "Also in frame" not in _shot(_bible(persona, persona_v1=True), solo)["compiled_prompt"]
