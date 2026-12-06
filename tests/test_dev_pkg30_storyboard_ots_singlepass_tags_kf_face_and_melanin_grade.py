"""Regression suite for Dev Package #30:
1. `drama.storyboard.render_schematic_frame`:
   - Supports `OTS_LISTENER` foreground-shoulder edge rendering + `ELEVATED_MASTER` perspective framing + font LRU cache.
2. `drama.tag_layout`:
   - Single-forward `VideoCapture` pass in `_frames_at_sorted` / `auto_place` (1 open instead of 6 opens per tag).
   - Safe Windows file-handle closure before `png.unlink()` in `tag_preview_sheet`.
3. `muse_studio.core.kf_face_check`:
   - `ots_shoulder_cid == slead` recorded as `UNVERIFIED_BY_DESIGN` (`ots_foreground_back_of_shoulder`), and
     `dialogue_lip_mode == "elevated_spatial_geography"` treated as `advisory` (`not_required`).
4. `muse_studio.core.scene_grade`:
   - Deep-melanin low-key shadow skin tones (`RGB=(42, 26, 18)`, `Y≈29.9`) retain skin protection against cold/cyan
     grading while pure black and neutral grey remain excluded.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np
import pytest
from PIL import Image

from film_pipeline.drama import AxisBook, CharacterIntro, CoveragePlanner, IdentityTag, SceneTiming, parse_fountain, render_schematic_frame
from film_pipeline.drama import storyboard as sb
from film_pipeline.drama import tag_layout as tl
from muse_studio.core import kf_face_check as kfc
from muse_studio.core import scene_grade as sg


def test_storyboard_renders_ots_listener_and_elevated_master_with_cached_font(tmp_path: Path) -> None:
    fountain = (
        "INT. SHOP - NIGHT\n\n"
        "MARCUS\nWe finish this weld tonight.\n\n"
        "ELENA\nShow me the test coupon.\n\n"
        "MARCUS\nRight here on the bench.\n\n"
        "ELENA\nLet us etch it now.\n"
    )
    script = parse_fountain(fountain)
    scene = script.scenes[0]
    book = AxisBook.for_pair(scene.scene_id, "MARCUS", "ELENA")
    unit = CoveragePlanner(SceneTiming(elevated_master=True, listener_ots_relief=True)).plan(scene, book)
    coverages = {s.coverage for s in unit.shots}
    assert "ELEVATED_MASTER" in coverages or "OTS_LISTENER" in coverages

    sb._font.cache_clear()
    for idx, sh in enumerate(unit.shots):
        out = render_schematic_frame(unit, sh, tmp_path / f"board_{idx}.png")
        assert out.is_file() and Image.open(out).size == (1280, 720)
    assert sb._font.cache_info().hits >= 2


def test_tag_layout_single_forward_decode_and_windows_safe_preview_sheet(tmp_path: Path) -> None:
    clip = tmp_path / "tag_clip.mp4"
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    writer = cv2.VideoWriter(str(clip), fourcc, 24.0, (320, 180))
    for i in range(48):
        frm = np.full((180, 320, 3), 40 + i, dtype=np.uint8)
        writer.write(frm)
    writer.release()

    real_vc = cv2.VideoCapture
    opens = {"n": 0}

    def _counting_vc(*args, **kwargs):
        opens["n"] += 1
        return real_vc(*args, **kwargs)

    from film_pipeline.drama.autoqc import frame_at

    with patch.object(cv2, "VideoCapture", side_effect=_counting_vc):
        frames = tl._frames_at_sorted(clip, [0.2, 0.5, 1.0, 1.4, 1.8], frame_at)
    assert len(frames) == 5 and all(f is not None for f in frames)
    assert opens["n"] == 1  # single VideoCapture open for all 5 timestamps!

    # Windows-safe preview sheet (no WinError 32 on png.unlink):
    tag = IdentityTag(character="MARCUS", generation_id="G1", start_s=0.2, end_s=1.6, anchor_x=0.5, anchor_y=0.2)
    intro = CharacterIntro(character="MARCUS", label="MARCUS", relation="night cook")
    sheet = tl.tag_preview_sheet([tag], [intro], {"G1": clip}, tmp_path / "preview.jpg")
    assert sheet.is_file()
    assert not list(tmp_path.glob(".tag_preview_*.png"))


def test_kf_face_check_exempts_dirty_ots_foreground_and_advises_elevated_geography(tmp_path: Path) -> None:
    kf_img = tmp_path / "kf.png"
    Image.new("RGB", (320, 180), (40, 40, 40)).save(kf_img)
    bible = {"characters": [{"id": "CHAR_MARCUS", "name": "Marcus"}, {"id": "CHAR_ELENA", "name": "Elena"}]}
    shots = [
        {
            "shot_id": "S_OTS",
            "beat_id": "B1",
            "characters_present": ["CHAR_MARCUS"],
            "primary_character_id": "CHAR_MARCUS",
            "ots_shoulder_cid": "CHAR_MARCUS",
            "first_frame_path": str(kf_img),
        },
        {
            "shot_id": "S_ELEV",
            "beat_id": "B2",
            "characters_present": ["CHAR_MARCUS"],
            "primary_character_id": "CHAR_MARCUS",
            "dialogue_lip_mode": "elevated_spatial_geography",
            "lip_visibility": "distant_wide",
            "first_frame_path": str(kf_img),
        },
    ]
    findings, summary = kfc.check_shots(
        shots,
        bible,
        tmp_path,
        faces_fn=lambda _p: [],  # tiny/distant figure -> 0 detected faces
        refs_fn=lambda d: {k: [[1.0, 0.0, 0.0]] for k in d},
    )
    assert findings == []
    assert "S_OTS" in summary["unverified_by_design"]
    assert "S_ELEV" in summary["not_required"]


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg required")
def test_scene_grade_protects_deep_melanin_shadow_skin_while_grading_neutral_wall(tmp_path: Path) -> None:
    # Left half: deep melanin skin in low-key shadow RGB=(42, 26, 18) -> Y≈29.9
    # Right half: neutral dark slate wall RGB=(30, 30, 30) -> Cr=128 (must take the cold blue look!)
    arr = np.zeros((120, 240, 3), dtype=np.uint8)
    arr[:, :120] = (42, 26, 18)
    arr[:, 120:] = (30, 30, 30)
    src_png = tmp_path / "src.png"
    out_png = tmp_path / "out.png"
    Image.fromarray(arr, mode="RGB").save(src_png)

    look = sg.look_for("cold")
    assert look is not None
    vf = sg.skin_protected_tail(["format=yuv420p"], look, ["format=rgb24"])
    subprocess.run(
        ["ffmpeg", "-y", "-i", str(src_png), "-filter_complex", vf, "-frames:v", "1", str(out_png)],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    graded = np.asarray(Image.open(out_png).convert("RGB"), dtype=np.float32)
    skin_patch = graded[30:90, 30:90].mean(axis=(0, 1))
    wall_patch = graded[30:90, 150:210].mean(axis=(0, 1))

    # Skin patch keeps warm R > B dominance (protected from cyan/blue push):
    assert skin_patch[0] > skin_patch[2] + 12.0
    assert abs(skin_patch[2] - 18.0) < 4.5
    # Neutral wall patch receives the cold blue shadow push (B > R):
    assert wall_patch[2] > wall_patch[0] + 5.0
