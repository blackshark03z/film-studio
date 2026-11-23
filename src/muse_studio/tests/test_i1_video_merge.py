"""Hardened VideoProcessor.merge_project_videos: quoting, atomic output, self-overwrite refusal, copy->reencode fallback."""
import subprocess
from pathlib import Path

import pytest

from core import video_processor
from core.video_processor import VideoProcessor

REAL_RUN = subprocess.run


def _clip(path: Path, text: str = "A") -> Path:
    assert VideoProcessor.create_synthetic_test_clip(path, duration_s=1.0, text=text)
    return path


def _leftovers(directory: Path):
    return [p.name for p in directory.iterdir() if p.name.endswith(".concat.txt") or ".tmp" in p.name]


@pytest.fixture
def clips(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    return [_clip(src / "a.mp4", "A"), _clip(src / "b.mp4", "B")]


def test_concat_quote_escapes_single_quote(tmp_path):
    p = tmp_path / "it's here" / "c.mp4"
    p.parent.mkdir()
    p.write_bytes(b"x")
    line = VideoProcessor._concat_quote(p)
    resolved = str(p.resolve()).replace("\\", "/")
    assert line == "file '" + resolved.replace("'", "'\\''") + "'"
    assert "\\'" in line and "\\" not in line.replace("'\\''", "")


def test_clip_in_directory_with_quote_merges(tmp_path):
    d = tmp_path / "dir's"
    d.mkdir()
    a, b = _clip(d / "a.mp4", "A"), _clip(d / "b.mp4", "B")
    out = tmp_path / "out" / "merged.mp4"
    res = VideoProcessor.merge_project_videos([a, b], out)
    assert res["success"] is True, res
    assert res["mode"] == "reencode_x264"
    assert res["clips_count"] == 2
    assert res["total_duration"] > 1.5
    assert res["size_bytes"] == out.stat().st_size
    assert _leftovers(out.parent) == []


def test_stream_copy_success_mode(clips, tmp_path):
    out = tmp_path / "copy.mp4"
    res = VideoProcessor.merge_project_videos(clips, out, reencode=False)
    assert res["success"] is True, res
    assert res["mode"] == "stream_copy"
    assert VideoProcessor.get_video_info(out)["valid"] is True
    assert _leftovers(tmp_path) == []


def test_copy_failure_falls_back_to_reencode(clips, tmp_path, monkeypatch):
    calls = []

    def fake_run(cmd, *a, **k):
        calls.append(cmd)
        if "-c" in cmd and cmd[cmd.index("-c") + 1] == "copy" and "concat" in cmd:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="copy failed")
        return REAL_RUN(cmd, *a, **k)

    monkeypatch.setattr(video_processor.subprocess, "run", fake_run)
    out = tmp_path / "fb.mp4"
    res = VideoProcessor.merge_project_videos(clips, out, reencode=False)
    assert res["success"] is True, res
    assert res["mode"] == "reencode_x264"
    assert any("libx264" in c for c in calls)
    assert out.exists()
    assert _leftovers(tmp_path) == []


def test_reencode_true_runs_only_reencode(clips, tmp_path, monkeypatch):
    calls = []

    def fake_run(cmd, *a, **k):
        calls.append(cmd)
        return REAL_RUN(cmd, *a, **k)

    monkeypatch.setattr(video_processor.subprocess, "run", fake_run)
    res = VideoProcessor.merge_project_videos(clips, tmp_path / "re.mp4", reencode=True)
    assert res["success"] is True, res
    merge_calls = [c for c in calls if c and c[0] == "ffmpeg" and "concat" in c]
    assert len(merge_calls) == 1 and "libx264" in merge_calls[0]
    assert "+faststart" in merge_calls[0]


@pytest.mark.parametrize("reencode", [True, False])
def test_failure_keeps_existing_output_and_cleans_up(clips, tmp_path, monkeypatch, reencode):
    out = tmp_path / "keep.mp4"
    out.write_bytes(b"precious existing bytes")
    before = out.read_bytes()

    def fake_run(cmd, *a, **k):
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="x" * 2000 + "LASTERR")

    monkeypatch.setattr(video_processor.subprocess, "run", fake_run)
    res = VideoProcessor.merge_project_videos(clips, out, reencode=reencode)
    assert res["success"] is False
    assert res["error"].endswith("LASTERR") and len(res["error"]) <= 1200
    assert out.read_bytes() == before
    assert _leftovers(tmp_path) == []


def test_zero_exit_but_no_output_is_failure(clips, tmp_path, monkeypatch):
    out = tmp_path / "keep2.mp4"
    out.write_bytes(b"old")

    def fake_run(cmd, *a, **k):
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(video_processor.subprocess, "run", fake_run)
    res = VideoProcessor.merge_project_videos(clips, out, reencode=False)
    assert res["success"] is False
    assert out.read_bytes() == b"old"
    assert _leftovers(tmp_path) == []


def test_output_equal_to_input_is_refused(clips, monkeypatch):
    target = clips[0]
    before = target.read_bytes()

    def boom(*a, **k):
        raise AssertionError("ffmpeg must not run")

    monkeypatch.setattr(video_processor.subprocess, "run", boom)
    res = VideoProcessor.merge_project_videos(clips, target)
    assert res["success"] is False
    assert target.read_bytes() == before
    assert _leftovers(target.parent) == []
