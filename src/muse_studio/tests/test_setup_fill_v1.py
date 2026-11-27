"""setup_fill_v1 (S1 group 7): CHAIN_ACTION_WITHOUT_SETUP gets a deterministic approach shot before a contact verb.

Needs chain_fill_v1. Offline: no provider, no project files. Flag off keeps the report identical."""
import copy
import json

import pytest

from muse_studio.core.director_pass import run_director_pass, setup_fill_enabled

CHARS = [{"id": "CHAR_ANNA", "name": "Anna Reyes"}, {"id": "CHAR_IVAN", "name": "Ivan Petrov"},
         {"id": "CHAR_STUDENT", "name": "Anna's Student"}]


def _bible(**rules):
    return {"world_rules": {"chain_fill_v1": True, **rules}, "characters": copy.deepcopy(CHARS),
            "locations": [{"id": "LOC_GYM", "name": "Gym", "look_verbatim": "A bare gym."}],
            "props_ledger": []}


def _beats(*actions, present=("CHAR_ANNA", "CHAR_IVAN"), pad=8):
    actions = list(actions) + ["Ivan breathes out."] * pad   # the fill cap is 25% of the source beats
    return [{
        "beat_id": f"B{i}", "shot_id": f"S{i}", "order": i, "chapter_id": "CH01", "scene_id": "SC01",
        "location": "LOC_GYM", "characters_present": list(present), "speaker": None, "dialogue": None,
        "framing": "Medium Shot", "lens_mm": 50, "action_summary": a, "source_start_s": float(i),
        "source_end_s": float(i) + 1,
    } for i, a in enumerate(actions, 1)]


def _setup_codes(rep, key="findings_after"):
    return [r["code"] for r in rep[key] if r["code"] == "CHAIN_ACTION_WITHOUT_SETUP"]


def _setup_fills(rep):
    return [a for a in rep["added"] if "__dp_setup_" in a["beat_id"]]


SLAP = ("Ivan looks at the mat.", "Anna slaps Ivan's offered hand away and turns her back.", "Ivan stands still.",
        "Ivan lets out a breath.")


def test_a_contact_on_a_person_gets_an_approach_shot_before_it():
    rep = run_director_pass(_beats(*SLAP), _bible(setup_fill_v1=True))
    [a] = _setup_fills(rep)
    assert a["beat_id"] == "B2__dp_setup_slap_1" and a["class"] == "chain_step" and a["source_beat_id"] == "B2"
    assert a["framing"] == "Medium Wide Shot"
    assert a["action_summary"] == "Anna closes the distance to Ivan, one hand drawing back."
    order = [b["beat_id"] for b in rep["beats"]]
    assert order.index("B2__dp_setup_slap_1") == order.index("B2") - 1
    fill = next(b for b in rep["beats"] if b["beat_id"] == "B2__dp_setup_slap_1")
    assert fill["characters_present"] == ["CHAR_ANNA", "CHAR_IVAN"] and not fill["dialogue"]
    assert fill["lead_face_required"] is False
    assert _setup_codes(rep, "findings_before") == ["CHAIN_ACTION_WITHOUT_SETUP"]
    assert _setup_codes(rep) == []
    assert not [r for r in rep["findings_after"] if r["severity"] == "HARD"]


def test_a_kick_sets_the_weight_instead_of_the_hand():
    beats = _beats("Ivan waits.", "Anna whips round in a spinning kick that sweeps past Ivan's ribs.", "Ivan steps back.")
    rep = run_director_pass(beats, _bible(setup_fill_v1=True))
    [a] = _setup_fills(rep)
    assert a["beat_id"] == "B2__dp_setup_kick_1"
    assert a["action_summary"] == "Anna closes the distance to Ivan and sets the weight on the back foot."
    assert _setup_codes(rep) == []


def test_a_dangling_possessive_name_is_spelled_out():
    beats = _beats("Ivan waits.", "Ivan shoves the student's hand away.", "Ivan nods.",
                   present=("CHAR_IVAN", "CHAR_STUDENT"))
    rep = run_director_pass(beats, _bible(setup_fill_v1=True))
    [a] = _setup_fills(rep)
    assert a["action_summary"] == "Ivan closes the distance to Anna's Student, one hand drawing back."


def test_flag_off_report_is_identical():
    beats = _beats(*SLAP)
    plain = run_director_pass(copy.deepcopy(beats), _bible())
    for value in (False, "true", 1, None):
        other = run_director_pass(copy.deepcopy(beats), _bible(setup_fill_v1=value))
        assert json.dumps(other, sort_keys=True) == json.dumps(plain, sort_keys=True)
    assert _setup_fills(plain) == [] and _setup_codes(plain) == ["CHAIN_ACTION_WITHOUT_SETUP"]


def test_needs_chain_fill_v1():
    bible = _bible(setup_fill_v1=True)
    bible["world_rules"].pop("chain_fill_v1")
    assert setup_fill_enabled(bible) is False
    assert _setup_fills(run_director_pass(_beats(*SLAP), bible)) == []


@pytest.mark.parametrize("text", [
    "Anna slaps a banded stack of cash flat onto the table; Ivan's hands stop above it.",   # an object, not a person
    "Anna sprints across the yard, dust kicking up behind her boots.",                      # a noun use
    "Anna presses a tissue to her cheek, tears on her face, her eyes on Ivan off-frame.",   # not an action on Ivan
    "A single gavel strike is heard as Anna rises.",                                        # no actor
])
def test_no_person_on_both_ends_no_fill(text):
    rep = run_director_pass(_beats("Ivan waits.", text, "Ivan nods."), _bible(setup_fill_v1=True))
    assert _setup_fills(rep) == []
    assert any("no person on both ends" in r["reason"] for r in rep["rejected"]) or "slap" not in text


def test_target_must_be_in_the_shot():
    beats = _beats("Ivan waits.", "Anna slaps Ivan's hand away.", "Ivan nods.", present=("CHAR_ANNA",))
    assert _setup_fills(run_director_pass(beats, _bible(setup_fill_v1=True))) == []


@pytest.mark.parametrize("beats", [
    _beats("Anna steps closer to Ivan.", "Anna slaps Ivan's hand away.", "Ivan nods."),               # shown before
    _beats("Ivan waits.", "Anna lunges at Ivan and slaps his hand away.", "Ivan nods."),              # in the beat
])
def test_an_approach_already_shown_adds_nothing(beats):
    rep = run_director_pass(beats, _bible(setup_fill_v1=True))
    assert _setup_fills(rep) == [] and _setup_codes(rep) == []


def test_an_ids_follow_the_content_not_the_order():
    # a second fill series earlier in the film must not renumber this one
    beats = _beats("Ivan waits.", "Anna rips the cloth off Ivan's shoulder.", "Ivan nods.", "Ivan waits.",
                   "Anna slaps Ivan's hand away.", "Ivan nods.")
    ids = [a["beat_id"] for a in _setup_fills(run_director_pass(beats, _bible(setup_fill_v1=True)))]
    assert ids == ["B2__dp_setup_rip_1", "B5__dp_setup_slap_1"]
