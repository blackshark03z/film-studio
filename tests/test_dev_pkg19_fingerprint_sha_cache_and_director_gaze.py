"""Dev Package #19 tests:
1. `design_check.render_fingerprint` & `lane_autopilot._render_fingerprint`: stat + 8KB head/tail
   signature SHA-256 memoization avoids re-reading unchanged multi-MB PNGs across waves while
   invalidating immediately on same-size in-place overwrites.
2. `director_pass._check_screen_direction`: glancing/staring/watching/nodding/facing toward the
   opposite screen side does NOT trigger a false `SCREEN_DIRECTION_FLIP`, while a real uncrossed
   standing-side flip still reports `SCREEN_DIRECTION_FLIP`.
3. `otio_export.probe_fps`: memoizes `ffprobe` frame-rate lookups per `(resolved_path, size, mtime_ns)`.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
import subprocess

from film_pipeline.agentic import lane_autopilot as AP
from muse_studio.core import design_check as DC
from muse_studio.core import director_pass as DP
from muse_studio.core import otio_export as OTIO


def test_fingerprint_sha_cache_hits_and_invalidates_on_same_size_overwrite(tmp_path: Path, monkeypatch):
    DC._FILE_SHA256_CACHE.clear()
    AP._AP_SHA256_CACHE.clear()

    kf = tmp_path / "KF_001.png"
    payload_v1 = b"HEADER_V1_" + (b"X" * 200_000) + b"_TAIL_V1"
    kf.write_bytes(payload_v1)

    shot = {
        "shot_id": "SHOT_001",
        "compiled_prompt": "Wide Shot in workshop.",
        "duration_s": 8.0,
        "audio_mode": "SILENT",
        "dialogue": None,
        "speaker": "",
        "first_frame_path": str(kf),
        "extra_refs": [],
    }

    fp_dc_1 = DC.render_fingerprint(shot, simulate=False)
    fp_ap_1 = AP._render_fingerprint(tmp_path, shot, simulate=False)
    assert fp_dc_1 == fp_ap_1

    # Second call hits cache without calling hashlib.sha256() on file chunks
    real_sha256 = hashlib.sha256
    sha_calls = 0

    def _counting_sha256(data: bytes = b""):
        nonlocal sha_calls
        sha_calls += 1
        return real_sha256(data)

    monkeypatch.setattr(hashlib, "sha256", _counting_sha256)
    fp_dc_2 = DC.render_fingerprint(shot, simulate=False)
    fp_ap_2 = AP._render_fingerprint(tmp_path, shot, simulate=False)
    assert fp_dc_2 == fp_dc_1 and fp_ap_2 == fp_ap_1
    # Only the 2 outer JSON payload digests call hashlib.sha256; 0 file-stream sha256 calls!
    assert sha_calls == 2

    # Same-size in-place overwrite changes head/tail blake2b -> invalidates cache immediately!
    monkeypatch.setattr(hashlib, "sha256", real_sha256)
    payload_v2 = b"HEADER_V2_" + (b"X" * 200_000) + b"_TAIL_V2"
    assert len(payload_v2) == len(payload_v1)
    kf.write_bytes(payload_v2)
    fp_dc_3 = DC.render_fingerprint(shot, simulate=False)
    fp_ap_3 = AP._render_fingerprint(tmp_path, shot, simulate=False)
    assert fp_dc_3 == fp_ap_3
    assert fp_dc_3 != fp_dc_1


def test_director_pass_glance_and_watch_do_not_trigger_false_screen_flip():
    cast = DP._Cast(
        {
            "characters": [
                {"id": "CHAR_CHLOE", "name": "Chloe"},
                {"id": "CHAR_CRAIG", "name": "Craig"},
            ]
        }
    )
    beats_ok = [
        {
            "beat_id": "B01",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_DINER",
            "camera_angle": "35mm medium two-shot framing Chloe on screen-left and Craig on screen-right",
            "action_summary": "Chloe glances screen-right as Craig nods screen-left.",
        },
        {
            "beat_id": "B02",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_DINER",
            "camera_angle": "50mm single framing Chloe on screen-left",
            "action_summary": "Chloe stares screen-right while watching Craig.",
        },
    ]
    assert DP._check_screen_direction(beats_ok, cast) == []

    # Real uncrossed standing flip still triggers SCREEN_DIRECTION_FLIP
    beats_flip = [
        beats_ok[0],
        {
            "beat_id": "B03",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_DINER",
            "camera_angle": "50mm single framing Chloe on screen-right",
            "action_summary": "Chloe stands quietly.",
        },
    ]
    flips = DP._check_screen_direction(beats_flip, cast)
    assert len(flips) == 1 and flips[0]["code"] == "SCREEN_DIRECTION_FLIP"


def test_otio_probe_fps_memoizes_ffprobe(tmp_path: Path, monkeypatch):
    OTIO._FPS_PROBE_CACHE.clear()
    clip = tmp_path / "master.mp4"
    clip.write_bytes(b"FAKE_MP4_DATA")
    calls = 0

    def _fake_check_output(*_a, **_kw) -> str:
        nonlocal calls
        calls += 1
        return "24000/1001\n"

    monkeypatch.setattr(subprocess, "check_output", _fake_check_output)
    f1 = OTIO.probe_fps(clip)
    f2 = OTIO.probe_fps(clip)
    assert f1 == f2 == 23.976024
    assert calls == 1
