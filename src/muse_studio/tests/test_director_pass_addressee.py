"""Addressee / listener resolution in director_pass (2026-11-26 review, verdict 4).

The AP1 preproduction writes the interaction contract as a STRING ("addressee=Andre off screen-right; listener=...").
Before the fix the pass read no addressee from it: B405 (Bryce + student in frame, line to Andre off-frame) gave the
student as listener, and B406 (Andre alone, line to Bryce off-frame) gave no listener at all."""
from muse_studio.core.director_pass import (
    _Cast,
    _addressee_id,
    _addressee_side,
    _listener_anchor,
    _listener_of,
    _plan_fills,
    DirectorPassConfig,
)


def _bible(**rules):
    return {
        "characters": [
            {"id": "CHAR_ANDRE", "name": "Andre Quinn"},
            {"id": "CHAR_BRYCE", "name": "Bryce Holden"},
            {"id": "CHAR_DEBORAH", "name": "Deborah Quinn"},
            {"id": "CHAR_STUDENT", "name": "Bryce's student"},
        ],
        "locations": [{"id": "LOC_YARD", "name": "Farmyard", "look_verbatim": "A dusty farmyard with a fence."}],
        "world_rules": dict(rules),
    }


# verbatim from farmer_agy_3min beats.json (read-only evidence)
B405 = {
    "beat_id": "B405", "characters_present": ["CHAR_BRYCE", "CHAR_STUDENT"], "speaker": "Bryce Holden",
    "dialogue": "Let's see if our friend grew a backbone since last time.",
    "contract": "addressee=Andre off screen-right; listener=OFFSCREEN_ANCHORED (Andre at fence on screen-right); "
                "gaze=both looking screen-right; prop custody: Bryce holds phone at chest, student holds second "
                "phone raised.",
    "addressee": None, "listener_anchor": None, "listener_side": None, "framing": "Medium Two-Shot",
}
B406 = {
    "beat_id": "B406", "characters_present": ["CHAR_ANDRE"], "speaker": "Andre Quinn",
    "dialogue": "You're on my land.",
    "contract": "addressee=Bryce off screen-left; listener=OFFSCREEN_ANCHORED (Bryce on gravel drive screen-left); "
                "gaze=Andre steady screen-left; prop custody: Andre's hands empty.",
    "addressee": None, "listener_anchor": None, "listener_side": None, "framing": "Medium Close-up",
}
B404 = {
    "beat_id": "B404", "characters_present": ["CHAR_BRYCE"], "speaker": "Bryce Holden",
    "dialogue": "We're here at the famous Quinn farm, folks.",
    "contract": "addressee=phone audience and Andre off screen-right; listener=OFFSCREEN_ANCHORED (Andre at fence "
                "on screen-right); gaze=Bryce glancing between phone and screen-right",
    "framing": "Medium Close-up",
}


def test_b405_addressee_is_andre_not_the_student():
    cast = _Cast(_bible())
    assert _addressee_id(B405, cast) == "CHAR_ANDRE"
    assert _listener_of(B405, cast) == "CHAR_ANDRE"


def test_b406_off_frame_addressee_is_the_listener():
    cast = _Cast(_bible())
    assert _addressee_id(B406, cast) == "CHAR_BRYCE"
    assert _listener_of(B406, cast) == "CHAR_BRYCE"   # not in characters_present, still the listener


def test_phrase_addressee_skips_non_characters_and_the_speaker():
    cast = _Cast(_bible())
    assert _addressee_id(B404, cast) == "CHAR_ANDRE"
    self_talk = dict(B406, contract="addressee=Andre himself; listener=NONE")
    assert _addressee_id(self_talk, cast) is None
    assert _listener_of(self_talk, cast) is None


def test_off_frame_side_comes_from_the_contract_then_blocking():
    assert _addressee_side(B405) == "right"
    assert _addressee_side(B406) == "left"
    bare = dict(B406, contract="addressee=Bryce; listener=OFFSCREEN_ANCHORED")
    assert _addressee_side(bare) is None
    assert _addressee_side(bare, {"CHAR_BRYCE": {"side": "left", "depth": "front"}}, "CHAR_BRYCE") == "left"


def test_anchor_character_is_an_id():
    cast = _Cast(_bible())
    anchor = _listener_anchor(B405, cast)
    assert anchor == {"mode": "OFFSCREEN_ANCHORED", "side": "right", "character": "CHAR_ANDRE"}


