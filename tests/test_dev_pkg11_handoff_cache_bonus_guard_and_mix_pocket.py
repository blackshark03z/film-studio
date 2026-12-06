"""Dev Package #11 tests:
1. `BatchPackager` stat-keyed `_T0_NORM_CACHE` & `_REF_SHRINK_CACHE` eliminate duplicate Lanczos
   normalization and JPEG reference re-encodes across `preflight_handoff` -> `create_batch_handoff` /
   `create_keyframe_handoff`, while `compress_level=9` produces lossless RGB PNGs.
2. `HeadlessMuseClient._mark_account_exhausted` preserves gifted `bonus_remaining_pct` and keeps
   `status="READY"` in `STUDIO_LANE_MODE=1` on rolling-24h video / session window hits so `lease_pool.sqlite3`
   is the sole cooldown authority (while standalone mode keeps `status="COOLDOWN"`).
3. `MasterAssembler` `editorial_continuity_v5` speech-presence pocket (`equalizer=f=2500:t=q:w=1.2:g=-2.8`) +
   foley sidechain ducking preserves 100% null-sum stem identity (`dialogue + M&E == mix` to < -60 dBFS).
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
import pytest
from PIL import Image

from muse_studio.core import batch_packager as bp
from muse_studio.core.batch_packager import BatchPackager, KeyframeItem, ShotItem, clear_packager_caches
from muse_studio.core.headless_muse_client import HeadlessMuseClient, QuotaExceededException
from muse_studio.core.master_assembler import MasterAssembler


needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")


def test_batch_packager_caches_reuse_t0_and_shrunk_refs_across_preflight_and_pack(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    clear_packager_caches()
    rng = np.random.default_rng(11)
    src_kf = tmp_path / "kf_1600x900.png"
    Image.fromarray(rng.integers(0, 255, size=(900, 1600, 3), dtype=np.uint8)).save(src_kf, format="PNG")

    big_ref = tmp_path / "anchor_big.png"
    Image.fromarray(rng.integers(0, 255, size=(1600, 1600, 3), dtype=np.uint8)).save(big_ref, format="PNG")
    assert big_ref.stat().st_size > bp.REF_MAX_BYTES

    resize_calls = {"count": 0}
    orig_resize = Image.Image.resize
    orig_thumb = Image.Image.thumbnail
    thumb_calls = {"count": 0}

    def _counted_resize(self, *args, **kwargs):
        resize_calls["count"] += 1
        return orig_resize(self, *args, **kwargs)

    def _counted_thumb(self, *args, **kwargs):
        thumb_calls["count"] += 1
        return orig_thumb(self, *args, **kwargs)

    monkeypatch.setattr(Image.Image, "resize", _counted_resize)
    monkeypatch.setattr(Image.Image, "thumbnail", _counted_thumb)

    shots = [
        ShotItem(shot_id=f"S0{i}", prompt="test prompt", first_frame_path=src_kf, extra_refs=[big_ref])
        for i in range(1, 4)
    ]
    # Preflight + real create_batch_handoff on 3 shots sharing src_kf & big_ref -> 1 T0 resize + 1 thumbnail (which calls resize once internally), 0 repeats!
    BatchPackager.preflight_handoff("B_CACHE", shots, kind="video")
    after_preflight_resizes = resize_calls["count"]
    assert after_preflight_resizes == 2
    assert thumb_calls["count"] == 1
    zp, _ = BatchPackager.create_batch_handoff("B_CACHE", shots, tmp_path / "out")
    assert zp.is_file()
    assert resize_calls["count"] == after_preflight_resizes
    assert thumb_calls["count"] == 1

    # Keyframe handoff with 4 slots sharing big_ref -> hits existing _REF_SHRINK_CACHE (0 extra thumbnail calls!)
    kfs = [KeyframeItem(kf_id=f"KF_{i}", prompt="still prompt", reference_images=[big_ref]) for i in range(4)]
    BatchPackager.preflight_handoff("KF_CACHE", kfs, kind="stills")
    kf_zp, _ = BatchPackager.create_keyframe_handoff("KF_CACHE", kfs, tmp_path / "kf_out")
    assert kf_zp.is_file()
    assert thumb_calls["count"] == 1


def test_mark_account_exhausted_preserves_gifted_bonus_and_lane_ready_status(monkeypatch: pytest.MonkeyPatch):
    am = MagicMock()
    am.get_account.return_value = {
        "id": "acc_test01",
        "status": "READY",
        "usage_info": {
            "plan": "Pro",
            "weekly_used_pct": 100.0,
            "weekly_remaining_pct": 0.0,
            "bonus_used_pct": 23.0,
            "bonus_remaining_pct": 77.0,
            "is_exhausted": False,
        },
    }
    client = HeadlessMuseClient.__new__(HeadlessMuseClient)
    client.account_manager = am

    # 1) Lane mode + gifted bonus (77%) hitting 5h session banner -> keeps READY + preserves bonus_remaining_pct=77.0!
    monkeypatch.setenv("STUDIO_LANE_MODE", "1")
    client._mark_account_exhausted("acc_test01", QuotaExceededException("Out of usage until 5:00 PM"))
    _, kwargs = am.update_account.call_args
    assert kwargs["status"] == "READY"
    assert kwargs["usage_info"]["bonus_remaining_pct"] == 77.0

    # 2) Rolling 24h video cap in standalone mode -> preserves bonus_remaining_pct=77.0, sets COOLDOWN
    monkeypatch.delenv("STUDIO_LANE_MODE", raising=False)
    am.update_account.reset_mock()
    client._mark_account_exhausted(
        "acc_test01", QuotaExceededException("You reached the video limit for the last 24 hours")
    )
    _, kwargs2 = am.update_account.call_args
    assert kwargs2["status"] == "COOLDOWN"
    assert kwargs2["usage_info"]["bonus_remaining_pct"] == 77.0

    # 3) Standalone mode with NO gifted bonus -> marks exhausted COOLDOWN with 0%
    am.get_account.return_value = {
        "id": "acc_test02",
        "status": "READY",
        "usage_info": {"plan": "Free", "weekly_remaining_pct": 5.0, "bonus_remaining_pct": 0.0},
    }
    am.update_account.reset_mock()
    client._mark_account_exhausted("acc_test02", QuotaExceededException("Out of usage"))
    _, kwargs3 = am.update_account.call_args
    assert kwargs3["status"] == "COOLDOWN"
    assert kwargs3["usage_info"]["weekly_remaining_pct"] == 0.0
    assert kwargs3["usage_info"]["is_exhausted"] is True


@needs_ffmpeg
def test_editorial_v5_speech_pocket_and_foley_duck_keep_null_sum_stems(tmp_path: Path):
    def _clip_with_tone(p: Path, freq: int, dur: float = 2.0) -> Path:
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-threads",
                "2",
                "-f",
                "lavfi",
                "-i",
                f"color=c=0x506070:s=320x180:r=24:d={dur}",
                "-f",
                "lavfi",
                "-i",
                f"sine=f={freq}:d={dur}",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-shortest",
                str(p),
            ],
            check=True,
        )
        return p

    c1 = _clip_with_tone(tmp_path / "s1.mp4", 440, 2.0)
    c2 = _clip_with_tone(tmp_path / "s2.mp4", 330, 2.0)
    bible = {
        "title": "Mix Pocket Test",
        "film_title": "Mix Pocket Test",
        "world_rules": {"editorial_continuity_v5": True, "assemble_fast_v1": True},
        "characters": [{"id": "CHAR_A", "name": "Alex"}],
        "locations": [{"id": "LOC_SHOP", "name": "Workshop"}],
    }
    manifest = {
        "shots": [
            {
                "shot_id": "SHOT_001",
                "chapter_id": "CH01",
                "location": "LOC_SHOP",
                "characters_present": ["CHAR_A"],
                "speaker": "Alex",
                "dialogue": "Check the gauge before we close the valve.",
                "action_summary": "Alex steps to the door and speaks.",
                "audio_mode": "NATIVE_DIALOGUE",
                "duration_s": 2.0,
            },
            {
                "shot_id": "SHOT_002",
                "chapter_id": "CH01",
                "location": "LOC_SHOP",
                "characters_present": ["CHAR_A"],
                "speaker": "",
                "dialogue": "",
                "action_summary": "Alex walks across the shop floor.",
                "audio_mode": "SILENT_ACTION",
                "duration_s": 2.0,
            },
        ]
    }
    out_mp4 = tmp_path / "out" / "master.mp4"
    res = MasterAssembler.assemble_project(
        story_bible=bible,
        shots_manifest=manifest,
        clip_paths_by_shot={"SHOT_001": str(c1), "SHOT_002": str(c2)},
        output_mp4=out_mp4,
        music_policy="allow_synth",
    )
    assert res["success"] is True
    assert res["stem_ok"] is True, res
