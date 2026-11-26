"""Phase 2 compiler stream: WP-C gaze / eyelines, WP-R persona cue, WP-I shot grammar. Flag off = today's output.
Offline: compile_shots on in-memory bibles, tmp_path only."""
import copy

import blocking_fixture as fx
from muse_studio.core import addressee as ad
from muse_studio.core import director_pass as dp
from muse_studio.core.keyframe_composer import KeyframeComposer
from muse_studio.core.screenplay_compiler import ScreenplayCompiler

A, B, D, K = "CHAR_ANDRE", "CHAR_BRYCE", "CHAR_DEB", "CHAR_KID"
LINE = "It is my farm."


def _bible(**rules):
    return fx.bible(extra_rules=rules)


def _line(present=(A, B), framing="Medium Two-Shot", beat_id="B1", **extra):
    return {"beat_id": beat_id, "chapter_id": "CH01", "location": "LOC_YARD", "scene_id": "S1", "speaker": "Andre",
            "dialogue": LINE, "characters_present": list(present), "framing": framing,
            "action_summary": "Andre does not move.", **extra}


def _compile(bible, beats, **kw):
    return ScreenplayCompiler.compile_shots(bible, copy.deepcopy(beats), strict_bible=False, **kw)["shots"]


def _shot(bible, *beats, **kw):
    return _compile(bible, list(beats), **kw)[0]


# ------------------------------------------------------------------------------------------------ WP-C eyelines
def test_eyelines_follow_authored_side_then_marks_then_speaker_gaze():
    marks = {A: {"side": "right"}, B: {"side": "left"}}
    assert ad.eyelines(A, B, "left") == ("screen-left", "screen-right")
    assert ad.eyelines(A, B, None, marks) == ("screen-left", "screen-right")
    assert ad.eyelines(A, B, None, None, "looking screen-right") == ("screen-right", "screen-left")
    assert ad.eyelines(A, B) == (None, None)
    # a side the speaker's own gaze contradicts is never repeated; a contradicting listener drops only their half
    assert ad.eyelines(A, B, "left", None, "looking screen-right") == (None, None)
    assert ad.eyelines(A, B, None, None, "looking screen-left", "looking screen-left") == ("screen-left", None)


def test_token_wording_never_names_a_face_that_is_not_there():
    names = {A: "Andre"}
    assert ad.gaze_line(A, "VO", "screen-left", names) is None
    assert ad.gaze_line(A, "CROWD", "screen-left", names) == "Andre speaks to the crowd."
    assert ad.gaze_line(A, "PHONE:Mae", "screen-left", names) == "Andre speaks to Mae on the phone."


# ------------------------------------------------------------------------------------------------ WP-C compiler
def test_two_person_line_gets_the_gaze_line_and_the_reverse_in_both_prompt_styles():
    off = _shot(_bible(), _line())
    on = _shot(_bible(addressee_v1=True), _line())
    assert "speaks to" not in off["compiled_prompt"] and "eyeline" not in off
    assert "Andre speaks to Bryce, screen-left. Speaking directly in English" in on["compiled_prompt"]
    assert "Bryce looks at Andre, screen-right." in on["compiled_prompt"]
    assert on["dialogue"] == off["dialogue"] and on["dialogue_timing"] == off["dialogue_timing"]
    assert on["keyframe_key"] == off["keyframe_key"]   # no blocking: the still is not a drawn group
    six = _shot(_bible(addressee_v1=True), _line(), prompt_style="sixpart")["compiled_prompt"]
    assert "Andre speaks to Bryce, screen-left." in six and "Bryce looks at Andre, screen-right." in six


def test_flag_value_other_than_json_true_changes_nothing():
    assert _shot(_bible(addressee_v1="true"), _line())["compiled_prompt"] == _shot(_bible(), _line())["compiled_prompt"]


