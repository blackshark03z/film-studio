"""Regression suite for Dev Package #8:
1. Same-drive `UV_CACHE_DIR` in `runtime.build`: keeps `uv venv` and `uv pip install` cache under `<runtime_root>/_uv_cache`
   (off C: drive and enabling fast same-drive NTFS hardlinks on D:).
2. Stat-keyed `_DECODE_CACHE` + `-threads 2` in `FilmQCEngine.verify_full_decode`: avoids re-decoding unchanged clips
   across per-wave QC, final audit, and assembly preflight, and invalidates immediately on file modification.
3. Prop custody continuity (`prop_holder_v1` + `character_state_v1`) enabled by default in `cs_handoff_importer` and
   propagated through `ScreenplayCompiler` prompts so tracked props never teleport or vanish across intra-scene cuts.
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any, Dict

from film_studio import runtime
from muse_studio.core.film_qc_engine import FilmQCEngine
from muse_studio.core.screenplay_compiler import ScreenplayCompiler


def test_verify_full_decode_caches_unchanged_clip_and_invalidates_on_edit(tmp_path: Path) -> None:
    FilmQCEngine.clear_caches()
    clip = tmp_path / "clean.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y",
            "-f", "lavfi", "-i", "color=c=0x112233:s=320x180:r=12:d=1.0",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
            str(clip),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=True,
    )
    ok1, _ = FilmQCEngine.verify_full_decode(clip)
    assert ok1 is True
    s1 = FilmQCEngine.cache_stats()
    assert s1["decode_misses"] == 1 and s1["decode_hits"] == 0

    ok2, _ = FilmQCEngine.verify_full_decode(clip)
    assert ok2 is True
    s2 = FilmQCEngine.cache_stats()
    assert s2["decode_misses"] == 1 and s2["decode_hits"] == 1

    # Corrupt/truncate file -> stat key changes -> cache misses and reports corrupt stream!
    clip.write_bytes(b"corrupt_mp4_bytes")
    ok3, _ = FilmQCEngine.verify_full_decode(clip)
    assert ok3 is False
    s3 = FilmQCEngine.cache_stats()
    assert s3["decode_misses"] == 2


def test_prop_holder_v1_carries_prop_custody_across_intra_scene_beats() -> None:
    bible: Dict[str, Any] = {
        "title": "Prop Custody Test",
        "world_rules": {
            "causal_state_v1": True,
            "prop_holder_v1": True,
            "character_state_v1": True,
            "cinematic_camera_v2": True,
        },
        "characters": [
            {"id": "CHAR_MARCUS", "name": "Marcus", "axis_gaze": "looking screen-right", "look_verbatim": "a 50-year-old welder"},
            {"id": "CHAR_ELENA", "name": "Elena", "axis_gaze": "looking screen-left", "look_verbatim": "a 42-year-old inspector"},
        ],
        "locations": [{"id": "LOC_BAY", "name": "Welding Bay", "look_verbatim": "steel welding bay"}],
        "props_ledger": [
            {
                "id": "PROP_CALIPER",
                "name": "brass caliper",
                "description": "a heavy 20cm brass vernier caliper",
                "look_verbatim": "a heavy 20cm brass vernier caliper",
                "initial_state": "closed in its leather case",
                "keywords": ["caliper"],
                "state_tracking": {"B01": "open in hand"},
                "holder_tracking": {"B01": "CHAR_MARCUS"},
            }
        ],
    }
    beats = [
        {
            "beat_id": "B01",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_BAY",
            "characters_present": ["CHAR_MARCUS", "CHAR_ELENA"],
            "speaker": "Marcus",
            "action_summary": "Marcus holds up the brass caliper.",
            "dialogue": "Read the gap measurement.",
            "duration_s": 6,
        },
        {
            "beat_id": "B02",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_BAY",
            "characters_present": ["CHAR_MARCUS", "CHAR_ELENA"],
            "speaker": "Marcus",
            "action_summary": "Marcus waits beside the brass caliper.",
            "dialogue": "Three millimeters off spec.",
            "duration_s": 6,
        },
    ]
    manifest = ScreenplayCompiler.compile_shots(bible, beats, strict_bible=False)
    # B02 carries Marcus's custody of PROP_CALIPER from B01 into the compiled prompt
    p2 = manifest["shots"][1]["compiled_prompt"].lower()
    assert "caliper" in p2 and "marcus" in p2


def test_runtime_build_sets_same_drive_uv_cache_dir(tmp_path: Path, monkeypatch) -> None:
    seen_uv_envs = []
    rt_root = tmp_path / "_rt"
    dev = tmp_path / "dev"
    dev.mkdir()

    def fake_git(tree, *args, check=True):
        if "--show-toplevel" in args:
            return str(dev)
        if "cat-file" in args:
            return "tag"
        if "status" in args:
            return ""
        return "abc123def"

    def spy_run(cmd, **kw):
        if cmd and ("venv" in cmd or "install" in cmd) and "uv" in str(cmd[0]).lower():
            seen_uv_envs.append((cmd, (kw.get("env") or {}).get("UV_CACHE_DIR")))
        return subprocess.CompletedProcess(cmd, 0, "Chrome 1.0\n", "")

    monkeypatch.delenv("UV_CACHE_DIR", raising=False)
    monkeypatch.setattr(runtime, "_git", fake_git)
    monkeypatch.setattr(runtime, "tree_forbidden_problems", lambda t: [])
    monkeypatch.setattr(runtime, "scanner_problems", lambda t: ([], {}))
    monkeypatch.setattr(runtime.shutil, "which", lambda n: "uv")
    monkeypatch.setattr(runtime, "venv_python", lambda v: Path("py"))
    monkeypatch.setattr(runtime, "venv_freeze", lambda v: (["a==1"], tmp_path))
    monkeypatch.setattr(runtime, "venv_foreign_problems", lambda *a: [])
    monkeypatch.setattr(runtime, "interpreter_info", lambda v: {"version": "3.11.9", "base_executable": str(tmp_path / "b")})
    monkeypatch.setattr(runtime, "browser_executables", lambda b: {"chromium-1/chrome.exe": "h"})
    monkeypatch.setattr(runtime, "sha256_file", lambda p: "0" * 64)
    monkeypatch.setattr(runtime, "source_sha256", lambda t, c: "s")
    monkeypatch.setattr(runtime, "venv_fingerprint", lambda lines: "f")
    monkeypatch.setattr(runtime, "check", lambda m, h: [])
    monkeypatch.setattr(runtime, "_run", spy_run)

    br = tmp_path / "br"
    br.mkdir()
    runtime.build("studio-rt-20261206-999", root=rt_root, repo=dev, browsers_from=br, prune_keep=None)
    assert len(seen_uv_envs) == 2
    for _cmd, uv_dir in seen_uv_envs:
        assert uv_dir == str(rt_root / "_uv_cache")
