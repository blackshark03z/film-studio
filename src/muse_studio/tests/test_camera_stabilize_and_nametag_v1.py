"""Tests for camera_stabilize_v1, name_tag_text_only_v1, speed_factor, local voiceover_path, and S2-D8."""
from __future__ import annotations

import copy
import subprocess
import wave
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from muse_studio.core import still_continuity
from muse_studio.core.master_assembler import MasterAssembler
from muse_studio.core.screenplay_compiler import ScreenplayCompiler
from muse_studio.tests.test_wp_c_r_i_compiler import _bible as film_bible, _line


def _write_test_wav(path: Path, duration_s: float = 2.4, sr: int = 48000) -> Path:
    n = int(round(duration_s * sr))
    t = np.linspace(0.0, duration_s, n, endpoint=False)
    samples = (0.18 * np.sin(2.0 * np.pi * 220.0 * t) * 32767.0).astype(np.int16)
    stereo = np.column_stack([samples, samples]).ravel()
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(stereo.tobytes())
    return path


def _write_static_grid_mp4(path: Path, duration_s: float = 6.0, fps: int = 24) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"color=c=0x2a3340:s=1280x720:r={fps}:d={duration_s},drawgrid=w=80:h=80:t=2:c=white@0.85",
            "-f",
            "lavfi",
            "-i",
            f"anullsrc=r=48000:cl=stereo:d={duration_s}",
            "-shortest",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-crf",
            "16",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(path),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=True,
    )
    return path


def test_text_only_character_tag_png_has_transparent_bg_and_no_box(tmp_path: Path) -> None:
    box_png = tmp_path / "tag_box.png"
    txt_png = tmp_path / "tag_text_only.png"
    MasterAssembler.create_character_tag_png("Andre Quinn", "Farmer, Protagonist", box_png)
    MasterAssembler.create_character_tag_png("Andre Quinn", "Farmer, Protagonist", txt_png, text_only=True)

    with Image.open(box_png) as im_box, Image.open(txt_png) as im_txt:
        arr_box = np.array(im_box.convert("RGBA"))
        arr_txt = np.array(im_txt.convert("RGBA"))

    # Text-only tag is strictly shorter than the 2-line glassmorphism card (87px)
    assert arr_txt.shape[0] < arr_box.shape[0] - 15
    assert arr_box.shape[0] == 87

    # All perimeter border pixels of text-only PNG must be 100% transparent (alpha == 0)
    assert int(arr_txt[0, :, 3].max()) == 0
    assert int(arr_txt[-1, :, 3].max()) == 0
    assert int(arr_txt[:, 0, 3].max()) == 0
    assert int(arr_txt[:, -1, 3].max()) == 0
    # Interior has bright white opaque glyph pixels
    opaque_white = (arr_txt[:, :, 3] == 255) & (arr_txt[:, :, 0] > 240) & (arr_txt[:, :, 1] > 240)
    assert int(opaque_white.sum()) > 150


def test_compiler_camera_stabilize_suppresses_handheld_and_drift_jitter() -> None:
    b_off = film_bible()
    b_on = film_bible(camera_stabilize_v1=True)
    beats = [
        _line(beat_id="B1", present=("CHAR_ANDRE",), framing="Medium Shot"),
        _line(beat_id="B2", present=("CHAR_ANDRE",), framing="Wide Shot", dialogue="", action_summary="Andre walks."),
        {
            **_line(beat_id="B3", present=("CHAR_ANDRE",), framing="Wide Shot", dialogue=""),
            "action_summary": "Time-lapse clearing scrubland into rows.",
            "speed_factor": 2.02,
            "post_camera_motion": "push_in_slow",
            "voiceover_path": "D:/tmp/vo_b3.wav",
        },
        {
            **_line(beat_id="B4", present=("CHAR_ANDRE",), framing="Close-up", dialogue=""),
            "action_summary": "Climax opted-in zoom.",
            "post_camera_motion": "push_in_slow",
            "allow_post_zoom": True,
        },
    ]
    res_off = ScreenplayCompiler.compile_shots(b_off, copy.deepcopy(beats), strict_bible=False)
    res_on = ScreenplayCompiler.compile_shots(b_on, copy.deepcopy(beats), strict_bible=False)

    motions_off = [s["post_camera_motion"] for s in res_off["shots"]]
    motions_on = [s["post_camera_motion"] for s in res_on["shots"]]
    assert any(m in ("handheld_subtle", "drift_left", "drift_right") for m in motions_off)
    assert motions_on == ["static", "static", "static", "push_in"]
    assert res_on["shots"][2]["speed_factor"] == 2.02
    assert res_on["shots"][2]["voiceover_path"] == "D:/tmp/vo_b3.wav"
    assert res_on["shots"][3]["allow_post_zoom"] is True

    # Flag-OFF virtual camera still honors speed_factor on >=1.8s clips
    vf_off_sf = MasterAssembler._build_virtual_camera_vf(
        {"speed_factor": 2.0, "post_camera_motion": "drift_left"}, clip_dur=4.0, di_tail_vf="null", stabilize=False
    )
    assert vf_off_sf.startswith("setpts=PTS/2.0000,")


