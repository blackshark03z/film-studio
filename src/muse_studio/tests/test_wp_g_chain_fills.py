"""WP-G: deterministic chain fills (`world_rules.chain_fill_v1`, default OFF). Offline: no provider, no project files."""

import copy
import json

import pytest

from muse_studio.core import director_wiring as dw
from muse_studio.core.director_pass import DirectorPassConfig, run_director_pass

PROPS = [
    {"id": "PROP_TOWEL", "name": "white towel", "keywords": ["towel"],
     "state_tracking": {"B1": "on Ivan's shoulder", "B2": "gone, in the crowd"}},
    {"id": "PROP_PHONE", "name": "phone", "keywords": ["phone"], "state_tracking": {"B2": "on the floor"}},
    {"id": "PROP_MUG", "name": "coffee mug", "keywords": ["coffee", "mug"],
     "state_tracking": {"B2": "on the floor", "B6": "under the desk"}},
]


def _bible(on=True, props=PROPS):
    return {
        "world_rules": {"chain_fill_v1": True} if on else {},
        "characters": [{"id": "CHAR_ANNA", "name": "Anna Reyes"}, {"id": "CHAR_IVAN", "name": "Ivan Petrov"}],
        "locations": [{"id": "LOC_OFFICE", "name": "Office", "look_verbatim": "A small office. Blinds."}],
        "props_ledger": copy.deepcopy(props),
    }


def _beats(*actions, scenes=None):
    return [{
        "beat_id": f"B{i}", "shot_id": f"S{i}", "order": i, "chapter_id": "CH01",
        "scene_id": scenes[i - 1] if scenes else "SC01", "location": "LOC_OFFICE",
        "characters_present": ["CHAR_ANNA", "CHAR_IVAN"], "speaker": None, "dialogue": None,
        "framing": "Wide Shot", "lens_mm": 28, "action_summary": a, "source_start_s": float(i),
        "source_end_s": float(i) + 1,
    } for i, a in enumerate(actions, 1)]


HELD = copy.deepcopy(PROPS)
HELD[1]["state_tracking"] = {"B2": "in Anna's hand"}          # the ledger confirms the reach was completed

FLING = ("Anna rips the towel off Ivan's shoulder with one hand and flings it away toward the door; Ivan stays still.",
         "Anna steps back with her chin high.", "Ivan lifts his head.", "Ivan nods once.")
REACH = ("Anna reaches for the phone.", "Ivan watches her.", "Ivan nods once.", "Anna looks at Ivan.")


def _chain(report):
    return [a for a in report["added"] if a["class"] == "chain_step"]


def _codes(rows):
    return [r["code"] for r in rows if r["code"].startswith("CHAIN")]


def _by_id(report):
    return {b["beat_id"]: b for b in report["beats"]}


def test_a_released_prop_with_no_result_gets_a_grounded_insert():
    beats = _beats(*FLING)
    rep = run_director_pass(beats, _bible())
    [a] = _chain(rep)
    assert a["beat_id"] == "B1__dp_result_fling_towel_1" and a["source_beat_id"] == "B1"
    assert a["source_excerpt"] in FLING[0] and "towel" in a["source_excerpt"] and "flings it" in a["source_excerpt"]
    assert a["action_summary"].startswith("Insert: the white towel lands, in the crowd.")
    fill = _by_id(rep)[a["beat_id"]]
    assert fill["characters_present"] == [] and not fill["dialogue"] and fill["cutaway_type"] == "prop_insert"
    assert [b["beat_id"] for b in rep["beats"]].index(a["beat_id"]) == 1
    assert "CHAIN_ACTION_WITHOUT_RESULT" in _codes(rep["findings_before"])
    assert "CHAIN_ACTION_WITHOUT_RESULT" not in _codes(rep["findings_after"])
    assert len(_codes(rep["findings_after"])) < len(_codes(rep["findings_before"]))
    assert not [r for r in rep["findings_after"] if r["severity"] == "HARD"]


@pytest.mark.parametrize("action,expected", [
    ("Anna drops the coffee mug.", "Insert: the coffee mug lands, on the floor."),
    ("Anna smashes the mug on purpose.", "Insert: the coffee mug lies broken."),
    ("Anna picks up the mug and throws it.", "Insert: the coffee mug lands, on the floor."),
    ("Anna throws down the phone.", "Insert: the phone lands, on the floor."),
])
def test_result_wording_comes_from_the_verb_and_the_ledger(action, expected):
    [a] = _chain(run_director_pass(_beats(action, "Ivan watches.", "Ivan nods."), _bible()))
    assert a["action_summary"].startswith(expected) and a["source_excerpt"] in action


