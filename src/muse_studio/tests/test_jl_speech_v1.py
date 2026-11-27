"""jl_speech_v1: J/L-cut lap lengths from real (Faster-Whisper) word times; flag off = the fixed 0.26 s, byte for byte."""
import hashlib
import shutil
import subprocess
import wave
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

from muse_studio.core import jl_speech as jl
from muse_studio.core.cinema_audio_engine import CinemaAudioEngine
from muse_studio.core.master_assembler import MasterAssembler

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")


def W(*spans):
    return [{"word": "w", "start": a, "end": b, "probability": 0.9} for a, b in spans]


# ---------- pure lap maths on synthetic word timings ----------

def test_flag_is_only_json_true():
    assert jl.enabled({"world_rules": {"jl_speech_v1": True}})
    for bad in (None, {}, {"world_rules": {}}, {"world_rules": {"jl_speech_v1": "true"}},
                {"world_rules": {"jl_speech_v1": 1}}, {"world_rules": {"jl_speech_v1": False}}):
        assert not jl.enabled(bad)


def test_window_speech_edges_clip_to_the_kept_window():
    words = W((0.7, 1.4), (1.6, 2.5))
    assert jl.window_speech_edges(words, 1.0, 1.2) == (0.0, 1.2)       # first word starts before the cut, last runs past
    assert jl.window_speech_edges(words, 1.45, 0.1) is None             # a gap between words
    assert jl.window_speech_edges([], 0.0, 3.0) is None
    assert jl.window_speech_edges([{"word": "x"}, {"start": "a", "end": 1}], 0.0, 3.0) is None   # malformed rows ignored


def test_lead_covers_a_speech_onset_that_starts_before_the_cut():
    # first word at 0.80 s, kept window opens at 1.00 s -> 0.20 s of onset + 0.06 pad, longer than nothing, shorter than the cap
    assert jl.lead_s(W((0.80, 1.5)), 1.0) == pytest.approx(0.26)
    assert jl.lead_s(W((0.55, 1.5)), 1.0) == pytest.approx(0.51)        # beyond the old 0.26 cap
    assert jl.lead_s(W((0.0, 1.5)), 1.0) == pytest.approx(0.60)         # max lead
    assert jl.lead_s(W((0.0, 1.5)), 0.3) == pytest.approx(0.3)         # never more audio than the clip has before the cut


def test_lead_is_bounded_by_the_previous_shots_own_speech():
    onset = W((0.55, 1.5))
    assert jl.lead_s(onset, 1.0, prev_tail_free_s=0.30) == pytest.approx(0.25)    # 0.30 s of clear air - 0.05 guard
    assert jl.lead_s(onset, 1.0, prev_tail_free_s=0.04) == 0.0                    # previous speaker still talking: no lap
    assert jl.lead_s(onset, 1.0, prev_tail_free_s=5.0) == pytest.approx(0.51)     # plenty of air: unbounded by it


def test_lead_with_no_speech_before_the_cut_keeps_the_legacy_room_lap():
    assert jl.lead_s(W((1.4, 2.0)), 1.0) == pytest.approx(0.26)
    assert jl.lead_s([], 1.0) == pytest.approx(0.26)
    assert jl.lead_s(W((1.4, 2.0)), 0.5) == pytest.approx(0.26)


def test_lag_covers_a_speech_tail_that_runs_past_the_cut():
    assert jl.lag_s(W((1.0, 2.5)), 2.2, 3.0) == pytest.approx(0.36)               # 0.30 s tail + 0.06 pad
    assert jl.lag_s(W((1.0, 2.9)), 2.2, 3.0) == pytest.approx(0.60)               # max lag
    assert jl.lag_s(W((1.0, 2.9)), 2.2, 2.5) == pytest.approx(0.30)               # only 0.3 s of clip left after the cut
    assert jl.lag_s(W((1.0, 1.9)), 2.2, 3.0) == pytest.approx(0.26)               # speech ended before the cut: room lap


def test_lag_is_bounded_by_the_next_shots_own_speech():
    tail = W((1.0, 2.9))
    assert jl.lag_s(tail, 2.2, 3.0, next_head_free_s=0.25) == pytest.approx(0.20)
    assert jl.lag_s(tail, 2.2, 3.0, next_head_free_s=0.0) == 0.0                  # next shot opens on a word
    assert jl.lag_s(tail, 2.2, 3.0, next_head_free_s=2.0) == pytest.approx(0.60)


def test_laps_ignore_unrelated_words_outside_the_cut():
    assert jl.lead_s(W((0.0, 0.1)), 1.0) == pytest.approx(0.26)
    assert jl.lag_s(W((2.8, 2.9)), 2.2, 3.0) == pytest.approx(0.26)
    assert jl.lead_s(W((0.0, 0.1), (0.8, 1.2)), 1.0) == pytest.approx(0.26)
    assert jl.lag_s(W((2.0, 2.3), (2.8, 2.9)), 2.2, 3.0) == pytest.approx(0.16)


