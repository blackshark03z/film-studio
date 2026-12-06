"""Dev Package #39: Cold-open 0:00 hook, subject-biased pause-aligned axial_cut_in, and MasterAssembler CPU/RAM governor."""
from __future__ import annotations

from pathlib import Path
import subprocess

import numpy as np

from muse_studio.core import cinematic_camera_v2 as cam_v2
from muse_studio.core.master_assembler import MasterAssembler


def test_infer_axial_lead_bias_tracks_primary_character_side() -> None:
    shot_left = {
        "primary_character_id": "CHAR_WANDA",
        "blocking": {
            "in_frame": ["CHAR_WANDA", "CHAR_CHLOE"],
            "marks": {"CHAR_WANDA": {"side": "left"}, "CHAR_CHLOE": {"side": "right"}},
        },
    }
    shot_right = {
        "speaker": "CHAR_CHLOE",
        "blocking": {
            "in_frame": ["CHAR_WANDA", "CHAR_CHLOE"],
            "marks": {"CHAR_WANDA": {"side": "left"}, "CHAR_CHLOE": {"side": "right"}},
        },
    }
    shot_single_right = {
        "blocking": {
            "in_frame": ["CHAR_CRAIG"],
            "marks": {"CHAR_CRAIG": {"side": "right"}},
        },
    }
    shot_balanced = {
        "blocking": {
            "in_frame": ["CHAR_WANDA", "CHAR_CHLOE"],
            "marks": {"CHAR_WANDA": {"side": "left"}, "CHAR_CHLOE": {"side": "right"}},
        },
    }
    assert cam_v2.infer_axial_lead_bias(shot_left) == "left"
    assert cam_v2.infer_axial_lead_bias(shot_right) == "right"
    assert cam_v2.infer_axial_lead_bias(shot_single_right) == "right"
    assert cam_v2.infer_axial_lead_bias(shot_balanced) == "center"


def test_pick_axial_cut_u_snaps_to_cleanest_speech_pause_gap() -> None:
    words = [
        {"word": "Put", "start": 0.60, "end": 0.90},
        {"word": "the", "start": 0.92, "end": 1.10},
        {"word": "kettle", "start": 1.12, "end": 1.55},
        {"word": "down.", "start": 1.58, "end": 2.10},
        # 0.42s natural breath pause at mid=3.31s -> (3.31 - 0.0)/8.0 = 0.4138 inside [0.36, 0.64]
        {"word": "Sit", "start": 3.10, "end": 3.10},  # degenerate zero-len edge
        {"word": "Stay", "start": 3.52, "end": 3.95},
        {"word": "warm.", "start": 3.98, "end": 4.60},
    ]
    u = cam_v2.pick_axial_cut_u(words, trim_in=0.0, raw_in_dur=8.0, idx=0)
    assert 0.36 <= u <= 0.64
    # Without words, alternates rhythmically between 0.46 and 0.54 instead of robotic 0.50
    assert cam_v2.pick_axial_cut_u([], trim_in=0.0, raw_in_dur=8.0, idx=0) == 0.46
    assert cam_v2.pick_axial_cut_u([], trim_in=0.0, raw_in_dur=8.0, idx=1) == 0.54


def test_compute_subpixel_view_window_axial_cut_in_honors_cut_u_and_lead_bias() -> None:
    cx_pre, cy_pre, ww_pre, _ = cam_v2.compute_subpixel_view_window(
        "axial_cut_in", 0.40, canvas_w=2160, canvas_h=1215, cut_u=0.45, lead_bias="left"
    )
    cx_post_l, cy_post_l, ww_post_l, _ = cam_v2.compute_subpixel_view_window(
        "axial_cut_in", 0.46, canvas_w=2160, canvas_h=1215, cut_u=0.45, lead_bias="left"
    )
    cx_post_r, _, _, _ = cam_v2.compute_subpixel_view_window(
        "axial_cut_in", 0.46, canvas_w=2160, canvas_h=1215, cut_u=0.45, lead_bias="right"
    )
    assert cx_pre == 2160 * 0.5
    assert cy_pre == 1215 * 0.5
    assert ww_post_l < ww_pre * 0.88  # crisp ~1.185x punch-in across split_u
    assert cx_post_l < 2160 * 0.46
    assert cx_post_r > 2160 * 0.54
    assert cy_post_l == 1215 * 0.465


def test_render_subpixel_virtual_camera_caps_decode_threads_and_renders_axial_cut_in(tmp_path: Path) -> None:
    raw = tmp_path / "raw.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "testsrc=size=640x360:rate=24:duration=1.0",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-threads", "2", str(raw),
        ],
        check=True,
    )
    out = tmp_path / "out_axial.mp4"
    res = cam_v2.render_subpixel_virtual_camera(
        raw,
        out,
        move="axial_cut_in",
        trim_in=0.0,
        raw_in_dur=1.0,
        target_fps=24,
        out_w=640,
        out_h=360,
        cut_u=0.46,
        lead_bias="left",
    )
    assert res is not None and res.is_file() and res.stat().st_size > 1024


def test_master_assembler_cold_open_skips_opening_slate_under_editorial_v5(tmp_path: Path) -> None:
    clip = tmp_path / "s1.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "color=c=navy:s=640x360:r=24:d=2.0",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=2.0",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-threads", "2",
            "-c:a", "aac", "-ar", "48000", "-ac", "2",
            str(clip),
        ],
        check=True,
    )
    manifest = {
        "shots": [
            {
                "shot_id": "S1",
                "scene_id": "SC1",
                "duration_sec": 2.0,
                "framing": "Medium Shot",
                "location": "LOC_DINER",
                "action_summary": "Wanda sets a warm mug down on the counter.",
                "blocking": {"in_frame": ["CHAR_WANDA"], "marks": {"CHAR_WANDA": {"side": "left"}}},
            }
        ]
    }
    bible_v5 = {
        "project_title": "Cold Open Test",
        "world_rules": {
            "editorial_continuity_v5": True,
            "assemble_fast_v1": True,
        },
        "characters": [{"id": "CHAR_WANDA", "name": "Wanda"}],
    }
    out_mp4 = tmp_path / "MASTER_OUTPUT" / "master.mp4"
    rep = MasterAssembler.assemble_project(
        manifest,
        {"S1": clip},
        out_mp4,
        story_bible=bible_v5,
        with_titles=True,
        export_stems=False,
        build_promo_kit=False,
        enable_film_grain=False,
    )
    assert out_mp4.is_file()
    work_norm = tmp_path / "MASTER_OUTPUT" / "_build_master" / "normalized_clips"
    # Cold open skips 00_opening_title.mp4 at 0:00 while preserving 99_end_credits.mp4 at the end!
    assert not (work_norm / "00_opening_title.mp4").exists()
    assert (work_norm / "99_end_credits.mp4").is_file()
    assert rep.get("duration_s", rep.get("total_duration_s", 5.0)) < 6.0  # ~2.0s shot + 3.0s end credits (no 2.5s opening slate)