@pytest.mark.parametrize("actions", [
    ("Anna's smile drops for a beat.", "Ivan nods."),                       # no object
    ("Anna throws a quick jab.", "Ivan nods."),                             # not a ledger prop
    ("Anna drops the phone cord.", "Ivan nods."),                           # another object
    ("Anna does not drop the phone.", "Ivan nods."),                        # negated
    ("Anna almost drops the phone.", "Ivan nods."),                         # not realised
    ("Anna threatens to break the phone.", "Ivan nods."),
    ("Anna, as if to mock him, smashes the mug.", "Ivan nods."),
    ("If Anna drops the phone, Ivan wins.", "Ivan nods."),
    ("Anna says, \"Ivan drops the phone.\"", "Ivan nods."),
    ("Anna drops the phone.", "The phone lights up."),                      # seen again
    ("Anna drops the phone.", "Ivan catches it."),                          # caught
    ("Anna drops the phone.", "Ivan takes the handset."),
    ("Anna drops the phone and Ivan catches it.", "Ivan nods."),
    ("Anna drops the phone.", "Ivan nods.", "Ivan retrieves the handset."),
    ("Anna drops the phone into her bag.", "Ivan nods."),                   # goes into something
    ("Anna drops the phone on the hook.", "Ivan nods."),
    ("Anna tosses the mug from hand to hand.", "Ivan nods."),
    ("Anna tosses the phone in the air.", "Ivan nods."),
    ("Anna throws the towel over Ivan.", "Ivan nods."),
    ("Anna drops the mug off at the sink.", "Ivan nods."),
    ("Anna drops off the phone.", "Ivan nods."),
    ("Each time Anna drops the phone.", "Ivan nods."),
    ("In a flashback, Anna drops the phone.", "Ivan nods."),
    ("Ivan mocks how Anna drops the phone.", "Ivan nods."),
    ("Anna tosses the phone to Ivan.", "Ivan nods."),                       # goes to a person
    ("Anna throws the mug at him.", "Ivan nods."),
    ("Anna knocks the mug twice.", "Ivan nods."),                           # nothing moves
    ("Anna spills the coffee.", "Ivan nods."),                              # the liquid, not the mug
    ("Anna drops the coffee.", "Ivan nods."),
    ("Anna drops the phone and it lands face down.", "Ivan nods."),         # result shown
    ("Anna grabs the box and throws it.", "Ivan nods."),                    # "it" is not a ledger prop
    ("Anna holds the phone, unwraps a parcel and throws it.", "Ivan nods."),  # "it" is the parcel
    ("Anna smashes the mug, but only in her imagination.", "Ivan nods."),     # qualified afterwards
    ("Anna smashes the mug; only in her imagination.", "Ivan nods."),
    ("In her mind, Anna smashes the mug.", "Ivan nods."),
    ("Anna drops the phone, a gesture Ivan has seen only in rehearsal.", "Ivan nods."),
    ("Anna drops the phone and walks away.", "Ivan nods."),                   # a further clause: left as a finding
])
def test_no_result_is_invented(actions):
    assert _chain(run_director_pass(_beats(*actions), _bible())) == []


@pytest.mark.parametrize("actions", [
    ("Anna reaches toward Ivan.", "Ivan nods.", "Ivan looks."),             # a person
    ("Anna does not reach for the phone.", "Ivan nods.", "Ivan looks."),    # negated
    ("Anna almost reaches for the phone.", "Ivan nods."),
    ("Anna reaches for the phone but misses.", "Ivan nods."),               # the reach fails
    ("Anna reaches for the phone. It slides away.", "Ivan nods."),
    ("Anna looks at Ivan and reaches for the phone.", "Ivan nods."),        # subject not stated plainly
    ("Anna reaches for the phone.", "Ivan grabs her wrist."),               # the action follows
    ("Anna reaches for the phone and picks it up.", "Ivan nods."),          # completed in the same beat
    ("Anna reaches for the phone.", "Anna lifts it to her ear."),           # completed in the next shot
    ("Ivan reaches for the phone.", "Anna nods."),                          # the ledger puts it in another hand
])
def test_no_take_is_invented(actions):
    assert _chain(run_director_pass(_beats(*actions), _bible(props=HELD))) == []


