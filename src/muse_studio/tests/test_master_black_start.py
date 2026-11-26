"""Regression (P1 S15-S23): every flashback shot used to fade in on its own and open on 2 black frames.

Fade-in is now only for the shot that enters a flashback (or asks for a fade; a dissolve between two shots is a
cross-dissolve), and a post-normalise blackdetect guard flags any normalised clip that opens on black when no fade-in was requested and the source is not black.
"""
import shutil
import subprocess
from pathlib import Path

import pytest

from muse_studio.core.master_assembler import MasterAssembler

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")

STATS = (120.0, 120.0, 120.0, 120.0)


def _shot(**kw):
    return {"shot_id": "S", "is_flashback": False, "transition_in": "cut", **kw}


# ---------- fade-in decision (pure logic) ----------

def test_flashback_run_fades_in_only_on_its_first_shot():
    cut_fb = _shot(is_flashback=True)
    present = _shot()
    assert MasterAssembler._wants_fade_in(cut_fb, present) is True       # entering the flashback
    assert MasterAssembler._wants_fade_in(cut_fb, cut_fb) is False       # S16..S23: hard cut inside it
    assert MasterAssembler._wants_fade_in(cut_fb, None) is True          # film opens in a flashback


def test_explicit_transition_still_fades_in():
    assert MasterAssembler._wants_fade_in(_shot(transition_in="fade_in"), None) is True
    assert MasterAssembler._wants_fade_in(_shot(transition_in="fade"), _shot()) is True
    assert MasterAssembler._wants_fade_in(_shot(transition_in="dissolve"), None) is True  # nothing to blend with


def test_dissolve_between_two_shots_is_a_cross_dissolve_not_a_fade_from_black():
    assert MasterAssembler._wants_fade_in(_shot(transition_in="dissolve"), _shot()) is False
    assert MasterAssembler._wants_fade_in(_shot(transition_in="dissolve", is_flashback=True),
                                          _shot(is_flashback=True)) is False


def test_plain_cut_does_not_fade_in():
    assert MasterAssembler._wants_fade_in(_shot(), _shot()) is False
    assert MasterAssembler._wants_fade_in(_shot(), None) is False


def test_di_grade_filter_has_fade_in_only_when_asked():
    on = MasterAssembler._build_di_grade_vf(STATS, STATS, "warm_flashback", False, add_fade_in=True)
    off = MasterAssembler._build_di_grade_vf(STATS, STATS, "warm_flashback", False, add_fade_in=False)
    assert "fade=t=in" in on and "fade=t=in" not in off


# ---------- blackdetect guard on real (synthetic) clips ----------

def _make_clip(path: Path, vf: str = "null", src: str = "testsrc2=") -> Path:
    subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
         "-i", f"{src}size=320x180:rate=24:duration=2", "-vf", vf, "-pix_fmt", "yuv420p", str(path)],
        check=True,
    )
    return path


@needs_ffmpeg
def test_fade_in_clip_is_detected_as_black_start_and_plain_clip_is_not(tmp_path):
    plain = _make_clip(tmp_path / "plain.mp4")
    faded = _make_clip(tmp_path / "faded.mp4", vf="fade=t=in:st=0:d=0.45")
    assert MasterAssembler._starts_black(plain) is False
    assert MasterAssembler._starts_black(faded) is True


@needs_ffmpeg
def test_unrequested_black_start_is_flagged(tmp_path):
    raw = _make_clip(tmp_path / "raw.mp4")
    norm = _make_clip(tmp_path / "norm.mp4", vf="fade=t=in:st=0:d=0.45")
    assert MasterAssembler._unwanted_black_start(norm, raw, 0.0, fade_in_requested=False) is True


@needs_ffmpeg
def test_requested_fade_in_is_not_flagged(tmp_path):
    raw = _make_clip(tmp_path / "raw.mp4")
    norm = _make_clip(tmp_path / "norm.mp4", vf="fade=t=in:st=0:d=0.45")
    assert MasterAssembler._unwanted_black_start(norm, raw, 0.0, fade_in_requested=True) is False


@needs_ffmpeg
def test_black_source_is_not_blamed_on_normalise(tmp_path):
    raw = _make_clip(tmp_path / "raw_black.mp4", src="color=c=black:")
    norm = _make_clip(tmp_path / "norm_black.mp4", src="color=c=black:")
    assert MasterAssembler._unwanted_black_start(norm, raw, 0.0, fade_in_requested=False) is False


@needs_ffmpeg
def test_clean_normalised_clip_passes(tmp_path):
    raw = _make_clip(tmp_path / "raw.mp4")
    norm = _make_clip(tmp_path / "norm.mp4")
    assert MasterAssembler._unwanted_black_start(norm, raw, 0.0, fade_in_requested=False) is False
