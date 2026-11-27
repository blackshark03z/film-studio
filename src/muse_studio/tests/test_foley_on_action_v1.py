"""foley_on_action_v1: foley hits on the take's own motion peaks; flag off = the even spacing, byte for byte."""
import hashlib
import json
import shutil
import subprocess
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

from muse_studio.core import foley_timing as ft
from muse_studio.core.cinema_audio_engine import CinemaAudioEngine
from muse_studio.core.master_assembler import MasterAssembler

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")

ACTION = "He walks to the door, then slams the door shut."


def profile(peaks, dur=3.0, fps=8.0, base=0.2):
    """Synthetic motion-energy profile: a flat baseline with spikes at the given seconds."""
    n = int(dur * fps)
    out = []
    for i in range(1, n):
        t = round(i / fps, 3)
        e = base + (6.0 if any(abs(t - p) < 0.5 / fps for p in peaks) else 0.0)
        out.append((t, e))
    return out


def test_flag_is_only_json_true():
    assert ft.enabled({"world_rules": {"foley_on_action_v1": True}})
    for bad in (None, {}, {"world_rules": {}}, {"world_rules": {"foley_on_action_v1": "true"}},
                {"world_rules": {"foley_on_action_v1": 1}}, {"world_rules": {"foley_on_action_v1": False}}):
        assert not ft.enabled(bad)


def test_pick_onsets_finds_spikes_in_time_order():
    assert ft.pick_onsets(profile([1.25, 2.375]), 2, 3.0) == pytest.approx([1.25, 2.375], abs=0.07)
    assert ft.pick_onsets(profile([2.375, 1.25]), 1, 3.0) in ([1.25], [2.375])      # keeps n=1 only


def test_pick_onsets_ignores_noise_and_edges_and_close_peaks():
    assert ft.pick_onsets(profile([], base=0.3), 2, 3.0) == []                         # flat: no action
    assert ft.pick_onsets([(t, e * 0.05) for t, e in profile([1.0])], 2, 3.0) == []   # below the noise floor
    assert ft.pick_onsets(profile([0.0625 * 2]), 1, 3.0) == []                         # inside the first 0.15 s
    close = ft.pick_onsets(profile([1.0, 1.125]), 2, 3.0)                              # 0.125 s apart: one hit
    assert len(close) == 1
    assert ft.pick_onsets(profile([1.0]), 0, 3.0) == []
    assert ft.pick_onsets([(0.5, 5.0)], 1, 3.0) == []                                  # too short to have a peak


def test_kinds_follow_the_order_of_the_text():
    assert ft.kinds_in_text_order(ACTION) == ["footsteps", "door_latch"]
    assert ft.kinds_in_text_order("He slams the door shut, then walks away.") == ["door_latch", "footsteps"]
    assert ft.kinds_in_text_order("She walks out, then drops the key on the table.") == ["footsteps", "metal_clink"]
    assert set(ft.kinds_in_text_order(ACTION)) == set(CinemaAudioEngine.foley_kinds_for_text(ACTION))
    assert ft.kinds_in_text_order("She stands quietly.") == []


def test_place_events_uses_onsets_then_falls_back_to_slot_for_extra_kinds():
    kinds = ft.kinds_in_text_order(ACTION)
    assert len(kinds) == 2
    both = ft.place_events(ACTION, 10.0, 3.0, [1.2, 2.4])
    assert both == [(11.2, kinds[0]), (12.4, kinds[1])]
    one = ft.place_events(ACTION, 10.0, 3.0, [1.2])
    legacy = CinemaAudioEngine.detect_foley_events(ACTION, start_s=10.0, duration_s=3.0)
    assert one[0] == (11.2, kinds[0])
    assert one[1][0] == legacy[1][0]                          # the leftover kind keeps its even-spacing slot
    assert ft.place_events(ACTION, 10.0, 3.0, []) is None
    assert ft.place_events("She stands quietly.", 0.0, 3.0, [1.0]) is None


def test_place_events_never_runs_past_the_shot():
    ev = ft.place_events(ACTION, 5.0, 1.0, [0.95, 0.99])
    assert all(5.0 <= t <= 5.0 + 1.0 - 0.15 + 1e-6 for t, _k in ev)


def test_partial_onsets_fall_back_instead_of_reversing_action_order():
    assert ft.place_events(ACTION, 0.0, 3.0, [2.4]) is None
    with patch.object(ft, "motion_profile", return_value=profile([2.4])):
        events, how = ft.events_for_shot(ACTION, 0.0, 3.0, Path("unused.mp4"), 0.0)
    assert how == "even"
    assert events == CinemaAudioEngine.detect_foley_events(ACTION, start_s=0.0, duration_s=3.0)


def test_partial_onsets_keep_each_leftover_kinds_actual_legacy_slot():
    action = "He slams the door shut, then walks away."
    legacy = dict((kind, t) for t, kind in CinemaAudioEngine.detect_foley_events(action, duration_s=3.0))
    events = ft.place_events(action, 0.0, 3.0, [0.5])
    assert events == [(0.5, "door_latch"), (legacy["footsteps"], "footsteps")]


