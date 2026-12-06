"""Unit tests for `tools/cinema_reference_analyzer.py`."""
from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import List

import cv2
import numpy as np


def _load_analyzer():
    p = Path(__file__).resolve().parents[1] / "tools" / "cinema_reference_analyzer.py"
    spec = importlib.util.spec_from_file_location("cinema_reference_analyzer", p)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _textured_room(h: int = 270, w: int = 480, *, seed: int = 7, warm: bool = False) -> np.ndarray:
    rng = np.random.default_rng(seed)
    base = np.full((h, w, 3), (42, 58, 76) if warm else (78, 60, 40), dtype=np.uint8)
    for _ in range(45):
        x0 = int(rng.integers(10, w - 40))
        y0 = int(rng.integers(10, int(h * 0.78) - 30))
        cw = int(rng.integers(14, 38))
        ch = int(rng.integers(14, 38))
        col = tuple(int(v) for v in rng.integers(85, 205, size=3))
        cv2.rectangle(base, (x0, y0), (x0 + cw, y0 + ch), col, -1)
    return base


def test_cut_detection_flash_suppression_and_subtitle_immunity(tmp_path: Path) -> None:
    mod = _load_analyzer()
    shot_a_base = _textured_room(seed=11, warm=False)
    shot_b_base = _textured_room(seed=99, warm=True)

    frames: List[np.ndarray] = []
    # Shot A: 6 frames (3.0s at dt=0.5s), with burned-in subtitle appearing at frame 2 and single-frame flash at frame 4
    for i in range(6):
        frm = shot_a_base.copy()
        if i >= 2:
            cv2.rectangle(frm, (120, 232), (360, 254), (10, 10, 10), -1)
            cv2.putText(frm, "Chung ta phai giu vi tri!", (130, 249), cv2.FONT_HERSHEY_SIMPLEX, 0.52, (250, 250, 250), 2)
        if i == 4:
            # Single-frame gunshot/lightning flash should be suppressed as a false cut
            frm = np.clip(frm.astype(np.int16) + 145, 0, 255).astype(np.uint8)
        frames.append(frm)

    # Shot B: 6 frames with smooth camera pan_right (background shifts left)
    big_b = _textured_room(270, 620, seed=42, warm=True)
    for i in range(6):
        shift = i * 8
        frm = big_b[:, shift : shift + 480].copy()
        frames.append(frm)

    sheet_out = tmp_path / "sheet.png"
    rep = mod.analyze_frame_sequence(
        frames,
        dt_s=0.5,
        sequence_id="test_seq",
        episode="ep01",
        start_time_s=120.0,
        contact_sheet_out=sheet_out,
    )
    assert rep["shot_count"] == 2
    assert rep["cut_count"] == 1
    assert rep["shots"][0]["start_frame"] == 0
    assert rep["shots"][0]["end_frame"] == 5
    assert rep["shots"][1]["start_frame"] == 6
    assert rep["shots"][0]["motion"]["camera_move"] == "lock_off"
    assert rep["shots"][1]["motion"]["camera_move"] == "pan_right"
    assert rep["speech_frame_ratio"] > 0.20
    assert sheet_out.exists()

    sheet_img = cv2.imread(str(sheet_out))
    assert sheet_img is not None
    assert max(sheet_img.shape[:2]) <= 1280


def test_grid_slice_and_corpus_aggregation() -> None:
    mod = _load_analyzer()
    f1 = _textured_room(180, 320, seed=1, warm=False)
    f2 = _textured_room(180, 320, seed=2, warm=True)
    grid = np.vstack([np.hstack([f1, f1]), np.hstack([f2, f2])])
    sliced = mod.slice_grid_image(grid, cols=2, rows=2, count=4)
    assert len(sliced) == 4
    rep = mod.analyze_frame_sequence(sliced, dt_s=0.75, sequence_id="grid_seq", episode="ep03")
    assert rep["shot_count"] == 2
    agg = mod.aggregate_corpus_reports([rep])
    assert agg["episode_count"] == 1
    assert agg["total_shots"] == 2
    assert agg["global"]["asl_mean_s"] == 1.5
