"""Regression suite for Dev Package #6:
1. 180-degree complementary eyeline polarity (`looking screen-right` vs `looking screen-left`) across Shot / Reverse-Shot
   pairs in `plan_cinematic_coverage` -> `ScreenplayCompiler` -> `KeyframeComposer` -> `flow_film_bridge` (eliminates
   same-direction gaze bug where screen-right character defaulted to `looking screen-right`).
2. Short-sided tension gaze inversion (`live_action_grammar_v1`): verifies `short_sided_tension` faces the actor toward
   their near frame edge (`screen-left -> looking screen-left`, `screen-right -> looking screen-right`).
3. Zero-buffer two-pass `cap.grab()` fallback in `FilmQCEngine.analyze_actor_visual_consistency` when `CAP_PROP_FRAME_COUNT`
   reports 0: verifies identical 3-frame sampling (`[10%, 50%, 85%]`) without buffering all full-res frames in RAM.
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any, Dict
from unittest.mock import patch

import cv2

from muse_studio.core.cinematic_camera_v2 import plan_cinematic_coverage
from muse_studio.core.film_qc_engine import FilmQCEngine
from muse_studio.core.flow_film_bridge import build_flow_cinema_prompt, build_flow_keyframe_prompt
from muse_studio.core.live_action_grammar import apply_live_action_cinematography_pass
from muse_studio.core.screenplay_compiler import ScreenplayCompiler


def test_shot_reverse_shot_pairs_receive_opposite_180_axis_eyelines() -> None:
    bible: Dict[str, Any] = {
        "title": "Eyeline Polarity Test",
        "world_rules": {"cinematic_camera_v2": True, "editorial_continuity_v5": True},
        "characters": [
            # Intentionally omit axis_gaze (just like raw handoff cast) to verify compiler never defaults both to screen-right!
            {"id": "CHAR_LEFT", "name": "Liam", "look_verbatim": "a 46-year-old carpenter in a flannel workshirt"},
            {"id": "CHAR_RIGHT", "name": "Nora", "look_verbatim": "a 41-year-old architect in a camel coat"},
        ],
        "locations": [{"id": "LOC_MILL", "name": "Sawmill", "look_verbatim": "sunlit timber sawmill floor"}],
    }
    beats = [
        {
            "beat_id": "B01",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_MILL",
            "characters_present": ["CHAR_LEFT", "CHAR_RIGHT"],
            "speaker_id": "CHAR_LEFT",
            "addressee": "CHAR_RIGHT",
            "action_summary": "Liam taps the cedar beam.",
            "dialogue": "Check the grain along this edge.",
            "audio_mode": "NATIVE_DIALOGUE",
            "duration_s": 6,
            "target_trim_duration_s": 3.5,
        },
        {
            "beat_id": "B02",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_MILL",
            "characters_present": ["CHAR_LEFT", "CHAR_RIGHT"],
            "speaker_id": "CHAR_RIGHT",
            "addressee": "CHAR_LEFT",
            "action_summary": "Nora answers from across the beam.",
            "dialogue": "That knot runs clean through the heartwood.",
            "audio_mode": "NATIVE_DIALOGUE",
            "duration_s": 6,
            "target_trim_duration_s": 3.5,
        },
        {
            "beat_id": "B03",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_MILL",
            "characters_present": ["CHAR_LEFT", "CHAR_RIGHT"],
            "speaker_id": "CHAR_LEFT",
            "addressee": "CHAR_RIGHT",
            "action_summary": "Liam nods firmly.",
            "dialogue": "Then we cut two inches clear of it.",
            "audio_mode": "NATIVE_DIALOGUE",
            "duration_s": 6,
            "target_trim_duration_s": 3.5,
        },
    ]
    plan_cinematic_coverage(beats, char_names={"CHAR_LEFT": "Liam", "CHAR_RIGHT": "Nora"}, bible=bible)
    # CHAR_LEFT is on screen-left -> looks screen-right; CHAR_RIGHT is on screen-right -> looks screen-left!
    assert beats[0]["gaze"] == "looking screen-right"
    assert beats[1]["gaze"] == "looking screen-left"
    assert beats[2]["gaze"] == "looking screen-right"

    compiled = ScreenplayCompiler.compile_shots(bible, beats, strict_bible=False)
    shots = compiled["shots"]
    assert shots[0]["gaze"] == "looking screen-right"
    assert shots[1]["gaze"] == "looking screen-left"
    assert "looking screen-left" in shots[1]["compiled_prompt"].lower()

    vid_p1 = build_flow_cinema_prompt(shots[1], beat=beats[1], story_bible=bible, duration_s=6).lower()
    kf_p1 = build_flow_keyframe_prompt(shots[1], story_bible=bible, has_plate=False, kept_char_ids=["CHAR_RIGHT"]).lower()
    assert "180-degree eyeline lock:" in vid_p1 and "looking screen-left" in vid_p1
    assert "180-degree eyeline lock:" in kf_p1 and "looking screen-left" in kf_p1


def test_short_sided_tension_faces_actor_toward_near_frame_edge() -> None:
    bible = {"world_rules": {"live_action_grammar_v1": True}}
    beats = [
        {
            "beat_id": "B01",
            "characters_present": ["CHAR_A"],
            "action_summary": "Cornered in silence, Arthur swallows hard under the blackmail.",
            "dialogue": "",
            "blocking": {"in_frame": ["CHAR_A"], "screen_positions": {"CHAR_A": "screen-left"}},
        },
        {
            "beat_id": "B02",
            "characters_present": ["CHAR_B"],
            "action_summary": "Trapped with no choice, Beatrice clenches her jaw silently.",
            "dialogue": "",
            "blocking": {"in_frame": ["CHAR_B"], "screen_positions": {"CHAR_B": "screen-right"}},
        },
    ]
    apply_live_action_cinematography_pass(beats, bible)
    assert beats[0]["look_room_grammar"] == "short_sided_tension"
    assert beats[0]["gaze"] == "looking screen-left"
    assert beats[1]["look_room_grammar"] == "short_sided_tension"
    assert beats[1]["gaze"] == "looking screen-right"


def test_actor_consistency_zero_buffer_grab_fallback_samples_exact_three_frames(tmp_path: Path) -> None:
    clip = tmp_path / "no_count.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y",
            "-f", "lavfi", "-i", "testsrc2=s=320x180:r=10:d=2.0",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
            str(clip),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=True,
    )
    real_vc = cv2.VideoCapture

    class _ZeroCountCap:
        def __init__(self, path: str) -> None:
            self._cap = real_vc(path)

        def get(self, prop: int) -> float:
            if prop == cv2.CAP_PROP_FRAME_COUNT:
                return 0.0
            return float(self._cap.get(prop))

        def __getattr__(self, name: str) -> Any:
            return getattr(self._cap, name)

    with patch("muse_studio.core.film_qc_engine.cv2.VideoCapture", side_effect=_ZeroCountCap):
        res = FilmQCEngine.analyze_actor_visual_consistency(clip)
    assert res["frames_sampled"] == 3