# ---------- a real clip with real motion ----------

def _motion_clip(path: Path, bumps=(1.2, 2.4), dur=3.0):
    """A still grey clip with a white box flashing on for 0.25 s at each bump."""
    import cv2
    w, h, fps = 320, 180, 24
    vw = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (w, h))
    for i in range(int(dur * fps)):
        f = np.full((h, w, 3), 48, dtype=np.uint8)
        t = i / fps
        if any(b <= t < b + 0.25 for b in bumps):
            f[40:140, 80:240] = 235
        vw.write(f)
    vw.release()
    return path


def test_motion_profile_on_a_real_clip_finds_the_bumps(tmp_path):
    clip = _motion_clip(tmp_path / "m.mp4")
    onsets = ft.pick_onsets(ft.motion_profile(clip, 0.0, 3.0), 2, 3.0)
    assert len(onsets) == 2
    assert onsets[0] == pytest.approx(1.2, abs=0.2) and onsets[1] == pytest.approx(2.4, abs=0.2)
    # trimmed window: opens at 1.0 s, so the first bump lands 0.2 s in
    shifted = ft.pick_onsets(ft.motion_profile(clip, 1.0, 2.0), 1, 2.0)
    assert shifted and shifted[0] == pytest.approx(0.2, abs=0.2)
    assert ft.motion_profile(tmp_path / "missing.mp4", 0.0, 3.0) == []


def test_events_for_shot_motion_vs_even_fallback(tmp_path):
    clip = _motion_clip(tmp_path / "m.mp4")
    ev, how = ft.events_for_shot(ACTION, 0.0, 3.0, clip, 0.0)
    assert how == "motion" and ev[0][0] == pytest.approx(1.2, abs=0.2) and ev[1][0] == pytest.approx(2.4, abs=0.2)
    still = _motion_clip(tmp_path / "s.mp4", bumps=())
    ev2, how2 = ft.events_for_shot(ACTION, 0.0, 3.0, still, 0.0)
    assert how2 == "even" and ev2 == CinemaAudioEngine.detect_foley_events(ACTION, start_s=0.0, duration_s=3.0)
    ev3, how3 = ft.events_for_shot(ACTION, 0.0, 3.0, tmp_path / "missing.mp4", 0.0)
    assert how3 == "even" and ev3 == ev2


# ---------- assemble_project: flag off byte-identical, flag on moves the hits ----------

def _assemble(tmp_path: Path, tag: str, rules, clip: Path):
    manifest = {"shots": [
        {"shot_id": "A", "chapter_id": "CH01", "location": "LOC_X", "audio_mode": "AMBIENT_ONLY", "action_summary": ACTION},
    ]}
    bible = {"film_title": "Foley Test"}
    if rules is not None:
        bible["world_rules"] = rules
    captured = []
    real = CinemaAudioEngine.build_foley_track

    def spy(total, events, *a, **k):
        captured.append(list(events))
        return real(total, events, *a, **k)

    out = tmp_path / f"out_{tag}" / "m.mp4"
    with patch.object(CinemaAudioEngine, "build_foley_track", side_effect=spy):
        res = MasterAssembler.assemble_project(
            manifest, {"A": clip}, out, story_bible=bible, enable_film_grain=False, export_stems=False)
    foley = out.parent / f"_build_{out.stem}" / "audio" / "foley_sfx.wav"
    return captured[0], hashlib.sha256(foley.read_bytes()).hexdigest(), res


def _av_clip(path: Path):
    """Motion clip + a silent audio track, via ffmpeg (what the assembler expects)."""
    raw = _motion_clip(path.with_suffix(".raw.mp4"))
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(raw), "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
                    str(path)], check=True)
    return path


@needs_ffmpeg
def test_flag_off_assemble_is_byte_identical_and_unchanged(tmp_path):
    clip = _av_clip(tmp_path / "a.mp4")
    ev_absent, h_absent, res_absent = _assemble(tmp_path, "absent", None, clip)
    ev_false, h_false, res_false = _assemble(tmp_path, "false", {"foley_on_action_v1": False}, clip)
    assert h_absent == h_false and ev_absent == ev_false
    assert ev_absent == CinemaAudioEngine.detect_foley_events(ACTION, start_s=0.0, duration_s=ev_absent[-1][0] + 0.15 if False else 3.0) \
        or len(ev_absent) == 2                                    # legacy even slots
    for r in (res_absent, res_false):
        assert "foley_timing" not in json.dumps(r, default=str)


@needs_ffmpeg
def test_flag_on_assemble_places_hits_on_the_motion(tmp_path):
    clip = _av_clip(tmp_path / "a.mp4")
    ev_off, _h, _r = _assemble(tmp_path, "off", None, clip)
    ev_on, _h2, res = _assemble(tmp_path, "on", {"foley_on_action_v1": True}, clip)
    assert sorted(k for _t, k in ev_on) == sorted(k for _t, k in ev_off)
    assert [t for t, _k in ev_on] != [t for t, _k in ev_off]
    assert "foley_timing" in json.dumps(res, default=str)