def test_nested_word_intervals_do_not_hide_the_last_speech_edge():
    words = W((0.1, 2.0), (0.5, 0.6))
    assert jl.window_speech_edges(words, 0.0, 1.0) == (0.1, 1.0)
    assert jl.prev_tail_free_s(words, 0.0, 1.0) == 0.0
    assert jl.lag_s(W((2.0, 3.5), (2.9, 3.1)), 3.0, 4.0) == pytest.approx(0.56)


def test_laps_cannot_reach_beyond_a_silent_neighbour():
    silent = {"trim_in": 0.0, "clip_dur": 0.1, "raw_dur": 0.1, "words": []}
    spoken = {"trim_in": 1.0, "clip_dur": 1.0, "raw_dur": 3.0, "words": W((0.5, 2.5))}
    lead = jl.laps_for_boundaries([silent, spoken])[1]["pre_lap_max_s"]
    lag = jl.laps_for_boundaries([spoken, silent])[0]["post_lap_max_s"]
    assert lead == lag == pytest.approx(0.05)


def test_two_neighbours_do_not_overlap_inside_a_short_silent_shot():
    jobs = [
        {"trim_in": 0.0, "clip_dur": 1.0, "raw_dur": 2.0, "words": W((0.5, 1.6))},
        {"trim_in": 0.0, "clip_dur": 0.5, "raw_dur": 0.5, "words": []},
        {"trim_in": 1.0, "clip_dur": 1.0, "raw_dur": 2.0, "words": W((0.4, 1.5))},
    ]
    laps = jl.laps_for_boundaries(jobs)
    incoming = laps[0]["post_lap_max_s"]
    outgoing = laps[2]["pre_lap_max_s"]
    assert incoming > 0 and outgoing > 0
    assert incoming + outgoing <= 0.5 - jl.NEIGHBOUR_GUARD_S


def test_laps_for_boundaries_chain_neighbour_speech_into_both_sides():
    jobs = [
        # A: speech runs 0.3 s past its cut (window 1.0..2.2 of a 3.0 s raw clip) and ends 0.3 s after it
        {"trim_in": 1.0, "clip_dur": 1.2, "raw_dur": 3.0, "words": W((1.2, 2.5))},
        # B: first word 0.30 s after its window opens; no speech before the cut
        {"trim_in": 1.0, "clip_dur": 1.2, "raw_dur": 3.0, "words": W((1.3, 2.0))},
        # C: a shot with no speech at all
        {"trim_in": 0.5, "clip_dur": 1.2, "raw_dur": 3.0, "words": []},
    ]
    laps = jl.laps_for_boundaries(jobs)
    # A->B boundary: A's tail would run 0.36 s, B opens its speech 0.30 s in -> 0.25 s (guard 0.05)
    assert laps[0]["post_lap_max_s"] == pytest.approx(0.25)
    # B's lead: A has speech through its cut (zero clear air) -> no lap, so A's tail is never doubled
    assert laps[1]["pre_lap_max_s"] == 0.0
    # B->C: C has no speech -> B's tail (speech ended 0.8 s before its cut... window end 2.2, word ends 2.0) gets the room lap
    assert laps[1]["post_lap_max_s"] == pytest.approx(0.26)
    # C's lead: B's last word ends 0.2 s before B's window end -> 0.15 s of air
    assert laps[2]["pre_lap_max_s"] == pytest.approx(0.15)
    # the first shot has no previous neighbour: its lead is the legacy room lap clipped to the audio before the cut
    assert laps[0]["pre_lap_max_s"] == pytest.approx(0.26)


# ---------- the stem builder ----------

def _wav(path: Path, sr=48000, n=48000, value=10000):
    with wave.open(str(path), "wb") as f:
        f.setparams((2, 2, sr, 0, "NONE", "not compressed"))
        f.writeframes(np.full((n, 2), value, dtype="<i2").tobytes())
    return path


def _stem_samples(path: Path):
    with wave.open(str(path), "rb") as f:
        return np.frombuffer(f.readframes(f.getnframes()), dtype="<i2").reshape(-1, 2)[:, 0]


def test_stem_builder_default_lap_is_exactly_the_old_fixed_cap(tmp_path):
    src = _wav(tmp_path / "s.wav")
    base = {"wav_path": src, "pre_lap_wav": src, "post_lap_wav": src, "start_s": 1, "duration_s": 1}
    a = CinemaAudioEngine.build_dialogue_stem_with_jl_cuts([dict(base)], 3, tmp_path / "a.wav")
    b = CinemaAudioEngine.build_dialogue_stem_with_jl_cuts(
        [dict(base, pre_lap_max_s=0.26, post_lap_max_s=0.26)], 3, tmp_path / "b.wav")
    assert a.read_bytes() == b.read_bytes()