def test_a_reach_without_ledger_confirmation_stays_a_finding():
    rep = run_director_pass(_beats(*REACH), _bible())
    assert _chain(rep) == [] and "CHAIN_SETUP_WITHOUT_ACTION" in _codes(rep["findings_after"])


def test_an_unrelated_movement_does_not_hide_the_gap():
    beats = _beats("Anna reaches for the phone.", "Ivan lifts his head.", "Anna speaks.")
    [a] = _chain(run_director_pass(beats, _bible(props=HELD)))
    assert a["action_summary"] == "Anna takes hold of the phone."


@pytest.mark.parametrize("state,expected", [
    ({"B2": "gone, under the desk"}, "Insert: the phone lands, under the desk."),
    ({"B3": "in a locked drawer"}, None),                                          # a later state is not this landing
    ({}, None),                                                                    # no resting place named
    ({"B2": "ringing"}, None),
    ({"B2": "in midair"}, None),                                                   # still moving
    ({"B2": "in the air"}, None),
    ({"B2": "on its way to the floor"}, None),
    ({"B2": "gripped by Ivan"}, None),                                             # someone has it
])
def test_only_the_state_right_after_the_action_is_quoted(state, expected):
    props = copy.deepcopy(PROPS)
    props[1]["state_tracking"] = state
    got = _chain(run_director_pass(_beats("Anna drops the phone.", "Ivan nods.", "Ivan sits."), _bible(props=props)))
    assert (not got) if expected is None else got[0]["action_summary"].startswith(expected)


@pytest.mark.parametrize("interception", [
    "Ivan intercepts the handset midair.",
    "Ivan lunges, plucking the handset from the air.",
])
@pytest.mark.parametrize("state", [{}, {"B2": "in Ivan's hand"}, {"B2": "on the floor"}])
def test_an_interception_never_gets_a_landing_insert(state, interception):
    props = copy.deepcopy(PROPS)
    props[1]["state_tracking"] = state
    beats = _beats("Anna drops the phone.", interception, "Ivan sits.")
    assert _chain(run_director_pass(beats, _bible(props=props))) == []


def test_words_that_match_two_ledger_props_name_neither():
    mugs = [{"id": f"PROP_{c.upper()}_MUG", "name": f"{c} mug", "keywords": ["mug"],
             "state_tracking": {"B2": "on the floor"}} for c in ("red", "blue")]
    assert _chain(run_director_pass(_beats("Anna drops her mug.", "Ivan nods."), _bible(props=mugs))) == []
    [a] = _chain(run_director_pass(_beats("Anna drops the blue mug.", "Ivan nods."), _bible(props=mugs)))
    assert a["action_summary"].startswith("Insert: the blue mug lands, on the floor.")


def test_a_rebuilt_result_never_takes_an_approved_id():
    source = _beats("Anna drops the phone. She smashes the mug.", "Ivan nods.", "Ivan sits.", "Ivan looks.")
    old = copy.deepcopy(_by_id(run_director_pass(copy.deepcopy(source), _bible()))["B1__dp_result_drop_phone_1"])
    source[1]["action_summary"] = "The phone rings."          # the phone result is no longer planned
    with pytest.raises(dw.DirectorPassError):
        dw.direct(_bible(), source, {old["beat_id"]: "still"}, [old])


def test_a_reach_for_a_ledger_prop_is_completed_without_the_drafter():
    calls = []
    rep = run_director_pass(_beats(*REACH), _bible(props=HELD), DirectorPassConfig(use_drafter=True),
                            drafter=lambda req: calls.append(req))
    [a] = _chain(rep)
    assert a["action_summary"] == "Anna takes hold of the phone." and a["source_excerpt"] == "reaches for the phone"
    assert not calls and _by_id(rep)[a["beat_id"]]["characters_present"] == ["CHAR_ANNA"]
    assert "CHAIN_SETUP_WITHOUT_ACTION" in _codes(rep["findings_before"])
    assert "CHAIN_SETUP_WITHOUT_ACTION" not in _codes(rep["findings_after"])
    assert not [r for r in rep["findings_after"] if r["severity"] == "HARD"]


