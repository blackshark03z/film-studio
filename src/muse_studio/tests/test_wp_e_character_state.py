"""WP-E character_state_v1 (default OFF, needs causal_state_v1): per-character state ledger, per-attribute keyframe
merge (H12) and ordered state changes in ``multi_action_warning`` (H11)."""

from __future__ import annotations

import json
from pathlib import Path

import causal_fixture as cf
from muse_studio.core import causal_state as cs
from muse_studio.core import take_chaining as tc
from muse_studio.core.screenplay_compiler import ScreenplayCompiler
from test_causal_state_v1 import GOLDEN_OFF

MATCH = ScreenplayCompiler._match_window_key
INJURY = "cut over the left eyebrow, still bleeding"


def _bible(*, character: bool = True, ledger=None):
    bible = cf.bible(causal=True, extra_rules={"character_state_v1": True} if character else None)
    andre = next(c for c in bible["characters"] if c["id"] == "CHAR_ANDRE")
    andre["character_state"] = ledger if ledger is not None else {"B1": {"injury": INJURY}}
    return bible


def _compile(project: Path):
    _, _, manifest = ScreenplayCompiler.compile_project_dir(project)
    return manifest


def _project(tmp_path: Path, bible) -> Path:
    p = cf.make_project(tmp_path / "p", causal=True)
    (p / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    return p


# ------------------------------------------------------------------------------------------------------ flag off
def test_character_state_without_any_flag_is_byte_identical(tmp_path):
    bible = cf.bible()
    next(c for c in bible["characters"] if c["id"] == "CHAR_ANDRE")["character_state"] = {"B1": {"injury": INJURY}}
    p = cf.make_project(tmp_path / "p")
    (p / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    assert cf.digest(p)[0] == GOLDEN_OFF


def test_causal_on_character_flag_off_ignores_the_ledger(tmp_path):
    project = _project(tmp_path, _bible(character=False))
    with_ledger = _compile(project)
    plain_bible = _bible(character=False)
    next(c for c in plain_bible["characters"] if c["id"] == "CHAR_ANDRE").pop("character_state")
    (project / "story_bible.json").write_text(json.dumps(plain_bible), encoding="utf-8")
    plain = _compile(project)
    assert json.dumps(with_ledger["shots"], sort_keys=True) == json.dumps(plain["shots"], sort_keys=True)
    assert not any("CHAR_ANDRE." in k for s in with_ledger["shots"] for k in s["state_in"])


def test_character_flag_needs_causal_flag():
    bible = cf.bible(extra_rules={"character_state_v1": True})
    assert not cs.character_state_enabled(bible)
    assert cs.character_state_enabled(_bible())
    res = cs.resolve(bible, cf.beats(), MATCH)
    assert all(not k.startswith("CHAR_") for r in res for k in r["state_in"])


# ------------------------------------------------------------------------------------------------- ledger carry
def test_injury_is_carried_until_an_authored_entry_clears_it():
    bible = _bible(ledger={"B1": {"injury": INJURY}, "B11": {"injury": "healed"}})
    res = cs.resolve(bible, cf.beats(), MATCH)
    key = "CHAR_ANDRE.injury"
    assert res[0]["state_in"][key] == INJURY and res[0]["state_out"][key] == INJURY
    for i in range(1, 10):  # B2..B10: Andre is off screen or silent, the state is still carried
        assert res[i]["state_in"][key] == INJURY, i
    assert res[10]["state_in"][key] == INJURY and res[10]["state_out"][key] == cs.CLEARED
    assert key in res[10]["changed"]
    assert res[11]["state_in"][key] == cs.CLEARED


def test_a_first_entry_caused_by_the_beat_is_a_result_not_a_start():
    bible = _bible(ledger={"B1": {"wet": "soaked to the skin"}})
    beats = cf.beats()
    beats[0]["action_summary"] = "Andre slips and falls into the trough."
    res = cs.resolve(bible, beats, MATCH)
    assert "CHAR_ANDRE.wet" not in res[0]["state_in"]
    assert res[0]["state_out"]["CHAR_ANDRE.wet"] == "soaked to the skin"
    assert [w["code"] for w in res[0]["warnings"]] == [cs.STATE_FIRST_AT_CHANGE]
    assert res[1]["state_in"]["CHAR_ANDRE.wet"] == "soaked to the skin"


def test_no_state_is_invented_without_a_source_beat():
    res = cs.resolve(_bible(ledger={}), cf.beats(), MATCH)
    assert all(not k.startswith("CHAR_") for r in res for k in r["state_in"])


def test_chapter_window_resets_a_character_attribute():
    bible = _bible(ledger={"B1": {"dirty": "mud to the knees"}, "CH02": {"dirty": "clean"}})
    beats = cf.beats()
    for b in beats[6:]:
        b["chapter_id"] = "CH02"
    res = cs.resolve(bible, beats, MATCH)
    assert res[5]["state_in"]["CHAR_ANDRE.dirty"] == "mud to the knees"
    assert res[6]["state_in"]["CHAR_ANDRE.dirty"] == cs.CLEARED
    assert any(w["code"] == cs.STATE_CHAPTER_RESET for w in res[6]["warnings"])


# ------------------------------------------------------------------------------------- H12 per-attribute merge
def test_opening_state_naming_the_pose_keeps_the_injury_in_the_still():
    bible = _bible()
    beats = cf.beats()
    beats[4]["opening_state"] = "Andre stands square to the fence post, arms at his sides."
    state = cs.resolve(bible, beats, MATCH)[4]
    ids = ["CHAR_ANDRE.injury"]
    assert cs.keyframe_state_text(state, ids, bible, beats[4]["opening_state"], True) == f"Andre (injury): {INJURY}"
    # the opening state names the injury itself: it wins on that attribute only
    assert cs.keyframe_state_text(state, ids, bible, "Andre stands with a bleeding cut on his brow.", True) == ""


def test_opening_state_wins_only_on_the_clauses_it_names_for_a_prop():
    bible = cf.bible(causal=True)
    state = {"state_in": {"PROP_BUCKET": "held in Andre's right hand, handle cracked, nails spilling"}}
    opening = "Andre holds the bucket of nails against his hip."
    old = cs.keyframe_state_text(state, ["PROP_BUCKET"], bible, opening)
    assert old == ""  # legacy behaviour: the whole entity is dropped
    new = cs.keyframe_state_text(state, ["PROP_BUCKET"], bible, opening, True)
    assert "handle cracked" in new and "held in" not in new
    assert cs.keyframe_state_text(state, ["PROP_BUCKET"], bible, "Bryce stands by the gate.", True) == (
        "a dented metal bucket of nails: held in Andre's right hand, handle cracked, nails spilling")


# ------------------------------------------------------------------------------------------- H11 state changes
def test_two_ordered_state_changes_in_one_beat_warn_only_with_the_flag():
    beat = {"beat_id": "B9", "action_summary": "Andre opens the gate and drops the bucket."}
    assert cs.multi_action_warning(beat) is None  # legacy: contact verbs only
    warn = cs.multi_action_warning(beat, True)
    assert warn.startswith("MULTI_DEPENDENT_ACTION (B9): 2 dependent") and "open" in warn and "drop" in warn
    one = {"beat_id": "B9", "action_summary": "Andre opens his eyes and looks at the gate."}
    assert cs.multi_action_warning(one, True) is None
    contact = {"beat_id": "B9", "action_summary": "Bryce kicks the bucket and shoves Andre."}
    assert cs.multi_action_warning(contact, True) and cs.multi_action_warning(contact)


# ------------------------------------------------------------------------------------------ take chaining + compile
def test_take_chaining_carries_the_authored_character_state():
    bible = _bible(ledger={"B1": {"injury": INJURY, "wet": "soaked"}, "B3": {"injury": "healed"}})
    shots = [
        {"shot_id": "S1", "order": 1, "beat_id": "B1", "chapter_id": "CH01", "location": "LOC_YARD",
         "characters_present": ["CHAR_ANDRE"], "action_summary": "Andre stands.",
         "state_in": {"CHAR_ANDRE.injury": INJURY}},
        {"shot_id": "S2", "order": 2, "beat_id": "B2", "chapter_id": "CH01", "location": "LOC_YARD",
         "characters_present": ["CHAR_ANDRE"], "action_summary": "Andre stands.",
         "state_in": {"CHAR_ANDRE.injury": cs.CLEARED}},
    ]
    on = tc.continuity_states(bible, [], shots)
    assert on["S1"]["characters"]["CHAR_ANDRE"]["injury"] == INJURY
    assert on["S2"]["characters"]["CHAR_ANDRE"]["injury"] is None
    off = tc.continuity_states(_bible(character=False), [], shots)
    assert off["S1"]["characters"]["CHAR_ANDRE"]["injury"] is None


def test_compile_puts_the_character_state_in_the_still_and_the_video_note(tmp_path):
    bible = _bible()
    manifest = _compile(_project(tmp_path, bible))
    by = {s["beat_id"]: s for s in manifest["shots"]}
    assert by["B4"]["state_in"]["CHAR_ANDRE.injury"] == INJURY
    assert f"Andre (injury): {INJURY}" in by["B4"]["kf_state_in"]
    assert "Andre (injury)" not in by["B2"]["kf_state_in"]  # Bryce and the kid are on screen, not Andre
    assert "Character continuity (Andre, injury)" in by["B4"]["compiled_prompt"]


# ------------------------------------------------------------------------------------------- review round 1 fixes
def test_a_plain_beat_window_never_reaches_an_inserted_series_beat():
    beats = cf.beats()
    beats[0]["beat_id"] = "BA05"
    res = cs.resolve(_bible(ledger={"B5": {"injury": INJURY}}), beats, MATCH)
    assert "CHAR_ANDRE.injury" not in res[0]["state_in"] and "CHAR_ANDRE.injury" not in res[0]["state_out"]


def test_a_dotted_prop_id_stays_a_prop():
    state = {"state_in": {"PROP_BUCKET.wet": "full"}, "state_out": {"PROP_BUCKET.wet": "full"}}
    for bible in (cf.bible(causal=True), _bible()):
        bible["props_ledger"][0]["id"] = "PROP_BUCKET.wet"
        assert cs.video_state_note("PROP_BUCKET.wet", state, bible).startswith("Prop continuity")


def test_a_first_character_state_caused_by_the_action_keeps_the_action_out_of_the_still():
    beats = cf.beats()
    beats[0]["action_summary"] = "Andre falls into the trough and comes up soaked."
    state = cs.resolve(_bible(ledger={"B1": {"wet": "soaked"}}), beats, MATCH)[0]
    state["changed"] = []
    assert cs.state_changes(state)
    assert not cs.state_changes({"changed": [], "warnings": [{"code": cs.STATE_FIRST_AT_CHANGE, "entity": "PROP_X"}]})


def test_another_characters_description_does_not_hide_this_ones_state():
    bible = _bible()
    assert not cs.opening_names_attr("Bryce is wet beside Andre.", "CHAR_ANDRE", "wet", bible)
    assert cs.opening_names_attr("Andre stands, dripping wet, facing Bryce.", "CHAR_ANDRE", "wet", bible)
    assert cs.opening_names_attr("Soaking wet at the gate.", "CHAR_ANDRE", "wet", bible)
    assert not cs.opening_names_attr("Andre adjusts his scarf by the broken fence.", "CHAR_ANDRE", "injury", bible)


def test_partial_recovery_is_not_a_clear():
    text = "no longer bleeding, still bruised"
    res = cs.resolve(_bible(ledger={"B1": {"injury": text}}), cf.beats(), MATCH)
    assert res[0]["state_in"]["CHAR_ANDRE.injury"] == text


def test_described_states_are_not_actions():
    for text in ("Andre stands beside the open gate and empty bucket.", "The gate stays closed beside the half-filled pail."):
        assert cs.multi_action_warning({"beat_id": "X", "action_summary": text}, True) is None, text
    assert cs.multi_action_warning({"beat_id": "X", "action_summary": "Andre sits, opens the box and spills it."}, True)


def test_authored_state_in_for_a_character_is_not_written_twice(tmp_path):
    p = _project(tmp_path, _bible())
    beats = cf.beats()
    beats[3]["state_in"] = {"CHAR_ANDRE.injury": "split lip"}
    (p / "beats.json").write_text(json.dumps(beats), encoding="utf-8")
    shot = {s["beat_id"]: s for s in _compile(p)["shots"]}["B4"]
    assert shot["kf_state_in"].count("Andre (injury)") == 1
    assert shot["compiled_prompt"].count("Character continuity (Andre, injury)") == 1


def test_take_chaining_opening_wins_and_wardrobe_condition_travels():
    bible = _bible(ledger={"B1": {"wet": "soaked", "wardrobe": "left sleeve torn"}})
    shot = {"shot_id": "S1", "order": 1, "beat_id": "B2", "chapter_id": "CH01", "location": "LOC_YARD",
            "characters_present": ["CHAR_ANDRE"], "action_summary": "Andre stands.", "opening_state": "Andre is dry.",
            "state_in": {"CHAR_ANDRE.wet": "soaked", "CHAR_ANDRE.wardrobe": "left sleeve torn"}}
    state = tc.continuity_states(bible, [], [shot])["S1"]
    assert state["characters"]["CHAR_ANDRE"]["wet"] is None
    assert "wardrobe condition left sleeve torn" in tc.continuity_sentence(state)
    off = tc.continuity_states(_bible(character=False), [], [shot])["S1"]
    assert "wardrobe_state" not in off["characters"]["CHAR_ANDRE"]


def test_naming_the_outfit_keeps_its_condition_and_an_adjective_follows_its_name():
    bible = _bible()
    assert not cs.opening_names_attr("Andre wears his blue jacket.", "CHAR_ANDRE", "wardrobe", bible)
    assert cs.opening_names_attr("Andre's sleeve is rolled up.", "CHAR_ANDRE", "wardrobe", bible)
    opening = "Andre watches a wet Bryce cross the yard."
    assert not cs.opening_names_attr(opening, "CHAR_ANDRE", "wet", bible)
    assert cs.opening_names_attr(opening, "CHAR_BRYCE", "wet", bible)
    assert cs.opening_attr_sentence("Andre has a sprained wrist.", "CHAR_ANDRE", "injury", bible)


def test_a_prop_id_shaped_like_a_character_key_keeps_its_own_state():
    bible = _bible(ledger={"B1": {"wet": "soaked"}})
    bible["props_ledger"] = [{"id": "CHAR_ANDRE.wet", "name": "bucket", "state_tracking": {"B1": "full of nails"}}]
    res = cs.resolve(bible, [{"beat_id": "B1", "chapter_id": "CH01", "characters_present": ["CHAR_ANDRE"],
                              "action_summary": "Andre waits."}], ScreenplayCompiler._match_window_key)
    assert res[0]["state_out"]["CHAR_ANDRE.wet"] == "full of nails"
