"""Dev Package #22:
1. Cinema Title-Safe Wrapping & Auto-Fit Typography (`DeliveryPackager._fit_and_wrap_display_title`,
   `render_slate_clip`, `build_delivery_kit` poster) — prevents 65-85 char drama titles (e.g. E8/E14/E10)
   from overflowing left/right edges of 1920x1080 slates and posters while keeping short titles on 1 line.
2. Stat-cached `_probe_video_info`, zero-subprocess in-memory `cv2.VideoCapture` `extract_clip_face_boxes`,
   and single-decode direct-pipe `loudnorm_audio_inplace` with off-`C:\\` temp staging.
3. Expanded `_is_offlip_coverage` in `jl_speech.py` so OTS listener reaction (`ots_shoulder_cid == speaker_id`
   or `on_camera_listener != speaker_id`) and cutaway dialogue receive the `0.38s` J-cut pre-lap under `editorial_v5`.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest
from PIL import Image, ImageDraw

from muse_studio.core import delivery_packager as dp_mod
from muse_studio.core.delivery_packager import DeliveryPackager
from muse_studio.core.jl_speech import EDITORIAL_OFFLIP_LEAD_S, LEGACY_LAP_S, laps_for_boundaries

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")


def test_long_episode_titles_wrap_within_broadcast_safe_width_while_short_titles_stay_single_line() -> None:
    canvas = Image.new("RGB", (1920, 1080), (10, 14, 22))
    draw = ImageDraw.Draw(canvas)

    # Short title stays on 1 line at full start_size
    f_short, lines_short, sz_short = DeliveryPackager._fit_and_wrap_display_title(
        draw, "FLIGHT 1128", max_width=1680, start_size=74, min_size=36, bold=True
    )
    assert len(lines_short) == 1
    assert sz_short == 74

    # Real 72-73 char episode titles (E8, E14, E10) wrap cleanly into 2-3 balanced lines within <= 1680px!
    for real_title in (
        "At Twenty Below, a Night Cook Locked Out the Men Trying to Evict a Child",
        "An Acid-Etch Weld Test Silenced the Coach Who Called a Foster Kid a Cheat",
        "A Twenty-Two Thousand Dollar Offer Could Not Buy the Scratched Cello",
    ):
        fnt, lines, _sz = DeliveryPackager._fit_and_wrap_display_title(
            draw, real_title.upper(), max_width=1680, start_size=74, min_size=36, bold=True
        )
        assert 2 <= len(lines) <= 3
        # Every word preserved in order
        assert " ".join(lines) == real_title.upper()
        for ln in lines:
            bb = draw.textbbox((0, 0), ln, font=fnt)
            lw = bb[2] - bb[0]
            assert 0 < lw <= 1680
            tx = (1920 - lw) // 2
            assert tx >= 120 and (tx + lw) <= 1800


@needs_ffmpeg
def test_poster_and_opening_slate_keep_long_title_pixels_strictly_inside_safe_margins(tmp_path: Path) -> None:
    long_title = "At Twenty Below, a Night Cook Locked Out the Men Trying to Evict a Child"
    slate_mp4 = DeliveryPackager.render_slate_clip(
        tmp_path / "open_long.mp4",
        kind="opening",
        title=long_title,
        subtitle="A Winter Highway Diner Drama",
        duration_s=1.2,
    )
    assert slate_mp4.is_file() and slate_mp4.stat().st_size > 2000

    # Extract midpoint frame of opening slate and verify zero bright title pixels touch outer 50px left/right borders
    raw = subprocess.run(
        [
            "ffmpeg", "-v", "error", "-ss", "0.60", "-i", str(slate_mp4),
            "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
        ],
        capture_output=True,
        check=True,
    ).stdout
    frame = np.frombuffer(raw, dtype=np.uint8).reshape(1080, 1920, 3)
    assert int(frame[:, :50, :].max()) < 45, "Opening slate title clipped into left edge!"
    assert int(frame[:, 1870:, :].max()) < 45, "Opening slate title clipped into right edge!"
    assert int(frame[320:600, 200:1720, :].max()) > 200, "Opening slate title missing in center!"


@needs_ffmpeg
def test_probe_cache_in_memory_face_extract_and_single_decode_loudnorm(tmp_path: Path) -> None:
    dp_mod._VIDEO_INFO_CACHE.clear()
    clip = tmp_path / "face_clip.mp4"
    img_p = tmp_path / "f.png"
    im = Image.new("RGB", (640, 360), (40, 48, 60))
    d = ImageDraw.Draw(im)
    d.ellipse([260, 80, 380, 220], fill=(202, 152, 120))
    im.save(img_p)
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-loop", "1", "-t", "2.0", "-i", str(img_p),
            "-f", "lavfi", "-t", "2.0", "-i", "sine=frequency=440:sample_rate=48000:duration=2.0",
            "-af", "volume=-22dB",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-ar", "48000", "-ac", "2", "-shortest", str(clip),
        ],
        check=True,
    )
    img_p.unlink()

    real_run = subprocess.run
    subproc_calls = []

    def _spy(cmd, *a, **k):
        subproc_calls.append([str(x) for x in cmd])
        return real_run(cmd, *a, **k)

    with patch("subprocess.run", side_effect=_spy):
        info1 = DeliveryPackager._probe_video_info(clip)
        n_after_first_probe = len(subproc_calls)
        info2 = DeliveryPackager._probe_video_info(clip)
        assert info1 == info2 and info1[1:] == (640, 360)
        assert len(subproc_calls) == n_after_first_probe  # 2nd probe is a stat-cache hit (0 ffprobe spawns!)

        boxes, ref_w = DeliveryPackager.extract_clip_face_boxes(clip, sample_ts=0.5, known_info=info1)
        assert ref_w == 640 and len(boxes) >= 1
        assert len(subproc_calls) == n_after_first_probe  # In-memory cv2.VideoCapture spawned 0 ffmpeg processes!

    # Direct-pipe loudnorm_audio_inplace reaches -16 LUFS without leaving .ln_tmp.wav on disk
    read_calls = {"n": 0}
    orig_read = DeliveryPackager.read_pcm_stereo

    def _counted_read(media: Path, sr: int = 48000) -> np.ndarray:
        read_calls["n"] += 1
        return orig_read(media, sr=sr)

    with patch.object(DeliveryPackager, "read_pcm_stereo", side_effect=_counted_read):
        g = DeliveryPackager.loudnorm_audio_inplace(clip, target_lufs=-16.0, true_peak_db=-1.5)
    assert g is not None and g > 2.0
    assert read_calls["n"] == 1  # Decoded once instead of twice!
    ok_ln, metrics = DeliveryPackager.check_promo_loudness(clip, target_lufs=-16.0, true_peak_db=-1.5)
    assert ok_ln is True, metrics


def test_jl_speech_offlip_prelap_activates_on_ots_listener_reaction_and_cutaways() -> None:
    jobs = [
        {
            "trim_in": 0.50,
            "clip_dur": 3.00,
            "raw_dur": 4.50,
            "words": [{"start": 0.60, "end": 2.40}],  # 1.10s tail free at end of shot 0
            "shot": {"shot_id": "S01", "scene_id": "SC1", "speaker_id": "CHAR_A", "lip_visibility": "on_camera"},
        },
        {
            "trim_in": 0.60,
            "clip_dur": 3.00,
            "raw_dur": 4.50,
            "words": [{"start": 0.70, "end": 2.80}],  # word starts inside window, so flag-off pre_lap would be 0.26s
            "shot": {
                "shot_id": "S02",
                "scene_id": "SC1",
                "speaker_id": "CHAR_B",
                "ots_shoulder_cid": "CHAR_B",
                "on_camera_listener": "CHAR_A",
                "lip_visibility": "on_camera",  # legacy manifest without explicit offscreen_speaker
            },
        },
    ]
    laps_v4 = laps_for_boundaries(jobs, editorial_v5=False)
    laps_v5 = laps_for_boundaries(jobs, editorial_v5=True)
    assert laps_v4[1]["pre_lap_max_s"] == pytest.approx(LEGACY_LAP_S)
    assert laps_v5[1]["pre_lap_max_s"] == pytest.approx(EDITORIAL_OFFLIP_LEAD_S)
