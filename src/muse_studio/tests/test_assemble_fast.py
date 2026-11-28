"""assemble_fast_v1 (speed WP S1): flag OFF is byte-identical to the pre-flag assembler; flag ON keeps the master's
length, streams and loudness, caches normalised clips by content, and probes exposure before the one encode.

Synthetic clips only: no project state, no provider, no browser.
Regenerate the OFF golden (only from the pre-flag code, i.e. when the OFF path is meant to change):
    MUSE_ASSEMBLE_GOLDEN_REGEN=1 pytest src/muse_studio/tests/test_assemble_fast.py -k golden
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

import pytest

from muse_studio.core import exposure as ex
from muse_studio.core.delivery_packager import DeliveryPackager
from muse_studio.core.master_assembler import MasterAssembler

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
GOLDEN = Path(__file__).parent / "fixtures" / "assemble_fast_off_golden.json"


def _clip(path: Path, rgb_hex: str, secs: int = 3, freq: int = 440) -> Path:
    subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
         "-f", "lavfi", "-i", f"color=c=0x{rgb_hex}:s=320x180:r=24:d={secs}",
         "-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=48000:duration={secs}",
         "-pix_fmt", "yuv420p", "-c:v", "libx264", "-c:a", "aac", "-shortest", str(path)],
        check=True,
    )
    return path


def _project(tmp: Path):
    src = tmp / "src"
    src.mkdir(parents=True, exist_ok=True)
    clips = {
        "N1": _clip(src / "dark.mp4", "2a2a2a", secs=4, freq=330),      # below the night floor: relifted
        "D1": _clip(src / "bright.mp4", "a0a0a0", secs=3, freq=550),    # above its floor: untouched
        "N2": _clip(src / "vdark.mp4", "101010", secs=3, freq=440),     # lift cap: stays dark (warning)
    }
    shots = [
        {"shot_id": "N1", "chapter_id": "CH01", "location": "LOC_A", "lighting_mood": "night barn",
         "audio_mode": "NATIVE_DIALOGUE"},
        {"shot_id": "D1", "chapter_id": "CH01", "location": "LOC_A", "lighting_mood": "flat overcast morning",
         "audio_mode": "NATIVE_DIALOGUE"},
        {"shot_id": "N2", "chapter_id": "CH01", "location": "LOC_A", "lighting_mood": "dusk",
         "audio_mode": "NATIVE_DIALOGUE"},
    ]
    return {"shots": shots}, clips


def _assemble(tmp: Path, out_dir: Path, fast: bool):
    manifest, clips = _project(tmp)
    bible = {"film_title": "Golden Barn", "world_rules": {"assemble_fast_v1": True} if fast else {}}
    return MasterAssembler.assemble_project(
        shots_manifest=manifest, clip_paths_by_shot=clips, output_mp4=out_dir / "m.mp4", story_bible=bible,
        enable_film_grain=True, export_stems=True,
    )


def _sha(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def _record(tmp: Path):
    """Records every ffmpeg/ffprobe command line, with run-specific paths replaced by placeholders."""
    calls = []
    real_run, real_co = subprocess.run, subprocess.check_output
    tmp_s = [str(tmp), str(tmp).replace("\\", "/")]
    td = re.compile(re.escape(tempfile.gettempdir()) + r"[\\/]tmp[A-Za-z0-9_]+", re.IGNORECASE)

    def norm(cmd):
        out = []
        for a in cmd:
            s = str(a)
            for t in tmp_s:
                s = s.replace(t, "<T>")
            out.append(td.sub("<TD>", s).replace("\\", "/"))
        return " ".join(out)

    def run(cmd, *a, **k):
        calls.append(norm(cmd))
        return real_run(cmd, *a, **k)

    def check_output(cmd, *a, **k):
        calls.append(norm(cmd))
        return real_co(cmd, *a, **k)

    subprocess.run, subprocess.check_output = run, check_output
    return calls


def _child_assemble(tmp: Path, out_dir: Path, fast: bool) -> dict:
    """Runs one assemble in a child interpreter (subprocess recording stays out of the pytest process)."""
    env = {**os.environ, "PYTHONHASHSEED": "0"}
    subprocess.run(
        [sys.executable, str(Path(__file__)), str(tmp), str(out_dir), "1" if fast else "0"],
        env=env, check=True, capture_output=True,
    )
    return json.loads((out_dir / "child.json").read_text(encoding="utf-8"))


def _ffmpeg_version() -> str:
    return subprocess.run(["ffmpeg", "-version"], capture_output=True, text=True).stdout.splitlines()[0]


# ---------- invariant 1: flag OFF == pre-flag assembler (commands + output bytes) ----------

@needs_ffmpeg
def test_flag_off_matches_golden_commands_and_bytes(tmp_path: Path):
    out_dir = tmp_path / "out"
    child = _child_assemble(tmp_path, out_dir, fast=False)
    assert "assemble_fast" not in child["report"]
    # The M&E/mix bus graph (amix over looped inputs) is not bit-deterministic in ffmpeg itself, even run to run on
    # the pre-flag code, so the master/M&E bytes cannot be compared. Identical command lines + identical bytes of every
    # deterministic output (normalised clips = the master's video, dialogue stem, subtitles) is the golden.
    outputs = {name: _sha(out_dir / name) for name in ("m.srt", "m.dialogue_stem.wav", "m.dialogue_stem.m4a")}
    outputs.update({
        p.name: _sha(p) for p in sorted((out_dir / "_build_m" / "normalized_clips").glob("norm_*.mp4"))
    })
    got = {"ffmpeg": _ffmpeg_version(), "commands": sorted(Counter(child["calls"]).items()), "outputs": outputs}
    if os.environ.get("MUSE_ASSEMBLE_GOLDEN_REGEN") == "1":
        GOLDEN.write_text(json.dumps(got, indent=1), encoding="utf-8")
        pytest.skip("golden regenerated")
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    if golden["ffmpeg"] != got["ffmpeg"]:
        pytest.skip(f"golden recorded with {golden['ffmpeg']!r}, this machine has {got['ffmpeg']!r}")
    assert [list(c) for c in got["commands"]] == golden["commands"]
    assert got["outputs"] == golden["outputs"]


if __name__ == "__main__":   # child mode for _child_assemble
    _tmp, _out, _fast = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3] == "1"
    _calls = _record(_tmp)
    _rep = _assemble(_tmp, _out, fast=_fast)
    (_out / "child.json").write_text(json.dumps({"calls": _calls, "report": _rep}, default=str), encoding="utf-8")