def test_three_people_without_addressee_get_no_gaze_line_and_a_director_warning():
    beat = _line(present=(A, B, D), framing="Medium Wide Shot")
    on = _bible(addressee_v1=True)
    assert "speaks to" not in _shot(on, beat)["compiled_prompt"]
    assert [f["beat_id"] for f in dp.validate([beat], on) if f["code"] == "ADDRESSEE_AMBIGUOUS"] == ["B1"]
    assert not [f for f in dp.validate([beat], _bible()) if f["code"] == "ADDRESSEE_AMBIGUOUS"]
    named = dict(beat, addressee=D)
    assert "Andre speaks to Deb" in _shot(on, named)["compiled_prompt"]
    assert not [f for f in dp.validate([named], on) if f["code"] == "ADDRESSEE_AMBIGUOUS"]


def test_self_addressed_line_has_no_listener_cutaway_with_the_flag():
    beat = _line(addressee="SELF")
    cast = dp._Cast(_bible())
    assert dp._listener_of(beat, cast) == B                    # flag off: the old fallback
    assert dp._listener_of(beat, cast, tokens=True) is None
    assert "Andre speaks aloud to no one in particular." in _shot(_bible(addressee_v1=True), beat)["compiled_prompt"]


def test_a_speaker_the_bible_cannot_match_gets_no_gaze_line():
    beat = _line(speaker="Announcer")
    assert "speaks to" not in _shot(_bible(addressee_v1=True), beat)["compiled_prompt"]


# ------------------------------------------------------------------------------------------------ WP-C still
def test_blocked_wide_carries_the_eyeline_into_the_still_and_its_key():
    beats = fx.beats()
    beats[6]["addressee"] = B                                  # B7: Deb to Bryce, a wide with all four
    off = {s["beat_id"]: s for s in _compile(fx.bible(blocking=True), beats)}
    on = {s["beat_id"]: s for s in _compile(fx.bible(blocking=True, extra_rules={"addressee_v1": True}), beats)}
    shot = on["B7"]
    assert shot["eyeline"].startswith("Deb looks at Bryce") and "Bryce looks at Deb" in shot["eyeline"]
    assert "__ey_" in shot["keyframe_key"] and "__ey_" not in off["B7"]["keyframe_key"]
    char_map = {c["id"]: c for c in fx.CHARS}
    args = (shot["blocking"], char_map, D, "", "CH01")
    drawn = KeyframeComposer._group_subject(*args, shot, 4)
    assert drawn.endswith(shot["eyeline"])
    assert KeyframeComposer._group_subject(*args, off["B7"], 4) + " " + shot["eyeline"] == drawn


# ------------------------------------------------------------------------------------------------ WP-R persona
PERSONA = {"traits": ["quiet, slow to anger", "stands with weight on the heels", "rubs one thumb on the knuckles",
                      "never looks away first"],
           "emotion_line": "anger: goes still, jaw tight, never shouts\nfear: breath held, eyes drop",
           "reaction_rules": ["jaw tight, eyes steady on the speaker", "does not nod"]}


def _persona_bible(on=True, **rules):
    bible = fx.bible(extra_rules={**({"persona_v1": True} if on else {}), **rules})
    next(c for c in bible["characters"] if c["id"] == A).update(copy.deepcopy(PERSONA))
    return bible


def _silent(**extra):
    return {"beat_id": "B1", "chapter_id": "CH01", "location": "LOC_YARD", "scene_id": "S1", "characters_present": [A],
            "framing": "Medium Shot", "action_summary": "Andre stares at the gate, anger rising.", **extra}


def test_traits_and_the_emotion_cue_reach_a_silent_cast_beat_with_persona_on():
    prompt = _shot(_persona_bible(), _silent())["compiled_prompt"]
    assert "quiet, slow to anger; stands with weight on the heels; rubs one thumb on the knuckles; never looks away first." in prompt
    assert "Performance: goes still, jaw tight, never shouts." in prompt


def test_authored_performance_wins_and_no_match_adds_no_cue():
    prompt = _shot(_persona_bible(), _silent(performance="Grips the rail with both hands."))["compiled_prompt"]
    assert "Performance: Grips the rail with both hands." in prompt and "never shouts" not in prompt
    calm = _shot(_persona_bible(), _silent(action_summary="Andre watches the gate."))["compiled_prompt"]
    assert "Performance:" not in calm and "quiet, slow to anger" in calm      # the traits still ride on the character line


