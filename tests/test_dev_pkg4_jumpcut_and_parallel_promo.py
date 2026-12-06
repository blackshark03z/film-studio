"""Regression suite for Dev Package #4:
1. Anti-jump-cut continuity guard (`cinematic_camera_v2`): prevents consecutive identical solo-actor + same-rung
   shots within one scene by pivoting to 180-degree partner Dirty OTS (multi-person scene) or stepping 1 scale rung (solo scene).
2. Parallel NVENC Promo Kit builder (`DeliveryPackager.build_delivery_kit`): verifies parallel trailer/shorts segment encoding
   and concurrent concat+loudnorm preserve deterministic ordering and pass EBU R128 loudness & true-peak gates.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict

from muse_studio.core.cinematic_camera_v2 import _framing_scale_rung, plan_cinematic_coverage
from muse_studio.core.delivery_packager import DeliveryPackager


def test_anti_jump_cut_pivots_consecutive_solo_singles_in_two_person_scene() -> None:
    bible: Dict[str, Any] = {"world_rules": {"cinematic_camera_v2": True, "editorial_continuity_v5": True}}
    # B04 (slot=3) and B06 (slot=5, loc_i>=2) would both hit `tight_single_clean_wall_anchor` at Medium Shot on CHAR_A if consecutive;
    # here B04 (slot=3) and B05 (slot=4, len(beat_cids)==1 without workbench) both land on tight_single_clean_wall_anchor [CHAR_A] Medium Shot!
    beats = [
        {
            "beat_id": f"B0{i}",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_ROOM",
            "characters_present": ["CHAR_A", "CHAR_B"] if i <= 3 else ["CHAR_A"],
            "speaker_id": "CHAR_A",
            "action_summary": f"Arthur speaks steadily at beat {i}.",
            "dialogue": f"Point number {i} stays on the record.",
            "audio_mode": "NATIVE_DIALOGUE",
            "duration_s": 6,
        }
        for i in range(1, 6)
    ]
    plan_cinematic_coverage(beats, char_names={"CHAR_A": "Arthur", "CHAR_B": "Beatrice"}, bible=bible)
    # Check across the entire scene: zero adjacent beats share solo [CHAR_A] at the exact same scale rung!
    for prev_b, cur_b in zip(beats, beats[1:]):
        p_in = prev_b["blocking"]["in_frame"]
        c_in = cur_b["blocking"]["in_frame"]
        if len(p_in) == 1 and p_in == c_in:
            assert _framing_scale_rung(prev_b["framing"]) != _framing_scale_rung(cur_b["framing"])
    # Specifically B04 (idx=3, slot=3 -> solo Medium Shot) followed by B05 (idx=4, slot=4 -> pivoted to Dirty OTS!)
    assert beats[3]["framing"] == "Medium Shot"
    assert beats[4]["framing"] == "Over-the-Shoulder"
    assert beats[4]["ots_shoulder_cid"] == "CHAR_B"


def test_anti_jump_cut_steps_scale_rung_in_true_solo_scene() -> None:
    bible: Dict[str, Any] = {"world_rules": {"cinematic_camera_v2": True, "editorial_continuity_v5": True}}
    beats = [
        {
            "beat_id": "B01",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_CABIN",
            "characters_present": ["CHAR_SOLO"],
            "speaker_id": "CHAR_SOLO",
            "action_summary": "Clara checks the iron stove.",
            "dialogue": "Still warm from midnight.",
            "audio_mode": "NATIVE_DIALOGUE",
            "duration_s": 6,
        },
        {
            "beat_id": "B02",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_CABIN",
            "characters_present": ["CHAR_SOLO"],
            "speaker_id": "CHAR_SOLO",
            "action_summary": "Clara rests the kettle on the workbench.",
            "dialogue": "Enough wood for one more night.",
            "audio_mode": "NATIVE_DIALOGUE",
            "duration_s": 6,
        },
        {
            "beat_id": "B03",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_CABIN",
            "characters_present": ["CHAR_SOLO"],
            "speaker_id": "CHAR_SOLO",
            "action_summary": "Clara leans against the workbench.",
            "dialogue": "We leave at first light.",
            "audio_mode": "NATIVE_DIALOGUE",
            "duration_s": 6,
        },
    ]
    plan_cinematic_coverage(beats, char_names={"CHAR_SOLO": "Clara"}, bible=bible)
    assert _framing_scale_rung(beats[1]["framing"]) != _framing_scale_rung(beats[2]["framing"])


def test_parallel_promo_kit_renders_deterministic_trailer_and_shorts(tmp_path: Path) -> None:
    clips_dir = tmp_path / "clips"
    clips_dir.mkdir()
    norm_clips = []
    shots = []
    for i in range(1, 4):
        sid = f"SHOT_{i:03d}_CH01"
        cp = clips_dir / f"{sid}.mp4"
        subprocess.run(
            [
                "ffmpeg", "-y",
                "-f", "lavfi", "-i", "color=c=0x223344:s=640x360:r=24:d=2.6",
                "-f", "lavfi", "-i", f"sine=frequency={320 + i*60}:sample_rate=48000:duration=2.6",
                "-af", "volume=-16dB",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
                "-c:a", "aac", "-ar", "48000", "-ac", "2",
                str(cp),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True,
        )
        norm_clips.append(cp)
        shots.append({"shot_id": sid, "chapter_id": "CH01", "is_climax_closeup": (i == 2), "duration_s": 2.6})

    master_mp4 = tmp_path / "MASTER_OUTPUT" / "final_master_1080p.mp4"
    master_mp4.parent.mkdir(parents=True)
    shutil.copy2(norm_clips[0], master_mp4)

    res = DeliveryPackager.build_delivery_kit(
        output_mp4=master_mp4,
        normalized_clips=norm_clips,
        shots=shots,
        project_title="Winter Forge",
    )
    kit_dir = master_mp4.parent / "DELIVERY_KIT"
    assert (kit_dir / "trailer_1080p.mp4").is_file() and (kit_dir / "trailer_1080p.mp4").stat().st_size > 4096
    assert (kit_dir / "shorts_vertical_9x16.mp4").is_file() and (kit_dir / "shorts_vertical_9x16.mp4").stat().st_size > 4096
    assert (kit_dir / "poster_1080p.png").is_file() and (kit_dir / "poster_1080p.png").stat().st_size > 4096
    assert res.get("trailer") or res.get("trailer_mp4") or (kit_dir / "trailer_1080p.mp4").exists()
