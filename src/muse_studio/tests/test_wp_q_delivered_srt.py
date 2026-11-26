"""WP-Q (C07): the delivered SRT comes from the edited timeline; the compile-time SRT (source times) is a preview."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

import muse_studio.cli as cli
from muse_studio.core import srt_export
from muse_studio.core.master_assembler import MasterAssembler

FFMPEG = shutil.which("ffmpeg")
SOURCE_SRT = "1\n00:10:00,000 --> 00:10:02,000\nWhere were you?\n\n2\n00:25:00,000 --> 00:25:02,000\nAt the barn.\n"
LINES = [("S1", 600.0, "Where were you?"), ("S2", 1500.0, "At the barn.")]   # minutes apart in the source


def _project(tmp_path: Path) -> Path:
    src = tmp_path / "farmer.srt"
    src.write_text(SOURCE_SRT, encoding="utf-8")
    proj = tmp_path / "proj_farmer"
    proj.mkdir()
    shots = [{"shot_id": sid, "source_start_s": at, "source_end_s": at + 2.0, "dialogue": text,
              "audio_mode": "NATIVE_DIALOGUE"} for sid, at, text in LINES]
    (proj / "shots_manifest.json").write_text(json.dumps({"shots": shots}), encoding="utf-8")
    bible = {"film_title": "Quiet Ground", "source_srt_path": str(src), "world_rules": {"audio_policy": "no music"}}
    (proj / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    return proj


def _cues(path: Path):
    def sec(h, m, s, ms):
        return int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000

    rows = re.findall(r"(\d+):(\d+):(\d+),(\d+) --> (\d+):(\d+):(\d+),(\d+)\n(.+)", path.read_text(encoding="utf-8"))
    return [(sec(*r[0:4]), sec(*r[4:8]), r[8]) for r in rows]


def _clip(path: Path) -> Path:
    subprocess.run([FFMPEG, "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=24:duration=3",
                    "-f", "lavfi", "-i", "sine=frequency=220:duration=3", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-shortest", str(path)], check=True)
    return path


@pytest.mark.skipif(FFMPEG is None, reason="ffmpeg not available")
def test_delivered_cue_sits_inside_its_speaking_shot(tmp_path):
    proj = _project(tmp_path)
    cli._export_srt_after_compile(proj)
    preview = proj / "final" / "proj_farmer_preview_adapted.srt"
    delivered = proj / "final" / "proj_farmer_adapted.srt"
    assert preview.is_file() and not delivered.exists()
    assert _cues(preview)[1][0] == 1500.0                                      # source timeline

    manifest = json.loads((proj / "shots_manifest.json").read_text(encoding="utf-8"))
    bible = json.loads((proj / "story_bible.json").read_text(encoding="utf-8"))
    clips = {sid: _clip(tmp_path / f"{sid}.mp4") for sid, _, _ in LINES}
    qc = {sid: {"metrics": {"trim_window": {"trim_in_s": 0.4, "trim_out_s": 2.4},
                            "dialogue_qc": {"words": [{"start": 0.8, "end": 1.4}, {"start": 1.4, "end": 1.9}]}}}
          for sid, _, _ in LINES}
    master = proj / "MASTER_OUTPUT" / "final_master_1080p.mp4"
    report = MasterAssembler.assemble_project(manifest, clips, master, story_bible=bible, qc_reports=qc,
                                              with_titles=False, export_stems=False, enable_film_grain=False)

    assert report["delivered_srt"] == str(delivered)
    assert delivered.read_text(encoding="utf-8").strip() == master.with_suffix(".srt").read_text(encoding="utf-8").strip()
    cues = _cues(delivered)
    assert [c[2] for c in cues] == [text for _, _, text in LINES]
    for (start, end, _), shot in zip(cues, report["shot_timeline"]):
        assert shot["start_s"] - 0.01 <= start < end <= shot["start_s"] + shot["duration_s"] + 0.05

    before = delivered.read_bytes()
    cli._export_srt_after_compile(proj)                                        # recompile after the cut
    assert delivered.read_bytes() == before


def _master_srt(proj: Path, name: str = "final_master_1080p") -> Path:
    out = proj / "MASTER_OUTPUT"
    out.mkdir(exist_ok=True)
    (out / f"{name}.srt").write_text("1\n00:00:00,500 --> 00:00:01,500\nCut line\n", encoding="utf-8")
    return out / f"{name}.mp4"


def test_only_the_projects_master_publishes(tmp_path):
    proj = _project(tmp_path)
    _master_srt(proj)
    assert srt_export.publish_delivered_srt(_master_srt(proj, "scene_sample")) is None
    assert srt_export.publish_delivered_srt(tmp_path / "elsewhere" / "cut_v2.mp4") is None
    assert not (proj / "final").exists()
    assert srt_export.publish_delivered_srt(_master_srt(proj)) == proj / "final" / "proj_farmer_adapted.srt"


def test_old_source_timed_file_under_the_delivered_name_is_removed(tmp_path):
    proj = _project(tmp_path)
    preview = srt_export.export_adapted_srt(proj, prefer="manifest")
    legacy = proj / "final" / "proj_farmer_adapted.srt"
    legacy.write_bytes(preview.read_bytes().replace(b"\n", b"\r\n"))           # what the old compile left behind
    srt_export.export_adapted_srt(proj, prefer="manifest")
    assert preview.is_file() and not legacy.exists()
    legacy.write_text("1\n00:00:00,500 --> 00:00:01,500\nCut line\n", encoding="utf-8")
    srt_export.export_adapted_srt(proj, prefer="manifest")
    assert legacy.is_file()                                                     # any other content is kept


def test_film_without_source_srt_publishes_nothing(tmp_path):
    proj = _project(tmp_path)
    (proj / "story_bible.json").write_text("{}", encoding="utf-8")
    assert srt_export.publish_delivered_srt(_master_srt(proj)) is None
    assert not (proj / "final").exists()


def test_master_without_cues_is_reported(tmp_path):
    proj = _project(tmp_path)
    master = _master_srt(proj)
    master.with_suffix(".srt").write_text("", encoding="utf-8")
    with pytest.raises(ValueError, match="no cues"):
        srt_export.publish_delivered_srt(master)
