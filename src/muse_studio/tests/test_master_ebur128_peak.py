"""Regression: MasterAssembler.measure_ebur128 must report the true peak (ebur128 needs peak=true)."""
import shutil
import subprocess
from pathlib import Path

import pytest

from muse_studio.core.master_assembler import MasterAssembler

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")


def test_measure_ebur128_reports_true_peak(tmp_path: Path):
    wav = tmp_path / "tone.wav"
    subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
         "-i", "sine=frequency=440:sample_rate=48000:duration=3", "-af", "volume=0.5", str(wav)],
        check=True,
    )
    stats = MasterAssembler.measure_ebur128(wav)
    assert stats["integrated_lufs"] is not None
    # lavfi sine is 1/8 scale (-18 dBFS); x0.5 -> about -24 dBFS; before the fix this was None
    assert stats["true_peak_dbfs"] is not None
    assert -26.0 < stats["true_peak_dbfs"] < -22.0
