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
