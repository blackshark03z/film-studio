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
