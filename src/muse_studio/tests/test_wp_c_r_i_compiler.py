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