def test_arrow_contract_and_id_forms_still_resolve():
    cast = _Cast(_bible())
    arrow = {"speaker": "Bryce Holden", "characters_present": ["CHAR_BRYCE"],
             "contract": "Bryce -> Andre; in person; listener OFFSCREEN_ANCHORED right; gaze right"}
    assert _addressee_id(arrow, cast) == "CHAR_ANDRE"
    by_id = {"speaker": "Bryce Holden", "characters_present": ["CHAR_BRYCE", "CHAR_STUDENT"],
             "addressee": "CHAR_STUDENT"}
    assert _listener_of(by_id, cast) == "CHAR_STUDENT"
    no_addressee = {"speaker": "Bryce Holden", "characters_present": ["CHAR_BRYCE", "CHAR_STUDENT"]}
    assert _listener_of(no_addressee, cast) == "CHAR_STUDENT"


def _run(beats, bible):
    return _plan_fills(beats, bible, _Cast(bible), DirectorPassConfig(), None, [])


def _monologue(contract, *, establish=True):
    out = []
    if establish:   # Bryce is physically in the scene before the run of lines to him
        out.append({"beat_id": "B0", "shot_id": "S0", "order": 0, "chapter_id": "CH01", "scene_id": "SC1",
                    "location": "LOC_YARD", "characters_present": ["CHAR_ANDRE", "CHAR_BRYCE"], "speaker": None,
                    "dialogue": None, "framing": "Wide Shot", "action_summary": "Andre faces Bryce across the yard.",
                    "source_start_s": 0.0, "source_end_s": 1.0})
    for i in range(1, 6):
        out.append({"beat_id": f"B{i}", "shot_id": f"S{i}", "order": i, "chapter_id": "CH01", "scene_id": "SC1",
                    "location": "LOC_YARD", "characters_present": ["CHAR_ANDRE"], "speaker": "Andre Quinn",
                    "dialogue": f"Line {i}.", "framing": "Medium Close-up",
                    "action_summary": "Andre speaks calmly.", "contract": contract,
                    "source_start_s": float(i), "source_end_s": float(i) + 1})
    return out


def test_listener_fill_frames_the_off_frame_addressee_on_its_side():
    bible = _bible()
    fills = [f for f in _run(_monologue("addressee=Bryce off screen-left; listener=OFFSCREEN_ANCHORED"), bible)
             if f.cls == "listener"]
    assert fills, "a run of lines to an off-frame addressee must plan a listener shot"
    beat = fills[0].beat
    assert beat["characters_present"] == ["CHAR_BRYCE"]
    assert "from screen-left, eyes toward screen-right" in beat["action_summary"]


def test_listener_fill_side_from_blocking_when_contract_has_none():
    bible = _bible(blocking_v1=True)
    bible["scene_blocking"] = {"SC1": {"present": ["CHAR_ANDRE", "CHAR_BRYCE"],
                                       "marks": {"CHAR_BRYCE": {"side": "right"}, "CHAR_ANDRE": {"side": "left"}}}}
    beats = _monologue("addressee=Bryce; listener=OFFSCREEN_ANCHORED", establish=False)
    fills = [f for f in _run(beats, bible) if f.cls == "listener"]
    assert fills and "from screen-right, eyes toward screen-left" in fills[0].beat["action_summary"]


def test_no_listener_shot_for_an_addressee_never_in_the_scene():
    bible = _bible()
    beats = _monologue("addressee=Bryce off screen-left; listener=OFFSCREEN_ANCHORED", establish=False)
    assert not [f for f in _run(beats, bible) if f.cls == "listener"]


def test_no_listener_shot_before_the_addressee_arrives():
    bible = _bible()
    beats = _monologue("addressee=Bryce off screen-left; listener=OFFSCREEN_ANCHORED", establish=False)
    beats.append({"beat_id": "B9", "shot_id": "S9", "order": 9, "chapter_id": "CH01", "scene_id": "SC1",
                  "location": "LOC_YARD", "characters_present": ["CHAR_ANDRE", "CHAR_BRYCE"], "speaker": None,
                  "dialogue": None, "framing": "Wide Shot", "action_summary": "Bryce walks up to the fence.",
                  "source_start_s": 9.0, "source_end_s": 10.0})
    assert not [f for f in _run(beats, bible) if f.cls == "listener"]


def test_no_listener_shot_after_the_addressee_exits_under_blocking():
    bible = _bible(blocking_v1=True)
    beats = _monologue("addressee=Bryce off screen-left; listener=OFFSCREEN_ANCHORED")
    beats[0]["blocking"] = {"exits": ["CHAR_BRYCE"]}
    assert not [f for f in _run(beats, bible) if f.cls == "listener"]


def test_dict_contract_anchor_side_wins_over_blocking():
    marks = {"CHAR_BRYCE": {"side": "right", "depth": "front"}}
    b = {"speaker": "Andre Quinn", "characters_present": ["CHAR_ANDRE"],
         "contract": {"addressee": "CHAR_BRYCE", "listener_anchor": {"mode": "OFFSCREEN_ANCHORED", "side": "left"}}}
    assert _addressee_side(b, marks, "CHAR_BRYCE") == "left"