def test_traits_reach_the_speaker_and_the_other_face_of_a_two_shot():
    prompt = _shot(_persona_bible(), _line())["compiled_prompt"]
    assert prompt.count("quiet, slow to anger") == 1     # Andre speaks; Bryce has no persona fields
    bible = _persona_bible()
    next(c for c in bible["characters"] if c["id"] == B).update({"traits": ["rocks on his feet"]})
    assert "rocks on his feet." in _shot(bible, _line())["compiled_prompt"]


def test_persona_off_is_byte_identical_even_with_the_fields_in_the_bible():
    plain = _shot(fx.bible(), _silent())
    assert _shot(_persona_bible(on=False), _silent())["compiled_prompt"] == plain["compiled_prompt"]
    assert _shot(_persona_bible(on=False), _line())["compiled_prompt"] == _shot(fx.bible(), _line())["compiled_prompt"]
    assert _shot(_persona_bible(persona_v1="true"), _silent())["compiled_prompt"] == plain["compiled_prompt"]


def test_listener_fill_uses_the_reaction_rule_only_with_persona_on():
    beat = _line()
    stock = "Bryce listens to Andre without speaking, eyes on the speaker, mouth closed, a small shift of weight."
    bible = _persona_bible()
    next(c for c in bible["characters"] if c["id"] == B).update(
        {"reaction_rules": ["jaw tight, eyes steady on the speaker"], "emotion_line": "fear: breath held, eyes drop"})
    off = dict(bible, world_rules={k: v for k, v in bible["world_rules"].items() if k != "persona_v1"})
    assert dp._listener_fill_args(beat, 0, B, A, "Andre", dp._Cast(off), None)["action"] == stock
    on = dp._listener_fill_args(beat, 0, B, A, "Andre", dp._Cast(bible), None)["action"]
    assert on == stock.replace("a small shift of weight", "jaw tight, eyes steady on the speaker")
    tone = dp._listener_fill_args(dict(beat, subtext="fear he hides"), 0, B, A, "Andre", dp._Cast(bible), None)["action"]
    assert tone.endswith("mouth closed, breath held, eyes drop.")
    bible["characters"][1].pop("reaction_rules"); bible["characters"][1].pop("emotion_line", None)
    assert dp._listener_fill_args(beat, 0, B, A, "Andre", dp._Cast(bible), None)["action"] == stock


# ------------------------------------------------------------------------------------------------ WP-I shot grammar
import json  # noqa: E402

from muse_studio.core import causal_state as cs  # noqa: E402


def _treatment(tmp_path, rules=(), bands=None, scenes=None):
    grammar = {"restraint_rules": [{"rule": r, "why": "test"} for r in rules]}
    if bands:
        grammar["bands"] = bands
    data = {"treatment_version": 1, "grammar": grammar, **({"scenes": scenes} if scenes else {})}
    (tmp_path / "treatment.md").write_text("# Treatment\n\n```json\n" + json.dumps(data) + "\n```\n", encoding="utf-8")
    return tmp_path


def _wide(**extra):
    return {"beat_id": "B1", "chapter_id": "CH01", "location": "LOC_YARD", "scene_id": "S1", "characters_present": [A],
            "framing": "Wide Shot", "action_summary": "Andre arrives at the farm gate.", **extra}


def test_establishing_shot_gets_the_slow_push_from_a_treatment_rule(tmp_path):
    proj = _treatment(tmp_path, ["Slow push on arrivals; never handheld."])
    off = _shot(_bible(), _wide(), treatment_dir=proj)
    on = _shot(_bible(shot_grammar_v1=True), _wide(), treatment_dir=proj)
    assert off["camera_motion"] == "static"
    assert on["camera_motion"] == "slow push in" and "slow push in" in on["compiled_prompt"]
    # authored values win; a close-up insert and a dialogue shot stay as they were
    assert _shot(_bible(shot_grammar_v1=True), _wide(camera_motion="slow pan"), treatment_dir=proj)["camera_motion"] == "slow pan"
    assert _shot(_bible(shot_grammar_v1=True), _wide(framing="Close-up"), treatment_dir=proj)["camera_motion"] == "static"
    line = _shot(_bible(shot_grammar_v1=True), _line(framing="Wide Shot"), treatment_dir=proj)
    assert line["camera_motion"] == "static"


