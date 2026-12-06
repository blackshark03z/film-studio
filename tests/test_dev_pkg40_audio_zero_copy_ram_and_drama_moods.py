"""Dev Package #40: In-place float32 audio stem blending, location acoustic archetypes, and human-drama score moods."""
from __future__ import annotations

from pathlib import Path
import wave

import numpy as np

from muse_studio.core.cinema_audio_engine import CinemaAudioEngine


def test_location_archetypes_cover_milepost_loading_bay_and_auditorium() -> None:
    assert CinemaAudioEngine._classify_location_archetype("LOC_MILEPOST_114") == "weather_storm"
    assert CinemaAudioEngine._classify_location_archetype("LOC_LOADING_BAY") == "industrial_shop"
    assert CinemaAudioEngine._classify_location_archetype("LOC_INSPECT_BAY") == "industrial_shop"
    assert CinemaAudioEngine._classify_location_archetype("LOC_AUDITORIUM") == "courtroom"
    # Unknown location still defaults cleanly to neutral room_tone
    assert CinemaAudioEngine._classify_location_archetype("LOC_MYSTERY_PLACE") == "room_tone"


def test_infer_segment_mood_recognizes_working_class_craft_rescue_and_resolution_arcs() -> None:
    assert CinemaAudioEngine.infer_segment_mood(
        {"action_summary": "Micah wipes acid etch solution across the beveled weld coupon."}
    ) == "investigation"
    assert CinemaAudioEngine.infer_segment_mood(
        {"action_summary": "Craig fights through whiteout blizzard drifts toward the buried truck."}
    ) == "escalation"
    assert CinemaAudioEngine.infer_segment_mood(
        {"action_summary": "Esther takes her bow on the recital stage to a quiet standing ovation."}
    ) == "emotional_resolution"


def test_in_place_float32_ambience_and_score_synthesis_produce_clean_48k_stereo(tmp_path: Path) -> None:
    amb_wav = tmp_path / "ambience.wav"
    score_wav = tmp_path / "score.wav"

    CinemaAudioEngine.build_scene_ambience_track(
        [(0.0, 1.5, "LOC_MILEPOST_114"), (1.5, 1.5, "LOC_DINER_FLOOR")],
        output_path=amb_wav,
        total_duration_s=3.0,
        pre_lap_s=0.35,
    )
    CinemaAudioEngine.build_dynamic_score_track(
        [(0.0, 1.5, "investigation"), (1.5, 1.5, "emotional_resolution")],
        output_path=score_wav,
        total_duration_s=3.0,
    )

    for p in (amb_wav, score_wav):
        assert p.is_file()
        with wave.open(str(p), "rb") as wf:
            assert wf.getnchannels() == 2
            assert wf.getframerate() == 48000
            frames = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16)
            assert len(frames) >= 48000 * 2 * 2
            assert int(np.max(np.abs(frames))) > 200
