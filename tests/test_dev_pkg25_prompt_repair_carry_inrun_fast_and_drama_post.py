"""Dev Package #25:
1. `PromptRepairAgent`: preserves carried/clutched props on `HAND_MUTATION`/`HAND_SPIKE` (`LOCK_STEADY_CARRY_GRIP`
   instead of hiding hands & vanishing props), treats Dirty OTS (`ots_shoulder_cid == speaker_id`) as off-lip
   coverage so retry never injects visible lip-sync on a blurred shoulder, and matches `IDENTITY_DRIFT` (locking
   static camera on Wide shots).
2. `inrun_judge`: stat + 8KB head/tail `blake2b` memoization on `sha256_file` and single forward `cap.grab()` pass
   in `frames_at` (supporting out-of-order & duplicate timestamps without H.264 GOP rewinds).
3. `film_pipeline.drama.post`: stat-cached `probe_video_duration`, single-pass `durs` in `assemble`, and safe
   `_wrap_subtitle_lines` wrapping inside `title_card` so long titles never clip off `1280x720` edges.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest
from PIL import Image

from film_pipeline.drama import post as dp
from muse_studio.core import inrun_judge as ij
from muse_studio.core.prompt_repair_agent import PromptRepairAgent

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")


def test_prompt_repair_preserves_carried_props_handles_ots_offlip_and_locks_wide_identity_drift() -> None:
    carry_shot = {
        "shot_id": "SHOT_001_CH01",
        "framing": "Medium Shot",
        "action_summary": "Brenda clutches the folded plaid blanket tightly against her coat.",
        "prop_state_carried": "Brenda continues holding the plaid blanket.",
        "compiled_prompt": "Medium Shot. Brenda clutches the folded plaid blanket. Both hands clearly visible with five distinct fingers each.",
    }
    rep_carry = PromptRepairAgent.repair_shot(carry_shot, ["HAND_MUTATION"])
    assert "LOCK_STEADY_CARRY_GRIP" in rep_carry["repair_history"][-1]["fixes"]
    assert "below frame" not in rep_carry["compiled_prompt"].lower()
    assert "steady stationary closed hold" in rep_carry["compiled_prompt"].lower()
    assert rep_carry["framing"] == "Medium Shot"

    # Dirty OTS speaker shoulder -> off-lip repair (no "visible lip synchronization"!)
    ots_shot = {
        "shot_id": "SHOT_014",
        "framing": "Over-the-Shoulder",
        "speaker_id": "CHAR_CRAIG",
        "ots_shoulder_cid": "CHAR_CRAIG",
        "dialogue": "[sighs] Put the keys down.",
        "compiled_prompt": "Over-the-Shoulder onto Raymundo. Craig speaks: \"[sighs] Put the keys down.\"",
    }
    rep_ots = PromptRepairAgent.repair_shot(ots_shot, ["DIALOGUE_MISMATCH"])
    assert "visible lip synchronization" not in rep_ots["compiled_prompt"].lower()
    assert "listener's mouth stays naturally closed" in rep_ots["compiled_prompt"].lower()
    assert rep_ots["dialogue"] == "Put the keys down."

    # Plain IDENTITY_DRIFT on Wide Shot locks static tripod & reinforces Image 1
    wide_shot = {
        "shot_id": "SHOT_002",
        "framing": "Wide Establishing Shot",
        "allow_camera_motion": True,
        "intentional_camera_motion": {"native_3d": True, "kind": "push_in_slow"},
        "compiled_prompt": "Smooth 3D camera push-in: Wide Establishing Shot across parking lot.",
    }
    rep_wide = PromptRepairAgent.repair_shot(wide_shot, ["IDENTITY_DRIFT"])
    assert "REINFORCE_REFERENCE_IDENTITY" in rep_wide["repair_history"][-1]["fixes"]
    assert rep_wide["allow_camera_motion"] is False
    assert rep_wide["intentional_camera_motion"]["native_3d"] is False
    assert "exact facial structure and wardrobe from image 1" in rep_wide["compiled_prompt"].lower()


@needs_ffmpeg
def test_inrun_judge_sha_cache_and_single_forward_frames_at(tmp_path: Path) -> None:
    ij._JUDGE_SHA_CACHE.clear()
    f_bin = tmp_path / "take.bin"
    f_bin.write_bytes(b"X" * 90_000)
    exp = hashlib.sha256(b"X" * 90_000).hexdigest()
    assert ij.sha256_file(f_bin) == exp

    sha_calls = {"n": 0}
    orig_sha = hashlib.sha256

    def _spy(*a, **k):
        sha_calls["n"] += 1
        return orig_sha(*a, **k)

    with patch("muse_studio.core.inrun_judge.hashlib.sha256", side_effect=_spy):
        assert ij.sha256_file(f_bin) == exp
        assert sha_calls["n"] == 0

    st = f_bin.stat()
    f_bin.write_bytes(b"Y" * 90_000)
    os.utime(f_bin, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert ij.sha256_file(f_bin) == hashlib.sha256(b"Y" * 90_000).hexdigest()

    clip = tmp_path / "judge_clip.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "testsrc=size=320x180:rate=24:duration=2.0",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            str(clip),
        ],
        check=True,
    )
    rows = ij.frames_at(clip, [1.2, 0.2, 1.2, 0.7])
    assert [t for t, _ in rows] == [1.2, 0.2, 1.2, 0.7]
    assert all(im is not None and im.size == (320, 180) for _, im in rows)


@needs_ffmpeg
def test_drama_post_probe_cache_and_long_title_card_wrapping(tmp_path: Path) -> None:
    dp._DURATION_CACHE.clear()
    clip = tmp_path / "c1.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "color=c=0x203040:s=320x180:r=24:d=2.0",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            str(clip),
        ],
        check=True,
    )
    real_run = subprocess.run
    calls = []

    def _spy_run(cmd, *a, **k):
        calls.append([str(x) for x in cmd])
        return real_run(cmd, *a, **k)

    with patch("subprocess.run", side_effect=_spy_run):
        d1 = dp.probe_video_duration(clip)
        n1 = len(calls)
        d2 = dp.probe_video_duration(clip)
        assert d1 == pytest.approx(2.0, abs=0.1) and d1 == d2
        assert len(calls) == n1  # Stat-cached!

    card = dp.title_card(
        tmp_path / "long_title.png",
        [("At Twenty Below, a Night Cook Locked Out the Men Trying to Evict a Child", 56)],
    )
    arr = np.asarray(Image.open(card))
    assert arr.shape == (720, 1280, 3)
    assert int(arr[:, :40, :].max()) == 0, "Title clipped into left edge of 1280x720 card!"
    assert int(arr[:, 1240:, :].max()) == 0, "Title clipped into right edge of 1280x720 card!"
    assert int(arr[220:500, 120:1160, :].max()) > 200
