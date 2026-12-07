from __future__ import annotations

from pathlib import Path
import subprocess

import numpy as np

from muse_studio.core.delivery_packager import DeliveryPackager


def test_high_crest_factor_promo_short_reaches_minus_16_lufs_gate(tmp_path: Path) -> None:
    sr = 48000
    t = np.linspace(0.0, 4.0, sr * 4, endpoint=False, dtype=np.float32)
    # Quiet continuous speech-band tone (~-29 LUFS) + one brief -0.4 dBFS cello/bow transient spike!
    bed = 0.035 * np.sin(2.0 * np.pi * 440.0 * t)
    pcm = np.stack([bed, bed], axis=1).astype(np.float32)
    pcm[sr : sr + 800, :] = 0.95 * np.sin(2.0 * np.pi * 880.0 * t[:800])[:, None]

    wav = DeliveryPackager.write_pcm_stereo(tmp_path / "src.wav", pcm, sr=sr)
    mp4 = tmp_path / "shorts_vertical_9x16.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=64x114:d=4:r=24",
            "-i",
            str(wav),
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-shortest",
            str(mp4),
        ],
        check=True,
    )

    gain = DeliveryPackager.loudnorm_audio_inplace(mp4, target_lufs=-16.0, true_peak_db=-1.5)
    assert gain is not None and gain > 10.0
    ok, metrics = DeliveryPackager.check_promo_loudness(mp4, target_lufs=-16.0, true_peak_db=-1.5)
    assert ok is True, metrics
    assert abs(float(metrics["integrated_lufs"]) - (-16.0)) <= DeliveryPackager.PROMO_LOUDNESS_TOLERANCE_LU
    assert float(metrics["true_peak_dbfs"]) <= -1.5


def test_sparse_dialogue_ebur128_vs_loudnorm_meter_offset_closed_loop(tmp_path: Path) -> None:
    """Dev Package #80: when sparse gated speech + silence causes ebur128 and loudnorm meters
    to differ by >1.5 LU, loudnorm_audio_inplace feeds back the measured loudnorm residual into
    eff_target so check_promo_loudness passes cleanly."""
    sr = 48000
    n = sr * 12
    pcm = np.zeros((n, 2), dtype=np.float32)
    t_seg = np.linspace(0.0, 1.0, sr, endpoint=False, dtype=np.float32)
    # Sparse quiet bursts separated by silence (triggers ebur128 vs loudnorm relative gating divergence)
    for sec in (1, 5, 9):
        burst = (0.04 * np.sin(2.0 * np.pi * 320.0 * t_seg)).astype(np.float32)
        pcm[sec * sr : (sec + 1) * sr, :] = burst[:, None]
    pcm[sr + 200 : sr + 500, :] = 0.85

    wav = DeliveryPackager.write_pcm_stereo(tmp_path / "sparse.wav", pcm, sr=sr)
    mp4 = tmp_path / "trailer_1080p.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=128x72:d=12:r=24",
            "-i",
            str(wav),
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-shortest",
            str(mp4),
        ],
        check=True,
    )

    gain = DeliveryPackager.loudnorm_audio_inplace(mp4, target_lufs=-16.0, true_peak_db=-1.5)
    assert gain is not None
    ok, metrics = DeliveryPackager.check_promo_loudness(mp4, target_lufs=-16.0, true_peak_db=-1.5)
    assert ok is True, metrics
    assert abs(float(metrics["integrated_lufs"]) - (-16.0)) <= 1.25
    assert float(metrics["true_peak_dbfs"]) <= -1.5

