"""L68 (film too dark): day/night colour-match key, exposure floor lift, EXPOSURE_LOW warning.

Synthetic frames/clips only: no project state, no provider, no browser.
"""
import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from muse_studio.core import exposure as ex
from muse_studio.core.master_assembler import MasterAssembler

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")


def _stats(y_lim: float):
    y = ex.limited_to_full(y_lim)
    return (y, y, y, y)


# ---------- day/night key ----------

@pytest.mark.parametrize("mood,night", [
    ("warm porch bulb at night", True),
    ("dusk, last warm light in the sky", True),
    ("cool dim fluorescent, half the lights off", True),
    ("evening barn, warm low light", True),
    ("dark corridor", True),
    ("flat overcast morning", False),
    ("cool overhead fluorescent", False),
    ("dark clouds, overcast day", False),
    ("sunny noon, dark shadows under the porch", False),
    ("morning haze", False),
    ("darkroom red safelight", False),   # whole words only: "darkroom" is not "dark"
    ("dusty shaft of light", False),
    ("", None),
    (None, None),
])
def test_is_night_mood(mood, night):
    assert ex.is_night_mood(mood) is night


def test_scene_key_splits_day_and_night_in_one_location():
    base = {"chapter_id": "CH05", "location": "LOC_FARMYARD"}
    night = ex.scene_color_key({**base, "lighting_mood": "warm porch bulb at night"})
    day = ex.scene_color_key({**base, "lighting_mood": "flat overcast morning"})
    assert night != day
    assert night[:2] == day[:2] == ("CH05", "LOC_FARMYARD")


def test_scene_key_falls_back_to_old_key_without_mood():
    assert ex.scene_color_key({"chapter_id": "CH05", "location": "LOC_X"}) == ("CH05", "LOC_X")
    assert ex.scene_color_key({"chapter_id": "CH05", "location": "LOC_X", "lighting_mood": ""}) == ("CH05", "LOC_X")


def test_floor_constants_and_mood_floor():
    assert ex.EXPOSURE_FLOOR_NIGHT_Y == 75.0 and ex.EXPOSURE_FLOOR_DAY_Y == 95.0 and ex.EXPOSURE_LOW_Y == 60.0
    assert ex.exposure_floor_y("night barn") == ex.EXPOSURE_FLOOR_NIGHT_Y
    assert ex.exposure_floor_y("flat overcast morning") == ex.EXPOSURE_FLOOR_DAY_Y
    assert ex.exposure_floor_y(None) == ex.EXPOSURE_FLOOR_NIGHT_Y


# ---------- lift curve ----------

def test_lift_curve_protects_blacks_keeps_white_and_is_monotonic():
    g = 1.8
    assert ex.lift_curve(0.0, g) == 0.0
    assert ex.lift_curve(1.0, g) == pytest.approx(1.0)
    assert ex.lift_curve(0.03, g) - 0.03 < 0.01  # blacks barely move
    xs = [i / 200 for i in range(201)]
    ys = [ex.lift_curve(x, g) for x in xs]
    assert all(b >= a - 1e-9 for a, b in zip(ys, ys[1:]))
    assert all(y <= 1.0 + 1e-9 for y in ys)  # no highlight clipping
    assert ex.lift_curve(0.4, g) > 0.4


def test_solve_lift_gamma_reaches_target_or_is_identity():
    target = ex.limited_to_full(75.0) / 255.0
    mean = ex.limited_to_full(58.0) / 255.0
    g = ex.solve_lift_gamma(mean, target)
    assert 1.0 < g <= ex.EXPOSURE_MAX_GAMMA
    assert ex.lift_curve(mean, g) == pytest.approx(target, abs=0.003)
    assert ex.solve_lift_gamma(target + 0.05, target) == 1.0  # never darkens


# ---------- grade filter ----------

def test_grade_lifts_a_dark_night_clip_but_not_a_clip_above_its_floor():
    dark = _stats(58.0)
    vf_dark = MasterAssembler._build_di_grade_vf(
        dark, dark, "cinematic_neutral", False, False, exposure_floor_y=ex.EXPOSURE_FLOOR_NIGHT_Y)
    assert "curves=all=" in vf_dark
    bright = _stats(110.0)
    vf_bright = MasterAssembler._build_di_grade_vf(
        bright, bright, "cinematic_neutral", False, False, exposure_floor_y=ex.EXPOSURE_FLOOR_NIGHT_Y)
    assert "curves=" not in vf_bright
    # no floor passed -> legacy chain unchanged
    assert "curves=" not in MasterAssembler._build_di_grade_vf(dark, dark, "cinematic_neutral", False, False)


def test_day_floor_lifts_more_than_night_floor():
    clip = _stats(80.0)
    g_night = MasterAssembler._plan_exposure_gamma(clip, clip, ex.EXPOSURE_FLOOR_NIGHT_Y)
    g_day = MasterAssembler._plan_exposure_gamma(clip, clip, ex.EXPOSURE_FLOOR_DAY_Y)
    assert g_night == 1.0 and g_day > 1.0


def test_offset_raises_the_lift_after_a_measured_miss():
    clip = _stats(60.0)
    g0 = MasterAssembler._plan_exposure_gamma(clip, clip, 75.0, 0.0)
    g1 = MasterAssembler._plan_exposure_gamma(clip, clip, 75.0, -4.0)
    assert g1 > g0 > 1.0


# ---------- measurement + warning ----------