def test_stem_builder_honours_lap_caps_and_zero_means_no_lap(tmp_path):
    sr = 48000
    src = _wav(tmp_path / "s.wav")
    base = {"wav_path": src, "pre_lap_wav": src, "post_lap_wav": src, "start_s": 1, "duration_s": 1}
    wide = _stem_samples(CinemaAudioEngine.build_dialogue_stem_with_jl_cuts(
        [dict(base, pre_lap_max_s=0.5, post_lap_max_s=0.5)], 3, tmp_path / "w.wav"))
    assert not np.any(wide[:round(0.49 * sr)]) and wide[round(0.52 * sr)] > 0      # lead starts 0.5 s before the cut
    assert wide[round(2.48 * sr)] > 0 and not np.any(wide[round(2.51 * sr):])      # lag ends 0.5 s after it
    none = _stem_samples(CinemaAudioEngine.build_dialogue_stem_with_jl_cuts(
        [dict(base, pre_lap_max_s=0.0, post_lap_max_s=0.0)], 3, tmp_path / "n.wav"))
    assert not np.any(none[:sr - 1]) and not np.any(none[2 * sr + 1:])


# ---------- assemble_project: flag off byte-identical, flag on carries the caps ----------

def _clip(path: Path, dur=3.0, freq=440):
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"color=c=0x303030:s=320x180:r=24:d={dur}",
         "-f", "lavfi", "-i", f"sine=f={freq}:d={dur}", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-shortest", str(path)], check=True)
    return path


def _assemble(tmp_path: Path, tag: str, rules):
    a, b = _clip(tmp_path / f"a_{tag}.mp4"), _clip(tmp_path / f"b_{tag}.mp4", freq=660)
    manifest = {"shots": [
        {"shot_id": "A", "chapter_id": "CH01", "location": "LOC_X", "audio_mode": "NATIVE_DIALOGUE", "dialogue": "Hello there."},
        {"shot_id": "B", "chapter_id": "CH01", "location": "LOC_X", "audio_mode": "NATIVE_DIALOGUE", "dialogue": "Hi."},
    ]}
    qc = {
        "A": {"metrics": {"trim_window": {"trim_in_s": 1.0, "trim_out_s": 2.2},
                          "dialogue_qc": {"words": W((1.2, 2.5))}}},
        "B": {"metrics": {"trim_window": {"trim_in_s": 1.0, "trim_out_s": 2.2},
                          "dialogue_qc": {"words": W((0.55, 1.3))}}},
    }
    bible = {"film_title": "Lap Test"}
    if rules is not None:
        bible["world_rules"] = rules
    specs = []
    real = CinemaAudioEngine.build_dialogue_stem_with_jl_cuts

    def spy(segments, *a_, **k_):
        specs.extend(dict(s) for s in segments)
        return real(segments, *a_, **k_)

    out = tmp_path / f"out_{tag}" / "m.mp4"
    with patch.object(CinemaAudioEngine, "build_dialogue_stem_with_jl_cuts", side_effect=spy):
        MasterAssembler.assemble_project(
            manifest, {"A": a, "B": b}, out, story_bible=bible, qc_reports=qc,
            enable_film_grain=False, export_stems=False)
    stem = out.parent / f"_build_{out.stem}" / "audio" / "dialogue_stem.wav"
    return specs, hashlib.sha256(stem.read_bytes()).hexdigest()


@needs_ffmpeg
def test_flag_off_assemble_is_byte_identical_and_carries_no_caps(tmp_path):
    specs_absent, h_absent = _assemble(tmp_path, "absent", None)
    specs_false, h_false = _assemble(tmp_path, "false", {"jl_speech_v1": False})
    assert h_absent == h_false
    for s in specs_absent + specs_false:
        assert "pre_lap_max_s" not in s and "post_lap_max_s" not in s


@needs_ffmpeg
def test_flag_on_assemble_carries_speech_bounded_caps(tmp_path):
    specs, _h = _assemble(tmp_path, "on", {"jl_speech_v1": True})
    a, b = specs
    # A speaks to 2.5 s on a 2.2 s cut; B opens speech before its cut: no clear air either way, so no laps at the boundary
    assert a["post_lap_max_s"] == 0.0
    assert b["pre_lap_max_s"] == 0.0
    # the first shot keeps its room lap, the last shot's tail is its own speech-free room lap
    assert a["pre_lap_max_s"] == pytest.approx(0.26)
    assert b["post_lap_max_s"] == pytest.approx(0.26)
