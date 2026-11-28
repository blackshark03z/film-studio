"""gap_g1_v1 S21: one blow + its reaction per shot; a beat that packs more is a HARD finding the director splits."""

import pytest

from muse_studio.core import gap_g1 as g1
from muse_studio.core import preprod_director as pd
from muse_studio.core import preprod_review as rv
from muse_studio.tests.test_preprod_review import _beat_mini, _bible_mini
from muse_studio.tests.test_wp_mf_preprod_director import _finished, _state

TWO = "Bryce punches Andre in the jaw, then Andre kicks him in the ribs."


@pytest.mark.parametrize("text", [
    TWO,
    "Bryce shoves Andre; Andre swings at his face.",
    "Andre slaps Bryce and tackles him to the ground.",
])
def test_two_blows_are_counted(text):
    assert g1.blow_count(text) >= 2


@pytest.mark.parametrize("text", [
    "Bryce punches Andre in the jaw; Andre staggers back and blocks.",
    "Andre and Bryce shake hands and hug.",
    "Andre kicks the door and slaps the table.",
    "Andre hits the table; the door swings shut.",
    'Andre says "I will punch you and kick you."',
])
def test_one_blow_or_no_fight_is_fine(text):
    assert g1.blow_count(text) <= 1


@pytest.mark.parametrize("text", [
    "Andre swings his fist and punches Bryce in the jaw.",
    "Andre lunges forward and tackles him.",
    "Andre swings his arm and hits him.",
])
def test_a_wind_up_and_its_contact_are_one_blow(text):
    assert g1.blow_count(text) == 1


@pytest.mark.parametrize("text", [
    "Andre shoves Bryce in the chest; Bryce swings his arms to keep his balance.",
    "Andre punches Bryce, who slams into the wall, his arm flailing.",
    "Andre hits Bryce; Bryce hits his shoulder against the wall.",
    "Andre hits him in the jaw, and Bryce hits his head on the door frame.",
    "Andre punches Bryce; Bryce slams his back into the fence.",
])
def test_the_receivers_recoil_is_no_second_blow(text):
    assert g1.blow_count(text) == 1


@pytest.mark.parametrize("text", [
    "Andre swings at him, and Bryce kicks him.",
    "Andre swings at him and kicks him.",
    "Andre swings at his head, misses, and punches him in the gut.",
    "Andre punches him in the jaw and swings at him again.",
    "Andre slams him into the wall and punches him in the gut.",
    "Andre lunges at Bryce, punches him in the gut and kicks him.",
    "Andre hits him in the jaw; Bryce hits Andre in the ribs.",
    "Andre hits him in the jaw; Bryce hits his shoulder against the wall, then hits Andre in the ribs.",
    "Andre slams his fist into Bryce's face; Bryce slams his shoulder into Andre's chest.",
])
def test_two_attacks_stay_two_blows(text):
    assert g1.blow_count(text) == 2


def _rows(bible, beats):
    return [f for f in rv._g1_rows(bible, beats) if f["class"] == g1.MULTI_BLOW]


def test_review_row_is_hard_and_flag_gated():
    bible = _bible_mini()
    beats = [_beat_mini("B01", action_summary=TWO)]
    assert _rows(bible, beats) == []
    bible["world_rules"] = {"gap_g1_v1": True}
    found = _rows(bible, beats)
    assert [(f["severity"], f["beat_id"]) for f in found] == [("HARD", "B01")]


def test_splitting_the_beat_with_set_and_insert_bridge_clears_it(tmp_path):
    P, _, _ = _finished(tmp_path, flag=False)
    beats, bible, segs = _state(P)
    bible["world_rules"]["gap_g1_v1"] = True
    bid = beats[3]["beat_id"]
    beats[3]["action_summary"] = TWO
    assert [f["beat_id"] for f in _rows(bible, beats)] == [bid]
    nb, nbeats, _, errs = pd.apply_ops(bible, beats, [
        {"op": "set", "beat_id": bid, "fields": {"action_summary": "Bryce punches Andre in the jaw; Andre staggers."}},
        {"op": "insert_bridge", "after": bid, "why": "the second blow",
         "fields": {"action_summary": "Andre kicks Bryce in the ribs; Bryce doubles over.",
                    "opening_state": "Andre steadies himself.",
                    "characters_present": ["CHAR_ANDRE", "CHAR_BRYCE"]}}], segs, open_keys={})
    assert errs == []
    assert _rows(nb, nbeats) == []
