"""Short spoken lines (<=3 words): pre-production window warning and character-level take check (P1 S07 defect)."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from muse_studio.core.film_qc_engine import FilmQCEngine
from muse_studio.core.screenplay_compiler import ScreenplayCompiler


# ---------- pre-production warning ----------

def _bible():
    return {
        "characters": [{"id": "T", "name": "Todd", "look_verbatim": "Todd wears a blue shirt.", "anchor_image": "t.png"}],
        "locations": [{"id": "GATE", "look_verbatim": "An airport gate lounge."}],
    }


def _beat(line):
    return [{"beat_id": "B1", "shot_id": "S07", "chapter_id": "CH01", "location": "GATE", "dialogue": line,
             "speaker": "Todd", "characters_present": ["T"]}]


def _short_warnings(line):
    compiled = ScreenplayCompiler.compile_shots(_bible(), _beat(line))
    return [w for w in compiled["coverage_warnings"] if w.startswith("SHORT_LINE_LONG_WINDOW")]


def test_two_word_line_in_long_window_warns_with_advice():
    warns = _short_warnings("The bet?")
    assert len(warns) == 1
    assert "(S07)" in warns[0] and "2-word" in warns[0]
    assert "[1-2 s]" in warns[0] and "shorter shot" in warns[0]


def test_four_word_line_does_not_warn():
    assert _short_warnings("We wait here, then go.") == []


def test_short_line_in_short_window_does_not_warn():
    shot = {"shot_id": "S1", "duration_s": 5.0,
            "dialogue_timing": {"spoken_words": 2, "speech_window_s": [0.5, 1.4]}}
    assert ScreenplayCompiler.short_line_window_warning(shot) is None


def test_short_line_with_long_speech_window_warns_even_in_short_shot():
    shot = {"shot_id": "S1", "duration_s": 5.0,
            "dialogue_timing": {"spoken_words": 3, "speech_window_s": [0.5, 8.9]}}
    assert ScreenplayCompiler.short_line_window_warning(shot).startswith("SHORT_LINE_LONG_WINDOW (S1)")


def test_warning_is_not_a_blocker():
    compiled = ScreenplayCompiler.compile_shots(_bible(), _beat("The bet?"))
    assert compiled["total_shots"] == 1 and compiled["shots"][0]["compiled_prompt"]


# ---------- take dialogue check ----------

def test_one_letter_off_passes():
    res = FilmQCEngine.short_line_compare("The bet?", "The bed.")
    assert res["passed"] and res["similarity"] >= 0.75 and not res["repeated_line"]


def test_different_word_fails():
    res = FilmQCEngine.short_line_compare("The bet?", "The cat.")
    assert not res["passed"]
    assert not FilmQCEngine.short_line_compare("Yes", "No")["passed"]


def test_punctuation_and_case_are_ignored():
    assert FilmQCEngine.short_line_compare("Don't go!", "dont GO")["similarity"] == 1.0


def test_four_word_line_is_left_to_wer():
    assert FilmQCEngine.short_line_compare("We wait here tonight", "we wait here tonight") is None
    assert FilmQCEngine.short_line_compare("", "anything") is None


def test_repeated_line_is_flagged_and_still_passes():
    res = FilmQCEngine.short_line_compare("The bet?", "The bet. The bet.")
    assert res["repeated_line"] and res["repeat_count"] == 2
    assert res["warnings"][0].startswith("REPEATED_LINE")
    assert res["passed"]


def test_repeat_with_misheard_copies_is_flagged():
    res = FilmQCEngine.short_line_compare("The bet?", "The bed. The bed.")
    assert res["repeat_count"] == 2 and res["passed"]


def test_single_utterance_is_not_repeated():
    res = FilmQCEngine.short_line_compare("The bet?", "The bet.")
    assert res["repeat_count"] == 1 and res["warnings"] == []


def _fake_model(text):
    words = [SimpleNamespace(word=w, start=0.5 + i * 0.4, end=0.8 + i * 0.4, probability=0.9)
             for i, w in enumerate(text.split())]
    seg = SimpleNamespace(text=text, words=words)
    return SimpleNamespace(transcribe=lambda *a, **k: (iter([seg]), None))


def _verify(expected, heard):
    pytest.importorskip("jiwer")
    with patch.object(FilmQCEngine, "get_whisper_model", return_value=_fake_model(heard)):
        return FilmQCEngine.verify_native_dialogue("clip.mp4", expected)


def test_verify_short_line_misheard_passes():
    res = _verify("The bet?", "The bed.")
    assert res["passed"] and res["mode"] == "short_line"
    assert res["word_wer"] == 0.5  # the old WER would have failed this take


def test_verify_short_line_wrong_word_fails():
    assert not _verify("The bet?", "The cat.")["passed"]


def test_verify_repeated_short_line_carries_warning():
    res = _verify("The bet?", "The bet. The bet.")
    assert res["passed"] and res["warnings"][0].startswith("REPEATED_LINE")


def test_verify_long_line_keeps_wer_threshold():
    res = _verify("We wait here until the plane lands", "We wait here until the plane land")
    assert "mode" not in res
    assert res["wer"] == pytest.approx(1 / 7, abs=0.001) and res["passed"]
    bad = _verify("We wait here until the plane lands", "We wait there until the plain land")
    assert "mode" not in bad and not bad["passed"]
