"""Dev Package #20 tests:
1. `flow_rate_guard._sha256_file_bytes` & `lookup_uploaded_frame_token`: stat + 8KB head/tail
   signature SHA-256 memoization avoids re-reading unchanged multi-MB PNGs while invalidating on
   same-size in-place overwrites.
2. `trim_quality.write_sheet`: stages temporary decoded JPEG frames inside `out_path.parent`
   (protecting `C:\\` temp space) with `-threads 2 -an` and cleans up temporary directory cleanly.
3. `ScreenplayCompiler.compile_shots`: suppresses `tight_single_clean_wall_anchor` zero-edge-intrusion
   clause when `presence_edge_v1` (`blk['edge']`) stages an edge partner in frame (no self-contradiction).
4. `cs_handoff_importer.import_fs_handoff_project`: enables `gap_g3_v1: True` (object-only mid-grey
   prop sheets) by default in `world_rules`.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import subprocess

import pytest

from film_pipeline.providers import flow_rate_guard as FRG
from muse_studio.core import trim_quality as TQ
from muse_studio.core.cs_handoff_importer import import_fs_handoff_project
from muse_studio.core.screenplay_compiler import ScreenplayCompiler
from muse_studio.tests.test_cs_handoff_importer_v1 import _sample_handoff


def test_flow_rate_guard_sha256_cache_hits_and_invalidates(tmp_path: Path, monkeypatch):
    FRG._FLOW_SHA256_CACHE.clear()
    png = tmp_path / "KF_FLOW.png"
    v1 = b"FLOW_V1_" + (b"Z" * 150_000) + b"_END1"
    png.write_bytes(v1)
    st_dir = tmp_path / "state"

    FRG.record_uploaded_frame_token("acc_test", "proj_1", png, "tok:abc123", state_dir=st_dir)

    real_sha = hashlib.sha256
    sha_calls = 0

    def _cnt_sha(data: bytes = b""):
        nonlocal sha_calls
        sha_calls += 1
        return real_sha(data)

    monkeypatch.setattr(hashlib, "sha256", _cnt_sha)
    assert FRG._sha256_file_bytes(png) != ""
    assert sha_calls == 0  # served directly from stat + head/tail cache
    tok = FRG.lookup_uploaded_frame_token("acc_test", "proj_1", png, state_dir=st_dir)
    assert tok == "tok:abc123"

    # Same-size overwrite invalidates cache -> misses token lookup!
    monkeypatch.setattr(hashlib, "sha256", real_sha)
    v2 = b"FLOW_V2_" + (b"Z" * 150_000) + b"_END2"
    assert len(v2) == len(v1)
    png.write_bytes(v2)
    assert FRG.lookup_uploaded_frame_token("acc_test", "proj_1", png, state_dir=st_dir) == ""


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg required")
def test_trim_quality_write_sheet_stages_in_parent_and_cleans_up(tmp_path: Path):
    clip = tmp_path / "clip.mp4"
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-y", "-f", "lavfi",
            "-i", "testsrc=size=320x180:rate=24:duration=2",
            "-pix_fmt", "yuv420p", str(clip),
        ],
        check=True,
    )
    sheet_dir = tmp_path / "sheets"
    sheet_path = sheet_dir / "s1.jpg"
    info = TQ.write_sheet(clip, sheet_path, {"duration_s": 2.0, "current": {"start_s": 0.0, "end_s": 1.5}})
    assert sheet_path.is_file() and info["width"] <= 1280
    # Temp folder `.tq_sheet_*` inside `sheet_dir` must be completely cleaned up
    assert list(sheet_dir.glob(".tq_sheet_*")) == []


def test_presence_edge_suppresses_clean_wall_zero_shoulder_intrusion():
    bible = {
        "film_title": "Edge Check",
        "world_rules": {"blocking_v1": True, "presence_edge_v1": True},
        "characters": [
            {"id": "CHAR_A", "name": "Andre", "look_verbatim": "40-year-old Black man in work jacket"},
            {"id": "CHAR_B", "name": "Bryce", "look_verbatim": "38-year-old man in flannel shirt"},
        ],
        "locations": [{"id": "LOC_1", "name": "Porch", "look_verbatim": "wooden farm porch"}],
        "props_ledger": [],
    }
    beats = [
        {
            "beat_id": "B01",
            "chapter_id": "CH01",
            "scene_id": "S01",
            "location": "LOC_1",
            "characters_present": ["CHAR_A", "CHAR_B"],
            "framing": "Wide Shot",
            "action_summary": "Andre and Bryce stand facing each other on the porch.",
        },
        {
            "beat_id": "B02",
            "chapter_id": "CH01",
            "scene_id": "S01",
            "location": "LOC_1",
            "characters_present": ["CHAR_A"],
            "primary_character_id": "CHAR_A",
            "speaker": "Andre",
            "dialogue": "Check the fence post before sundown.",
            "framing": "Medium Shot",
            "shot_craft": "tight_single_clean_wall_anchor",
            "action_summary": "Andre speaks steadily.",
        },
    ]
    man = ScreenplayCompiler.compile_shots(bible, beats, strict_bible=False)
    s2 = man["shots"][1]
    assert s2["blocking"].get("edge") == ["CHAR_B"]
    assert "stays partly in frame" in s2["compiled_prompt"]
    assert "zero stray hair, ear, or shoulder intrusion" not in s2["compiled_prompt"]


def test_cs_handoff_default_enables_gap_g3_v1(tmp_path: Path):
    ho = _sample_handoff()
    res = import_fs_handoff_project(ho, tmp_path / "proj_g3")
    sb = json.loads(Path(res["story_bible"]).read_text(encoding="utf-8"))
    assert sb["world_rules"]["gap_g3_v1"] is True