def test_grammar_flag_off_or_not_true_is_byte_identical(tmp_path):
    proj = _treatment(tmp_path, ["Slow push on arrivals."], bands=[{"id": "b2", "movement": "slow push"}],
                      scenes={"S1": {"grammar_band": "b2"}})
    plain = _shot(_bible(), _wide(), treatment_dir=proj)
    assert _shot(_bible(shot_grammar_v1="true"), _wide(), treatment_dir=proj) == plain
    assert _shot(_bible(), _line(), treatment_dir=proj) == _shot(_bible(), _line())


def test_locked_off_restraint_beats_every_grammar_motion(tmp_path):
    proj = _treatment(tmp_path, ["Camera is locked off throughout.", "Low angle on arrivals."])
    shot = _shot(_bible(shot_grammar_v1=True), _wide(), treatment_dir=proj)
    assert shot["camera_motion"] == "static" and shot["camera_angle"] == "low-angle"


def test_negated_rules_are_not_read_as_requests(tmp_path):
    proj = _treatment(tmp_path, ["Never push in on arrivals.", "No handheld on arrivals."])
    assert cs.read_grammar(proj)["rules"] == []
    assert _shot(_bible(shot_grammar_v1=True), _wide(), treatment_dir=proj)["camera_motion"] == "static"


def test_scene_band_movement_applies_to_silent_shots_not_to_a_static_band(tmp_path):
    bands = [{"id": "high", "movement": "slow push in"}, {"id": "low", "movement": "static or locked"}]
    proj = _treatment(tmp_path, bands=bands, scenes={"S1": {"grammar_band": "high"}, "S2": {"grammar_band": "low"}})
    beat = _silent(scene_id="S1")
    assert _shot(_bible(shot_grammar_v1=True), beat, treatment_dir=proj)["camera_motion"] == "slow push in"
    assert _shot(_bible(shot_grammar_v1=True), _silent(scene_id="S2"), treatment_dir=proj)["camera_motion"] == "static"


def test_short_line_gets_a_shorter_used_window_and_a_long_line_keeps_the_clip():
    short = _shot(_bible(shot_grammar_v1=True), _line(dialogue="It is mine."))
    plain = _shot(_bible(), _line(dialogue="It is mine."))
    assert plain["target_trim_duration_s"] is None and plain["duration_s"] == 10.0
    assert short["duration_s"] == 10.0 and 4.0 <= short["target_trim_duration_s"] <= 5.5
    assert short["dialogue_timing"] == plain["dialogue_timing"]
    assert ScreenplayCompiler.short_line_window_warning(short) is None
    assert ScreenplayCompiler.short_line_window_warning(plain)
    long_line = " ".join(["word"] * 17) + "."
    assert _shot(_bible(shot_grammar_v1=True), _line(dialogue=long_line))["target_trim_duration_s"] is None


def test_review_fixes_negated_band_odd_treatment_authored_trim_and_scene_turn_tokens(tmp_path):
    assert cs._band_move("never push in") is None and cs._band_move("do not pan") is None
    odd = tmp_path / "odd"
    odd.mkdir()
    (odd / "treatment.md").write_text('```json\n{"grammar": {"bands": 7, "camera_rules": 3}}\n```\n', encoding="utf-8")
    assert cs.read_grammar(odd)["rules"] == []
    assert _shot(_bible(shot_grammar_v1=True), _wide(), treatment_dir=odd)["camera_motion"] == "static"
    kept = _shot(_bible(shot_grammar_v1=True), _line(dialogue="It is mine.", duration_s=10, target_trim_duration_s=9))
    assert kept["target_trim_duration_s"] is None   # an authored trim is never replaced by the computed one (dialogue ignores it today)
    assert dp._Cast(_bible(addressee_v1=True)).addressee and not dp._Cast(_bible()).addressee