def test_a_result_insert_stays_in_its_own_scene():
    beats = _beats("Ivan waits.", "Anna smashes the mug.", "Ivan reads.", "Anna sits.", scenes=["SC01", "SC01", "SC02", "SC02"])
    beats[2]["location"] = beats[3]["location"] = "LOC_HALL"
    ids = [b["beat_id"] for b in run_director_pass(beats, _bible(), DirectorPassConfig(max_fill_ratio=1.0))["beats"]]
    assert ids[ids.index("B2") + 1] == "B2__dp_result_smash_mug_1"


def test_older_chain_fill_keeps_its_id_and_the_new_one_follows():
    beats = _beats("Anna has just tossed the mug. She drops the phone.", "Ivan watches.", "Ivan nods.", "Ivan looks.")
    off = run_director_pass(copy.deepcopy(beats), _bible(on=False), DirectorPassConfig(max_fill_ratio=1.0))
    on = run_director_pass(copy.deepcopy(beats), _bible(), DirectorPassConfig(max_fill_ratio=1.0))
    old, new = _by_id(off)["B1__dp_chain_step1"], _by_id(on)["B1__dp_chain_step1"]
    assert (old["action_summary"], old["framing"]) == (new["action_summary"], new["framing"])
    assert _by_id(on)["B1__dp_result_drop_phone_1"]["action_summary"].startswith("Insert: the phone")


def test_cap_applies_and_a_frozen_fill_survives_it():
    beats = _beats(*(["Anna drops the phone.", "Ivan nods.", "Ivan looks.", "Ivan sits."] +
                     ["Anna drops the coffee mug.", "Ivan nods.", "Ivan looks.", "Ivan sits."]))
    cfg = DirectorPassConfig(max_fill_ratio=0.13)    # one fill
    rep = run_director_pass(copy.deepcopy(beats), _bible(), cfg)
    assert len(rep["added"]) == 1 and any(r["reason"] == "fill cap reached" for r in rep["rejected"])
    cfg = DirectorPassConfig(max_fill_ratio=0.13, frozen_beat_ids=frozenset({"B5__dp_result_drop_mug_1"}))
    kept = [a["beat_id"] for a in run_director_pass(copy.deepcopy(beats), _bible(), cfg)["added"]]
    assert kept == ["B5__dp_result_drop_mug_1"]


def test_rerun_adds_no_duplicate_and_ids_are_stable():
    first = run_director_pass(_beats(*FLING), _bible())
    again = run_director_pass(copy.deepcopy(first["beats"]), _bible())
    assert [b["beat_id"] for b in again["beats"]] == [b["beat_id"] for b in first["beats"]]
    assert [b["action_summary"] for b in again["beats"]] == [b["action_summary"] for b in first["beats"]]


def test_an_approved_fill_is_kept_verbatim_in_its_rebuilt_position():
    source = _beats(*FLING)
    old = copy.deepcopy(_by_id(run_director_pass(copy.deepcopy(source), _bible()))["B1__dp_result_fling_towel_1"])
    old["order"], old["action_summary"] = 9, "Insert: the approved towel."
    rep = dw.direct(_bible(), source, {"B1__dp_result_fling_towel_1": "still"}, [old])
    fill = _by_id(rep)["B1__dp_result_fling_towel_1"]
    assert fill["action_summary"] == "Insert: the approved towel." and fill["order"] == 2


@pytest.mark.parametrize("actions", [FLING, REACH])
def test_flag_off_changes_nothing(actions):
    base = run_director_pass(_beats(*actions), {**_bible(on=False, props=HELD), "world_rules": {}})
    for value in (False, "true", 1, None):
        bible = _bible(on=False, props=HELD)
        bible["world_rules"] = {"chain_fill_v1": value}
        rep = run_director_pass(_beats(*actions), bible)
        assert json.dumps(rep, sort_keys=True) == json.dumps(base, sort_keys=True)
    assert _chain(base) == []


def test_inputs_hash_reads_the_flag_only_while_on():
    off, on = _bible(on=False), _bible()
    explicit = _bible(on=False)
    explicit["world_rules"] = {"chain_fill_v1": False}
    assert dw.inputs_sha256(off) == dw.inputs_sha256(explicit)
    assert dw.inputs_sha256(off) != dw.inputs_sha256(on)
