"""OTIO export sidecar tests (`world_rules.otio_export_v1`, Pack A)."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from muse_studio.core import otio_export
from muse_studio.core.master_assembler import MasterAssembler

FFMPEG = shutil.which("ffmpeg")


def _clip(path: Path, duration_s: float = 2.0, freq: int = 220) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            FFMPEG, "-y", "-loglevel", "error",
            "-f", "lavfi", "-i", f"testsrc2=size=320x180:rate=24:duration={duration_s:.2f}",
            "-f", "lavfi", "-i", f"sine=frequency={freq}:duration={duration_s:.2f}",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-ar", "48000", "-ac", "2", "-shortest", str(path),
        ],
        check=True,
    )
    return path


def _sample_manifest_and_bible(flag: object = True):
    bible = {
        "film_title": "Quiet Ground",
        "world_rules": {"audio_policy": "no music", **({"otio_export_v1": flag} if flag is not None else {})},
        "locations": [{"id": "LOC_YARD", "name": "Front Yard"}, {"id": "LOC_BARN", "name": "Old Barn"}],
    }
    manifest = {
        "shots": [
            {
                "shot_id": "SH01", "chapter_id": "CH01", "location": "LOC_YARD",
                "speaker": "Asha", "dialogue": "Hold on.", "audio_mode": "NATIVE_DIALOGUE",
                "transition_out": "dissolve",
            },
            {
                "shot_id": "SH02", "chapter_id": "CH01", "location": "LOC_YARD",
                "speaker": "Bo", "dialogue": "Right here.", "audio_mode": "NATIVE_DIALOGUE",
            },
            {
                "shot_id": "SH03", "chapter_id": "CH02", "location": "LOC_BARN",
                "speaker": "Asha", "dialogue": "We leave at dawn.", "audio_mode": "NATIVE_DIALOGUE",
            },
        ]
    }
    return bible, manifest


def test_otio_flag_strict_json_true_only():
    assert otio_export.enabled(None) is False
    assert otio_export.enabled({}) is False
    assert otio_export.enabled({"world_rules": {}}) is False
    assert otio_export.enabled({"world_rules": {"otio_export_v1": False}}) is False
    assert otio_export.enabled({"world_rules": {"otio_export_v1": "true"}}) is False
    assert otio_export.enabled({"world_rules": {"otio_export_v1": 1}}) is False
    assert otio_export.enabled({"world_rules": {"otio_export_v1": True}}) is True


def test_otio_unit_schema_durations_dissolve_stems_and_markers(tmp_path: Path):
    norm_a = tmp_path / "norm_SH01.mp4"
    norm_b = tmp_path / "norm_SH02.mp4"
    norm_c = tmp_path / "norm_SH03.mp4"
    master = tmp_path / "final_master_1080p.mp4"
    dlg = tmp_path / "final_master_1080p.dialogue_stem.m4a"
    me = tmp_path / "final_master_1080p.me_stem.m4a"
    for p in (norm_a, norm_b, norm_c, master, dlg, me):
        p.write_bytes(b"stub")

    timeline_items = [
        {"path": norm_a, "dur": 2.5, "ov_in": 0.0},
        {"path": norm_b, "dur": 3.0, "ov_in": 0.5},
        {"path": norm_c, "dur": 2.0, "ov_in": 0.0},
    ]
    # master_dur = (2.5 - 0.5) + 3.0 + 2.0 = 7.0s
    otio_path = otio_export.export_otio_timeline(
        output_mp4=master,
        timeline_items=timeline_items,
        master_dur_s=7.0,
        fps=24.0,
        project_title="Quiet Ground",
        chapter_spans=[
            {"chapter_id": "CH01", "start_s": 0.0, "end_s": 5.0, "title": "CH01: Front Yard"},
            {"chapter_id": "CH02", "start_s": 5.0, "end_s": 7.0, "title": "CH02: Old Barn"},
        ],
        shot_timeline=[
            {"shot_id": "SH01", "norm_clip": str(norm_a)},
            {"shot_id": "SH02", "norm_clip": str(norm_b)},
            {"shot_id": "SH03", "norm_clip": str(norm_c)},
        ],
        dialogue_stem_path=dlg,
        me_stem_path=me,
    )
    assert otio_path == master.with_suffix(".otio")
    doc = json.loads(otio_path.read_text(encoding="utf-8"))

    assert doc["OTIO_SCHEMA"] == "Timeline.1"
    assert doc["global_start_time"]["OTIO_SCHEMA"] == "RationalTime.1"
    assert doc["global_start_time"]["rate"] == 24.0
    assert doc["tracks"]["OTIO_SCHEMA"] == "Stack.1"

    tracks = doc["tracks"]["children"]
    assert [t["name"] for t in tracks] == ["V1", "A1", "A2", "A3"]
    assert [t["kind"] for t in tracks] == ["Video", "Audio", "Audio", "Audio"]
    assert all(t["OTIO_SCHEMA"] == "Track.1" for t in tracks)
    # the master mix already holds dialogue + M&E: the stems import muted so the timeline does not play them twice
    assert [t["enabled"] for t in tracks] == [True, True, False, False]

    v1 = tracks[0]
    v1_clips = [c for c in v1["children"] if c["OTIO_SCHEMA"] == "Clip.2"]
    v1_transitions = [c for c in v1["children"] if c["OTIO_SCHEMA"] == "Transition.1"]
    assert len(v1_clips) == len(timeline_items) == 3
    assert [c["name"] for c in v1_clips] == ["SH01", "SH02", "SH03"]
    assert len(v1_transitions) == 1
    # Dissolve in on timeline_items[1] (SH02) becomes a Transition.1 right after SH01 (outgoing transition)
    assert v1["children"][0]["OTIO_SCHEMA"] == "Clip.2"
    assert v1["children"][1]["OTIO_SCHEMA"] == "Transition.1"
    assert v1["children"][2]["OTIO_SCHEMA"] == "Clip.2"
    tr = v1_transitions[0]
    assert tr["in_offset"]["OTIO_SCHEMA"] == "RationalTime.1"
    assert tr["out_offset"]["OTIO_SCHEMA"] == "RationalTime.1"
    assert tr["in_offset"]["value"] + tr["out_offset"]["value"] == 12.0
    # Handle & trim-in/trim-out contract: SH01 leaves out_offset (6f) tail handle; SH02 starts at in_offset (6f) head handle.
    sh01_sr = v1_clips[0]["source_range"]
    sh01_av = v1_clips[0]["media_references"]["DEFAULT_MEDIA"]["available_range"]["duration"]["value"]
    sh02_sr = v1_clips[1]["source_range"]
    sh02_av = v1_clips[1]["media_references"]["DEFAULT_MEDIA"]["available_range"]["duration"]["value"]
    assert sh01_sr["start_time"]["value"] == 0.0
    assert sh01_sr["duration"]["value"] + tr["out_offset"]["value"] == sh01_av == 60.0
    assert sh02_sr["start_time"]["value"] == tr["in_offset"]["value"] == 6.0
    assert sh02_sr["start_time"]["value"] + sh02_sr["duration"]["value"] == sh02_av == 72.0

    for clip, item in zip(v1_clips, timeline_items):
        ref = clip["media_references"]["DEFAULT_MEDIA"]
        assert ref["OTIO_SCHEMA"] == "ExternalReference.1"
        assert ref["target_url"] == item["path"].resolve().as_uri()
        assert clip["source_range"]["OTIO_SCHEMA"] == "TimeRange.1"

    total_v1_frames = sum(c["source_range"]["duration"]["value"] for c in v1_clips)
    assert abs(total_v1_frames - 7.0 * 24.0) <= 1.0

    assert len(v1["markers"]) == 2
    assert all(m["OTIO_SCHEMA"] == "Marker.2" for m in v1["markers"])
    assert [m["name"] for m in v1["markers"]] == ["CH01: Front Yard", "CH02: Old Barn"]
    assert v1["markers"][0]["marked_range"]["OTIO_SCHEMA"] == "TimeRange.1"


def test_otio_omits_a2_a3_when_stems_absent(tmp_path: Path):
    norm_a = tmp_path / "norm_SH01.mp4"
    master = tmp_path / "final.mp4"
    norm_a.write_bytes(b"stub")
    master.write_bytes(b"stub")
    otio_path = otio_export.export_otio_timeline(
        output_mp4=master,
        timeline_items=[{"path": norm_a, "dur": 2.0, "ov_in": 0.0}],
        master_dur_s=2.0,
        fps=24.0,
    )
    doc = json.loads(otio_path.read_text(encoding="utf-8"))
    assert [t["name"] for t in doc["tracks"]["children"]] == ["V1", "A1"]


@pytest.mark.skipif(FFMPEG is None, reason="ffmpeg not available")
def test_assemble_project_otio_flag_off_vs_on_byte_identical(tmp_path: Path):
    c1 = _clip(tmp_path / "c1.mp4", duration_s=2.2, freq=220)
    c2 = _clip(tmp_path / "c2.mp4", duration_s=2.2, freq=330)
    c3 = _clip(tmp_path / "c3.mp4", duration_s=2.0, freq=440)
    clips = {"SH01": c1, "SH02": c2, "SH03": c3}
    qc = {
        sid: {"metrics": {"trim_window": {"trim_in_s": 0.0, "trim_out_s": 2.0}}}
        for sid in ("SH01", "SH02", "SH03")
    }

    # Baseline: flag absent
    bible_none, manifest = _sample_manifest_and_bible(flag=None)
    out_none = tmp_path / "run_none" / "master.mp4"
    rep_none = MasterAssembler.assemble_project(
        manifest, clips, out_none, story_bible=bible_none, qc_reports=qc,
        work_dir=tmp_path / "run_none" / "work", export_stems=True, enable_film_grain=False,
    )
    assert "otio" not in rep_none
    assert not out_none.with_suffix(".otio").exists()

    # Flag explicitly False: report keys and sidecars match baseline byte-identically
    bible_off, _ = _sample_manifest_and_bible(flag=False)
    out_off = tmp_path / "run_off" / "master.mp4"
    rep_off = MasterAssembler.assemble_project(
        manifest, clips, out_off, story_bible=bible_off, qc_reports=qc,
        work_dir=tmp_path / "run_off" / "work", export_stems=True, enable_film_grain=False,
    )
    assert "otio" not in rep_off
    assert not out_off.with_suffix(".otio").exists()
    assert set(rep_off.keys()) == set(rep_none.keys())
    for ext in (".srt", ".chapters.txt", ".i18n_template.json"):
        assert out_off.with_suffix(ext).read_bytes() == out_none.with_suffix(ext).read_bytes()

    # Flag ON (JSON true): writes <master>.otio, adds report["otio"], existing SRT/chapters unchanged
    bible_on, _ = _sample_manifest_and_bible(flag=True)
    out_on = tmp_path / "run_on" / "master.mp4"
    rep_on = MasterAssembler.assemble_project(
        manifest, clips, out_on, story_bible=bible_on, qc_reports=qc,
        work_dir=tmp_path / "run_on" / "work", export_stems=True, enable_film_grain=False,
    )
    otio_path = out_on.with_suffix(".otio")
    assert rep_on["otio"] == str(otio_path)
    assert otio_path.is_file()
    for ext in (".srt", ".chapters.txt", ".i18n_template.json"):
        assert out_on.with_suffix(ext).read_bytes() == out_off.with_suffix(ext).read_bytes()

    doc = json.loads(otio_path.read_text(encoding="utf-8"))
    tracks = doc["tracks"]["children"]
    assert [t["name"] for t in tracks] == ["V1", "A1", "A2", "A3"]
    v1_clips = [c for c in tracks[0]["children"] if c["OTIO_SCHEMA"] == "Clip.2"]
    v1_trs = [c for c in tracks[0]["children"] if c["OTIO_SCHEMA"] == "Transition.1"]
    assert [c["name"] for c in v1_clips] == ["SH01", "SH02", "SH03"]
    assert len(v1_trs) == 1
    assert tracks[0]["children"][1]["OTIO_SCHEMA"] == "Transition.1"
    fps = doc["metadata"]["fps"]
    assert fps == pytest.approx(24.0)
    total_frames = sum(c["source_range"]["duration"]["value"] for c in v1_clips)
    assert abs(total_frames - rep_on["duration_s"] * fps) <= 1.0


def test_otio_round_trip_with_opentimelineio_if_installed(tmp_path: Path):
    otio = pytest.importorskip("opentimelineio")
    norm_a = tmp_path / "norm_a.mp4"
    master = tmp_path / "master.mp4"
    norm_a.write_bytes(b"stub")
    master.write_bytes(b"stub")
    p = otio_export.export_otio_timeline(
        output_mp4=master,
        timeline_items=[{"path": norm_a, "dur": 2.0, "ov_in": 0.0}],
        master_dur_s=2.0,
        fps=24.0,
        chapter_spans=[{"chapter_id": "CH01", "start_s": 0.0, "end_s": 2.0, "title": "CH01"}],
    )
    tl = otio.adapters.read_from_file(str(p))
    assert isinstance(tl, otio.schema.Timeline)
    assert len(tl.tracks) == 2


def _track_frames(track: dict) -> float:
    return sum(
        c["source_range"]["duration"]["value"]
        for c in track["children"]
        if c["OTIO_SCHEMA"] in ("Clip.2", "Gap.1")
    )


def test_otio_20_clips_04s_dissolve_24fps_v1_equals_a1_and_no_source_overrun(tmp_path: Path):
    """REVIEW_r1 Medium 1: 20 clips x 1.0s with 0.4s dissolve at 24fps -> 12.4s = 298 frames on both V1 and A1."""
    master = tmp_path / "master.mp4"
    master.write_bytes(b"stub")
    items = []
    for i in range(20):
        p = tmp_path / f"norm_{i:02d}.mp4"
        p.write_bytes(b"stub")
        items.append({"path": p, "dur": 1.0, "ov_in": 0.4 if i > 0 else 0.0})

    # True duration = 20 * 1.0 - 19 * 0.4 = 12.4 s -> round(12.4 * 24) = 298 frames.
    doc = otio_export.build_otio_timeline(
        output_mp4=master,
        timeline_items=items,
        master_dur_s=12.4,
        fps=24.0,
    )
    tracks = {t["name"]: t for t in doc["tracks"]["children"]}
    v1, a1 = tracks["V1"], tracks["A1"]
    assert _track_frames(v1) == _track_frames(a1) == 298.0

    v1_clips = [c for c in v1["children"] if c["OTIO_SCHEMA"] == "Clip.2"]
    v1_gaps = [c for c in v1["children"] if c["OTIO_SCHEMA"] == "Gap.1"]
    v1_trs = [c for c in v1["children"] if c["OTIO_SCHEMA"] == "Transition.1"]
    assert len(v1_clips) == 20
    assert len(v1_trs) == 19
    assert len(v1_gaps) == 0

    for idx, clip in enumerate(v1_clips):
        avail = clip["media_references"]["DEFAULT_MEDIA"]["available_range"]["duration"]["value"]
        st = clip["source_range"]["start_time"]["value"]
        dur = clip["source_range"]["duration"]["value"]
        assert avail == 24.0
        assert st >= 0.0
        assert st + dur <= avail
        if idx > 0:
            tr_in = v1_trs[idx - 1]["in_offset"]["value"]
            assert st >= tr_in
        if idx < 19:
            tr_out = v1_trs[idx]["out_offset"]["value"]
            assert st + dur + tr_out <= avail


def test_otio_pads_with_gap_instead_of_extending_clip_past_source(tmp_path: Path):
    """REVIEW_r1 Medium 2: when master_dur_s exceeds clip sources, pad V1 with Gap.1 rather than inflating Clip.2."""
    norm_a = tmp_path / "norm_a.mp4"
    norm_b = tmp_path / "norm_b.mp4"
    master = tmp_path / "master.mp4"
    for p in (norm_a, norm_b, master):
        p.write_bytes(b"stub")

    # Clips total 4.0s (96 frames), while encoded master is 4.125s (99 frames).
    doc = otio_export.build_otio_timeline(
        output_mp4=master,
        timeline_items=[
            {"path": norm_a, "dur": 2.0, "ov_in": 0.0},
            {"path": norm_b, "dur": 2.0, "ov_in": 0.0},
        ],
        master_dur_s=4.125,
        fps=24.0,
    )
    tracks = {t["name"]: t for t in doc["tracks"]["children"]}
    v1, a1 = tracks["V1"], tracks["A1"]
    assert _track_frames(v1) == _track_frames(a1) == 99.0

    v1_clips = [c for c in v1["children"] if c["OTIO_SCHEMA"] == "Clip.2"]
    v1_gaps = [c for c in v1["children"] if c["OTIO_SCHEMA"] == "Gap.1"]
    assert len(v1_clips) == 2
    for clip in v1_clips:
        avail = clip["media_references"]["DEFAULT_MEDIA"]["available_range"]["duration"]["value"]
        st = clip["source_range"]["start_time"]["value"]
        dur = clip["source_range"]["duration"]["value"]
        assert avail == 48.0
        assert st == 0.0 and dur == 48.0
    assert len(v1_gaps) == 1
    assert v1_gaps[0]["source_range"]["duration"]["value"] == 3.0
