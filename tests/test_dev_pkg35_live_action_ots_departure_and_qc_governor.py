"""Regression suite for Dev Package #35:
1. `live_action_grammar.apply_live_action_cinematography_pass`:
   - Exterior scenes never receive `"crossing the room threshold"`, `"ongoing room task"`, or `"within the room architecture"`;
     they emit outdoor approach/task/terrain motivation while interior scenes keep room motivation.
   - Scene-ending beats whose cast relocates to a different location in the next scene (or contain explicit departure
     verbs) receive `scene_exit_motivate` and `continuity_link_out` bridging the transition.
   - `ots_listener_reaction` relief beats populate structured Dirty OTS blocking (`blocking.tier == 'ots'`,
     `in_frame == [listener, speaker]`, `z_depth[speaker] == 'fore'`, `z_depth[listener] == 'mid'`, and
     `foreground_element`) so `design_exempt`, `kf_check`, and `preprod_axis` agree without false face-QC failures.
2. `film_qc_engine._run_qc_subprocess` & `analyze_actor_visual_consistency`:
   - Uses `BelowNormal` subprocess kwargs when `subprocess.run` is stdlib, while staying transparent to monkeypatched
     `subprocess.run` fakes.
   - Uses sequential `grab()`/`retrieve()` instead of random GOP `cap.set(CAP_PROP_POS_FRAMES, ...)` seeks on standard
     clips (`<=720` frames), avoiding decoder buffer spikes.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any
import subprocess

import cv2
import numpy as np

from muse_studio.core import film_qc_engine as FQE
from muse_studio.core.live_action_grammar import FLAG, apply_live_action_cinematography_pass
from studio_face import design_exempt as DE


def test_live_action_grammar_exterior_motivation_departure_bridge_and_structured_ots() -> None:
    bible = {
        "world_rules": {FLAG: True},
        "locations": [
            {"id": "LOC_PORCH", "name": "Front Porch", "look_verbatim": "Windy cedar front porch and gravel yard."},
            {"id": "LOC_DINER", "name": "Copper Pine Diner", "look_verbatim": "Warm indoor diner with Formica counter."},
        ],
    }
    chars = [
        {"id": "CHAR_WANDA", "name": "Wanda Pruitt"},
        {"id": "CHAR_CRAIG", "name": "Craig Donovan"},
    ]
    char_names = {"CHAR_WANDA": "Wanda", "CHAR_CRAIG": "Craig"}

    beats = [
        # Scene 1 exterior (5 consecutive on-lip dialogue turns -> triggers relief #0 ots_listener_reaction at beat 4,
        # and beat 4 is also the last beat of S01 before relocating to LOC_DINER in S02!):
        {
            "shot_id": "S01_B1",
            "scene_id": "S01",
            "location": "LOC_PORCH",
            "characters_present": ["CHAR_CRAIG", "CHAR_WANDA"],
            "speaker_id": "CHAR_CRAIG",
            "addressee": "CHAR_WANDA",
            "dialogue": "Open up, it is twenty below out here.",
            "action_summary": "Craig approaches up the snowy porch steps.",
        },
        {
            "shot_id": "S01_B2",
            "scene_id": "S01",
            "location": "LOC_PORCH",
            "characters_present": ["CHAR_CRAIG", "CHAR_WANDA"],
            "speaker_id": "CHAR_WANDA",
            "addressee": "CHAR_CRAIG",
            "dialogue": "Lower your voice first.",
            "action_summary": "Wanda stands firm on the porch.",
        },
        {
            "shot_id": "S01_B3",
            "scene_id": "S01",
            "location": "LOC_PORCH",
            "characters_present": ["CHAR_CRAIG", "CHAR_WANDA"],
            "speaker_id": "CHAR_CRAIG",
            "addressee": "CHAR_WANDA",
            "dialogue": "My truck box popped open.",
            "action_summary": "Craig gestures toward the lot.",
        },
        {
            "shot_id": "S01_B4",
            "scene_id": "S01",
            "location": "LOC_PORCH",
            "characters_present": ["CHAR_CRAIG", "CHAR_WANDA"],
            "speaker_id": "CHAR_WANDA",
            "addressee": "CHAR_CRAIG",
            "dialogue": "Nobody marches in shouting.",
            "action_summary": "Wanda answers steadily.",
        },
        # Scene 2 interior (another 4 on-lip turns -> triggers relief #1 elevated_spatial_geography):
        {
            "shot_id": "S02_B1",
            "scene_id": "S02",
            "location": "LOC_DINER",
            "characters_present": ["CHAR_WANDA", "CHAR_CRAIG"],
            "speaker_id": "CHAR_WANDA",
            "addressee": "CHAR_CRAIG",
            "dialogue": "Sit at the counter if you want coffee.",
            "action_summary": "Wanda pours hot coffee behind the counter.",
        },
    ]

    apply_live_action_cinematography_pass(beats, bible, char_names=char_names)

    # 1) Exterior scene entry uses outdoor path, never room threshold:
    assert "outdoor path" in beats[0]["scene_entry_motivate"]
    assert "room threshold" not in beats[0]["scene_entry_motivate"]

    # 2) Beat 4 (4th consecutive on-lip turn) upgraded to structured Dirty OTS listener reaction:
    b4 = beats[3]
    assert b4["shot_craft"] == "ots_listener_reaction"
    assert b4["ots_shoulder_cid"] == "CHAR_WANDA"
    assert b4["on_camera_listener"] == "CHAR_CRAIG"
    assert b4["blocking"]["tier"] == "ots"
    assert b4["blocking"]["in_frame"] == ["CHAR_CRAIG", "CHAR_WANDA"]
    assert b4["blocking"]["z_depth"] == {"CHAR_CRAIG": "mid", "CHAR_WANDA": "fore"}
    assert "foreground shoulder of Wanda" in b4["foreground_element"]
    # Verify design_exempt immediately recognises Wanda as unverified_by_design:
    assert "CHAR_WANDA" in DE.unverified_by_design(b4, chars)

    # 3) Beat 4 is the last beat of S01 before cast relocates to LOC_DINER -> departure bridge populated:
    assert "outdoor departure path" in b4["scene_exit_motivate"]
    assert b4["continuity_link_out"] == "departure_bridge_to_loc_diner"

    # 4) Interior scene entry preserves room wording:
    assert "ongoing room task" in beats[4]["scene_entry_motivate"]


def test_qc_actor_visual_consistency_uses_sequential_grab_without_random_seek(tmp_path: Path, monkeypatch) -> None:
    clip = tmp_path / "sample.mp4"
    writer = cv2.VideoWriter(str(clip), cv2.VideoWriter_fourcc(*"mp4v"), 24.0, (160, 90))
    for i in range(24):
        frm = np.full((90, 160, 3), 40 + i * 3, dtype=np.uint8)
        writer.write(frm)
    writer.release()

    monkeypatch.delenv("STUDIO_SEQ_DECODE_V1", raising=False)
    real_vc = cv2.VideoCapture
    set_calls: list[tuple[int, float]] = []

    class TrackingCap:
        def __init__(self, path: str) -> None:
            self._cap = real_vc(path)

        def get(self, prop: int) -> float:
            return self._cap.get(prop)

        def grab(self) -> bool:
            return self._cap.grab()

        def retrieve(self):
            return self._cap.retrieve()

        def set(self, prop: int, val: float) -> bool:
            set_calls.append((prop, val))
            return self._cap.set(prop, val)

        def read(self):
            return self._cap.read()

        def release(self) -> None:
            self._cap.release()

    monkeypatch.setattr(cv2, "VideoCapture", TrackingCap)
    res = FQE.FilmQCEngine.analyze_actor_visual_consistency(clip)
    assert res["frames_sampled"] == 3
    assert set_calls == [], f"Expected zero random GOP seeks, got {set_calls}"


def test_run_qc_subprocess_stays_transparent_to_monkeypatched_subprocess_run(monkeypatch) -> None:
    seen: list[dict[str, Any]] = []

    def fake_run(cmd, *, capture_output=False, text=False, check=False):
        seen.append({"cmd": cmd, "capture_output": capture_output})
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    cp = FQE._run_qc_subprocess(["ffmpeg", "-version"], capture_output=True, text=True)
    assert cp.returncode == 0
    assert len(seen) == 1
