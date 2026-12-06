"""Dev Package #12 tests:
1. `DeliveryPackager.choose_vertical_crop_cx` prevents the wide two-shot midpoint bug (`0.25` + `0.75`
   averaging onto `0.50` empty wall) by locking onto the speaking/primary actor's face (or largest face),
   keeps tight multi-face centroids (`span <= 0.24`), and uses `blocking.screen_positions` fallback (`0.35`/`0.65`).
2. `DeliveryPackager.build_delivery_kit` stratifies 4 dramatic narrative-arc highlights across quarters on
   multi-scene feature films (`> 4` shots), penalizing faceless prop inserts and sorting trailer clips chronologically,
   while memoizing `_probe_video_info` per file path.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from muse_studio.core.delivery_packager import DeliveryPackager


needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")


def test_choose_vertical_crop_cx_locks_onto_speaker_in_wide_two_shot_instead_of_empty_wall():
    # Two actors at x=0.22 and x=0.78 on 1920px canvas -> old mean was 0.50 (empty wall between both!)
    boxes = [
        {"x_norm": 0.17, "w_norm": 0.10, "h_norm": 0.16},  # cx = 0.22 (screen-left)
        {"x_norm": 0.73, "w_norm": 0.10, "h_norm": 0.16},  # cx = 0.78 (screen-right)
    ]
    meta_right_spk = {
        "speaker_id": "CHAR_B",
        "blocking": {"screen_positions": {"CHAR_A": "screen-left", "CHAR_B": "screen-right"}},
    }
    cx_right = DeliveryPackager.choose_vertical_crop_cx(boxes, shot_meta=meta_right_spk, ref_width=1920)
    assert cx_right == pytest.approx(0.78, abs=0.02)

    meta_left_spk = {
        "speaker_id": "CHAR_A",
        "blocking": {"screen_positions": {"CHAR_A": "screen-left", "CHAR_B": "screen-right"}},
    }
    cx_left = DeliveryPackager.choose_vertical_crop_cx(boxes, shot_meta=meta_left_spk, ref_width=1920)
    assert cx_left == pytest.approx(0.22, abs=0.02)

    # Tight pair within 0.24 span -> keeps centroid so both faces remain in 9:16 frame
    tight_boxes = [
        {"x_norm": 0.36, "w_norm": 0.08, "h_norm": 0.14},  # cx = 0.40
        {"x_norm": 0.52, "w_norm": 0.08, "h_norm": 0.14},  # cx = 0.56 (span = 0.16 <= 0.24)
    ]
    cx_tight = DeliveryPackager.choose_vertical_crop_cx(tight_boxes, shot_meta={}, ref_width=1920)
    assert cx_tight == pytest.approx(0.48, abs=0.02)

    # Fallback when Haar finds 0 faces (hat / profile / low-key): honors blocking.screen_positions!
    assert DeliveryPackager.choose_vertical_crop_cx([], shot_meta=meta_left_spk) == pytest.approx(0.35)
    assert DeliveryPackager.choose_vertical_crop_cx([], shot_meta=meta_right_spk) == pytest.approx(0.65)


@needs_ffmpeg
def test_delivery_kit_stratifies_four_narrative_quarters_and_memoizes_probe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    master = tmp_path / "MASTER_OUTPUT" / "final_master_1080p.mp4"
    master.parent.mkdir(parents=True)
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-threads",
            "2",
            "-f",
            "lavfi",
            "-i",
            "color=c=0x304050:s=640x360:r=24:d=24.0",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=24.0",
            "-af",
            "volume=-16dB",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-ar",
            "48000",
            "-ac",
            "2",
            str(master),
        ],
        check=True,
    )

    shots = []
    timeline = {}
    for idx in range(12):
        sid = f"S{idx+1:02d}"
        is_insert = idx in (0, 3, 6)
        shots.append(
            {
                "shot_id": sid,
                "framing": "Static Prop Insert" if is_insert else "Medium Shot",
                "shot_craft": "macro_prop_insert" if is_insert else "deep_focus_z_staging",
                "characters_present": [] if is_insert else ["CHAR_A"],
                "dialogue": "" if is_insert else f"Line {idx+1}",
                "is_scene_turn": idx == 5,
                "is_climax_closeup": idx == 10,
                "dramatic_intensity": 4.5 if idx in (2, 5, 8, 10) else 2.0,
            }
        )
        timeline[sid] = {"start_s": idx * 2.0, "duration_s": 2.0}

    probe_calls = {"count": 0}
    orig_probe = DeliveryPackager._probe_video_info

    def _counted_probe(p: Path):
        probe_calls["count"] += 1
        return orig_probe(p)

    monkeypatch.setattr(DeliveryPackager, "_probe_video_info", staticmethod(_counted_probe))

    kit = DeliveryPackager.build_delivery_kit(
        output_mp4=master,
        normalized_clips=[],
        shots=shots,
        project_title="Winter Forge",
        master_timeline=timeline,
    )
    # 1 highlight from each narrative quarter [0..2], [3..5], [6..8], [9..11], in chronological order, skipping inserts!
    assert kit["conformed_shots"] == ["S03", "S06", "S09", "S11"]
    assert probe_calls["count"] == 1