def test_mean_luma_limited_of_still():
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "g.png"
        Image.new("RGB", (64, 36), (128, 128, 128)).save(p)
        assert ex.mean_luma_limited(p) == pytest.approx(16 + 128 * 219 / 255, abs=0.2)
        black = Path(td) / "b.png"
        Image.new("RGB", (64, 36), (0, 0, 0)).save(black)
        assert ex.mean_luma_limited(black) == pytest.approx(16.0, abs=0.2)
    assert ex.mean_luma_limited(Path("does_not_exist.png")) is None


def test_exposure_warning_threshold():
    assert ex.exposure_warning(59.9, "clip", "S1")["code"] == "EXPOSURE_LOW"
    assert ex.exposure_warning(60.0, "clip", "S1") is None
    assert ex.exposure_warning(None, "clip", "S1") is None


def test_exposure_report_flags_clip_and_master():
    rep = ex.exposure_report({"A": 50.0, "B": 52.0, "C": 90.0}, {"A": 2.0, "B": 2.0, "C": 2.0})
    ids = {(w["scope"], w["id"]) for w in rep["warnings"]}
    assert ("clip", "A") in ids and ("clip", "B") in ids and ("clip", "C") not in ids
    assert rep["master_mean_y"] == pytest.approx(64.0)
    assert ("master", "master") not in ids
    low = ex.exposure_report({"A": 50.0}, {"A": 2.0})
    assert ("master", "master") in {(w["scope"], w["id"]) for w in low["warnings"]}


# ---------- real (synthetic) clips ----------

def _flat_clip(path: Path, rgb_hex: str, secs: int = 3) -> Path:
    subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
         "-f", "lavfi", "-i", f"color=c=0x{rgb_hex}:s=320x180:r=24:d={secs}",
         "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={secs}",
         "-pix_fmt", "yuv420p", "-c:v", "libx264", "-c:a", "aac", "-shortest", str(path)],
        check=True,
    )
    return path


@needs_ffmpeg
def test_mean_luma_limited_of_video(tmp_path: Path):
    y = ex.mean_luma_limited(_flat_clip(tmp_path / "g.mp4", "808080", secs=4))
    assert y == pytest.approx(16 + 128 * 219 / 255, abs=3.0)


@needs_ffmpeg
def test_assemble_lifts_dark_night_clips_and_reports_exposure(tmp_path: Path):
    dark = _flat_clip(tmp_path / "dark.mp4", "2a2a2a", secs=4)       # ~Y 58 limited
    very_dark = _flat_clip(tmp_path / "vdark.mp4", "101010", secs=4)  # stays below the floor / warning
    bright = _flat_clip(tmp_path / "bright.mp4", "a0a0a0", secs=4)
    shots = [
        {"shot_id": "N1", "chapter_id": "CH01", "location": "LOC_A", "lighting_mood": "night barn",
         "audio_mode": "NATIVE_DIALOGUE"},
        {"shot_id": "N2", "chapter_id": "CH01", "location": "LOC_A", "lighting_mood": "dusk",
         "audio_mode": "NATIVE_DIALOGUE"},
        {"shot_id": "D1", "chapter_id": "CH01", "location": "LOC_A", "lighting_mood": "flat overcast morning",
         "audio_mode": "NATIVE_DIALOGUE"},
    ]
    rep = MasterAssembler.assemble_project(
        shots_manifest={"shots": shots},
        clip_paths_by_shot={"N1": dark, "N2": very_dark, "D1": bright},
        output_mp4=tmp_path / "out" / "m.mp4",
        enable_film_grain=False,
        export_stems=False,
    )
    exp = rep["exposure"]
    src = ex.mean_luma_limited(dark)
    assert exp["clip_mean_y"]["N1"] > src + 8          # lifted
    assert exp["clip_mean_y"]["N1"] >= ex.EXPOSURE_FLOOR_NIGHT_Y - 5
    assert exp["clip_mean_y"]["D1"] >= ex.mean_luma_limited(bright) - 6   # bright clip not darkened
    # the darkest clip cannot be brought above the warning threshold by the capped lift -> warning is written
    codes = {(w["code"], w["id"]) for w in rep["qc_warnings"]}
    assert all(c == "EXPOSURE_LOW" for c, _ in codes)
    assert rep["qc_warnings"] == exp["warnings"]
    assert exp["relift_skipped"] == []


# ---------- redo filter swap ----------

def test_swap_filter_in_cmd_replaces_once_and_does_not_mutate_input():
    cmd = ["ffmpeg", "-i", "a.mp4", "-filter_complex", "[0:v]OLD,fps=24[v0]", "-map", "[v0]"]
    out = MasterAssembler._swap_filter_in_cmd(cmd, "OLD", "NEW")
    assert out is not None and out[4] == "[0:v]NEW,fps=24[v0]"
    assert cmd[4] == "[0:v]OLD,fps=24[v0]"


def test_swap_filter_in_cmd_returns_none_when_filter_not_found():
    cmd = ["ffmpeg", "-filter_complex", "[0:v]OTHER[v0]"]
    assert MasterAssembler._swap_filter_in_cmd(cmd, "OLD", "NEW") is None
    assert MasterAssembler._swap_filter_in_cmd(["ffmpeg", "-i", "a.mp4"], "OLD", "NEW") is None
    assert MasterAssembler._swap_filter_in_cmd(["ffmpeg", "-filter_complex"], "OLD", "NEW") is None
