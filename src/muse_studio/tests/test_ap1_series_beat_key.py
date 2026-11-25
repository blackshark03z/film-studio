"""AP1: an inserted-beat series key ("BA05") in a props ledger names one beat, never chapter 05."""
from muse_studio.core.screenplay_compiler import ScreenplayCompiler as SC

LEDGER = [{"id": "PROP_COFFEE_MUG", "name": "coffee mug", "description": "A chipped white enamel coffee mug",
           "keywords": ["coffee", "mug"],
           "state_tracking": {"B505": "in Andre's hands", "BA05": "held at the kitchen window, steaming"}}]


def test_a_series_key_matches_only_its_own_beat():
    assert SC._match_window_key("BA05", chapter_id="CH05", beat_id="B522") == (False, False)
    assert SC._match_window_key("BA05", chapter_id="CH05", beat_id=None) == (False, False)
    assert SC._match_window_key("BA05", chapter_id="CH05", beat_id="BA05") == (True, False)
    assert SC._match_window_key("ba-05", chapter_id="CH05", beat_id="BA05") == (False, False)


def test_plain_beat_and_chapter_keys_are_unchanged():
    assert SC._match_window_key("B505", chapter_id="CH05", beat_id="B505") == (True, False)
    assert SC._match_window_key("B505-B510", chapter_id="CH05", beat_id="B507") == (True, False)
    assert SC._match_window_key("CH05", chapter_id="CH05", beat_id="B522") == (False, True)
    assert SC._match_window_key("CH04-CH06", chapter_id="CH05", beat_id="B522") == (False, True)


def test_the_kitchen_mug_state_stays_out_of_an_academy_shot_in_the_same_chapter():
    notes = SC._extract_relevant_props("CH05", "Bryce drawls it with a smirk.", LEDGER, beat_id="B522")
    assert "mug" not in notes.lower()
    notes = SC._extract_relevant_props("CH05", "Andre stands at the window.", LEDGER, beat_id="BA05")
    assert "kitchen window, steaming" in notes
