"""Phase 3A quick logic fixes (docs/production/THROUGHPUT_PLAN.md): short spoken lines, one word budget, dropped
characters in the keyframe/video refs."""

import pytest

from muse_studio.core.film_qc_engine import FilmQCEngine


# ------------------------------------------------------------------------------------------------ 3A item 2: short lines
@pytest.mark.parametrize("text, spoken", [
    ("No.", True), ("Go!", True), ("Hi", True), ("7", True), ("  Go!  ", True), ("Không.", True),
    ("", False), ("   ", False), (None, False), ("...", False), ("—", False), ("?!", False), ("....", False),
])
def test_is_spoken_line_strips_punctuation_and_whitespace(text, spoken):
    assert FilmQCEngine.is_spoken_line(text) is spoken


@pytest.mark.parametrize("line, asr_runs", [("No.", True), ("Go!", True), ("", False), ("...", False)])
def test_short_lines_take_the_asr_dialogue_path(tmp_path, monkeypatch, line, asr_runs):
    from muse_studio.core.video_processor import VideoProcessor

    clip = tmp_path / "c.mp4"
    VideoProcessor.create_synthetic_test_clip(clip, duration_s=3.0, text="QC")
    calls = []

    def fake_asr(cls, clip_path, expected):
        calls.append(expected)
        return {"passed": True, "wer": 0.0, "words": [], "pauses": [], "speech_start_s": 0.5, "speech_end_s": 1.0}

    monkeypatch.setattr(FilmQCEngine, "verify_native_dialogue", classmethod(fake_asr))
    res = FilmQCEngine.evaluate_generated_clip(clip, {"id": "S1", "dialogue": line}, min_duration_s=2.0)
    assert bool(calls) is asr_runs
    assert ("dialogue_qc" in res["metrics"]) is asr_runs


def test_qc_engine_version_was_bumped_for_short_lines():
    from muse_studio.core.film_qc_engine import QC_ENGINE_VERSION
    assert QC_ENGINE_VERSION >= "2026-11-25.6"


# ------------------------------------------------------------------------------------------------ 3A item 3: one word budget
def _line(n_words, sentences=1):
    """n_words one-word-each tokens (digit-free) split over `sentences` sentences."""
    per, extra = divmod(n_words, sentences)
    out = []
    for i in range(sentences):
        k = per + (1 if i < extra else 0)
        out.append(" ".join(["word"] * k) + ".")
    return " ".join(out)


def test_budget_is_derived_from_the_compiler_capacity_of_a_10s_clip():
    from muse_studio.core import dialogue_budget as db
    from muse_studio.core.screenplay_compiler import ScreenplayCompiler as sc

    assert db.DIALOGUE_MAX_WORDS == 20 and db.max_words(sentences=2) == 19
    assert (sc.SPEECH_WORDS_PER_S, sc.SENTENCE_PAUSE_S, sc.SPEECH_START_S, sc.SPEECH_TAIL_S) == (
        db.SPEECH_WORDS_PER_S, db.SENTENCE_PAUSE_S, db.SPEECH_START_S, db.SPEECH_TAIL_S)
    est = sc.estimate_dialogue_timing
    for sentences in (1, 2, 3):
        n = db.max_words(sentences=sentences)
        assert est(_line(n, sentences))["status"] == "FITS", (sentences, n)
        assert est(_line(n + 1, sentences))["status"] == "OVER_CAPACITY", (sentences, n)
    assert est(_line(26))["status"] == "OVER_CAPACITY"          # the old ingestor limit overran the clip


def test_all_three_users_share_the_budget():
    from muse_studio.core import preprod as pp
    from muse_studio.core.script_ingestor import ScriptIngestor

    assert pp.SYNTH_WORDS_PER_S == 2.4
    assert "at most 20 words" in pp._CHUNK_RULES.format(
        framings="x", chunk="c1", dlg_words=20, dlg_words_2=19) and "about 20 words" not in pp._CHUNK_RULES
    import inspect
    assert inspect.signature(ScriptIngestor._split_long_dialogue).parameters["max_words"].default == 20


@pytest.mark.parametrize("text", [_line(26), _line(26, 2), _line(40, 3), _line(25, 1), _line(38, 2)])
def test_ingestor_splits_lines_that_overrun_the_clip(text):
    from muse_studio.core.screenplay_compiler import ScreenplayCompiler as sc
    from muse_studio.core.script_ingestor import ScriptIngestor

    parts = ScriptIngestor._split_long_dialogue(text)
    assert len(parts) >= 2
    assert all(sc.estimate_dialogue_timing(p)["status"] == "FITS" for p in parts), parts
    assert " ".join(parts).split() == text.split()              # verbatim, nothing lost


@pytest.mark.parametrize("text", [_line(20), _line(19, 2), "Go now.", "No.", _line(1)])
def test_ingestor_keeps_lines_that_fit_whole(text):
    from muse_studio.core.script_ingestor import ScriptIngestor

    assert ScriptIngestor._split_long_dialogue(text) == [text]