def test_still_continuity_props_looks_order_is_deterministic() -> None:
    bible = {
        "characters": [{"id": "CHAR_A", "name": "Arthur"}],
        "props_ledger": [
            {"id": "PROP_Z", "name": "Zinc Caliper", "description": "matte grey zinc caliper"},
            {"id": "PROP_A", "name": "Amber Vial", "description": "small amber glass vial"},
        ],
    }
    shot_1 = {"beat_id": "B01", "prop_states": {"PROP_Z": "on bench", "PROP_A": "beside lamp"}}
    shot_2 = {"beat_id": "B01", "prop_states": {"PROP_A": "beside lamp", "PROP_Z": "on bench"}}
    r1 = still_continuity.props(shot_1, bible)
    r2 = still_continuity.props(shot_2, bible)
    assert list(r1["looks"].keys()) == ["Amber Vial", "Zinc Caliper"]
    assert list(r2["looks"].keys()) == ["Amber Vial", "Zinc Caliper"]


def test_master_assembler_stabilized_zero_jitter_speed_factor_and_local_vo(tmp_path: Path) -> None:
    clip_a = _write_static_grid_mp4(tmp_path / "raw_s01.mp4", duration_s=4.5, fps=24)
    clip_b = _write_static_grid_mp4(tmp_path / "raw_s02.mp4", duration_s=8.0, fps=30)
    vo_wav = _write_test_wav(tmp_path / "vo_s02.wav", duration_s=2.6)

    story_bible = {
        "film_title": "Test Stabilize",
        "world_rules": {
            "camera_stabilize_v1": True,
            "name_tag_text_only_v1": True,
            "assemble_fast_v1": True,
        },
        "characters": [
            {"id": "CHAR_ARTHUR", "name": "Arthur Vance", "role": "Master Machinist"},
        ],
    }
    shots_manifest = {
        "shots": [
            {
                "shot_id": "S001",
                "chapter_id": "CH_01",
                "location": "LOC_SHOP",
                "primary_character_id": "CHAR_ARTHUR",
                "characters_present": ["CHAR_ARTHUR"],
                "framing": "Medium Shot",
                "post_camera_motion": "static",
                "allow_camera_motion": False,
                "audio_mode": "SILENT_ACTION",
                "blocking": {"marks": {"CHAR_ARTHUR": {"side": "right", "depth": "mid"}}},
            },
            {
                "shot_id": "S002",
                "chapter_id": "CH_01",
                "location": "LOC_SHOP",
                "primary_character_id": "CHAR_ARTHUR",
                "characters_present": ["CHAR_ARTHUR"],
                "framing": "Wide Shot",
                "post_camera_motion": "static",
                "allow_camera_motion": False,
                "speed_factor": 2.0,
                "audio_mode": "HYBRID_VO",
                "voiceover_text": "Over twenty years he turned raw brass stock into gauges.",
                "voiceover_path": str(vo_wav),
            },
            {
                "shot_id": "S003",
                "chapter_id": "CH_01",
                "location": "LOC_SHOP",
                "primary_character_id": "CHAR_ARTHUR",
                "characters_present": ["CHAR_ARTHUR"],
                "framing": "Medium Shot",
                "post_camera_motion": "static",
                "allow_camera_motion": False,
                "speed_factor": 4.0,
                "audio_mode": "SILENT_ACTION",
            },
        ]
    }
    out_mp4 = tmp_path / "MASTER_OUTPUT" / "master.mp4"
    rep = MasterAssembler.assemble_project(
        shots_manifest=shots_manifest,
        clip_paths_by_shot={"S001": clip_a, "S002": clip_b, "S003": clip_a},
        qc_reports={"S003": {"metrics": {"trim_window": {"trim_in_s": 0.0, "trim_out_s": 1.0, "drift_cap_s": 1.0}}}},
        output_mp4=out_mp4,
        story_bible=story_bible,
        with_titles=False,
        enable_film_grain=False,
    )
    assert rep["success"] is True
    assert Path(rep["master_lock"]).is_file()
    assert out_mp4.is_file()

    build_dir = tmp_path / "MASTER_OUTPUT" / "_build_master"
    # Check text-only tag PNG generated for CHAR_ARTHUR
    tag_png = build_dir / "tags" / "tag_CHAR_ARTHUR.png"
    assert tag_png.is_file()
    with Image.open(tag_png) as tim:
        t_arr = np.array(tim.convert("RGBA"))
    assert int(t_arr[0, 0, 3]) == 0

    # Check sped-up S002 duration (~4.0s instead of 8.0s) and S003 clamped to 0.5s without exceeding 1.0s source window
    norm_s002 = build_dir / "normalized_clips" / "norm_S002.mp4"
    dur_s002 = MasterAssembler._probe_duration(norm_s002)
    assert 3.85 <= dur_s002 <= 4.15
    norm_s003 = build_dir / "normalized_clips" / "norm_S003.mp4"
    dur_s003 = MasterAssembler._probe_duration(norm_s003)
    assert 0.45 <= dur_s003 <= 0.60

    # Check S001 static clip has ZERO frame-to-frame shake in top-left grid region (outside tag window/area)
    norm_s001 = build_dir / "normalized_clips" / "norm_S001.mp4"
    cap = cv2.VideoCapture(str(norm_s001))
    frames = []
    idx = 0
    while True:
        ok, fr = cap.read()
        if not ok:
            break
        # Sample frames 24..60 (t=1.0s..2.5s, well after fade-in) in top half y=40..440 (above y=800 tag)
        if 24 <= idx <= 60:
            frames.append(fr[40:440, 40:800].astype(np.float32))
        idx += 1
    cap.release()
    assert len(frames) >= 30
    diffs = [float(np.mean(np.abs(frames[i + 1] - frames[i]))) for i in range(len(frames) - 1)]
    assert max(diffs) < 0.25, f"Expected static grid with zero shake, got max frame diff {max(diffs)}"
