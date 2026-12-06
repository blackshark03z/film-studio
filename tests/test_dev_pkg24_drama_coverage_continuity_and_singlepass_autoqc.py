"""Dev Package #24:
1. Shared/Flow `film_pipeline.drama.coverage` + `prompt`: opt-in `ELEVATED_MASTER` (high-angle spatial geography)
   and `OTS_LISTENER` (Dirty OTS over speaker's blurred shoulder onto silent listener reaction) with explicit
   off-lip dialogue prompt phrasing in both `start_frame` and `full` styles while keeping default golden hashes 100% unchanged.
2. `film_pipeline.drama.continuity`: `ContinuityState.entry_motion` models physical threshold arrival motivation
   while omitting empty `entry_motion` in serialized dicts for golden compatibility.
3. `film_pipeline.drama.autoqc`: single forward `cap.grab()` pass in `sample_frames` (eliminating `N` H.264 GOP rewinds)
   and shared single-decode + single-`detect_faces` pass across `identity_report` + `shot_scale_report` inside `run_autoqc`.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

from film_pipeline.drama import autoqc as q
from film_pipeline.drama.axis import AxisBook
from film_pipeline.drama.continuity import ContinuityState
from film_pipeline.drama.coverage import CoveragePlanner, SceneTiming
from film_pipeline.drama.prompt import CharacterBrief, compile_scene_prompt
from film_pipeline.drama.script import ScriptElement, ScriptScene

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")


def _two_person_scene() -> tuple[ScriptScene, AxisBook]:
    scene = ScriptScene(
        scene_id="SC10",
        heading="INT. WORKSHOP - NIGHT",
        setting="INT",
        location="WORKSHOP",
        time_of_day="NIGHT",
        line_no=1,
        elements=[
            ScriptElement(kind="action", text="Mara steps in from the cold loading bay.", line_no=2),
            ScriptElement(kind="dialogue", character="MARA", text="Bạn đã khóa cửa xưởng chưa?", syllables=6, line_no=3),
            ScriptElement(kind="dialogue", character="THEO", text="Tôi khóa từ lúc mười giờ tối.", syllables=7, line_no=4),
            ScriptElement(kind="dialogue", character="MARA", text="Vậy ai để lại chiếc đèn hàn đang nóng?", syllables=9, line_no=5),
        ],
    )
    book = AxisBook.for_pair("SC10", "MARA", "THEO")
    return scene, book


def test_elevated_master_and_ots_listener_coverage_and_prompt_parity_preserve_default_golden() -> None:
    scene, book = _two_person_scene()
    briefs = [
        CharacterBrief(name="MARA", appearance="woman in wool coat", voice="calm alto voice", handle="the woman"),
        CharacterBrief(name="THEO", appearance="man in leather apron", voice="raspy baritone voice", handle="the man"),
    ]

    # Default SceneTiming() keeps exact legacy MASTER + OTS behavior
    default_unit = CoveragePlanner().plan(scene, book)
    assert [s.coverage for s in default_unit.shots] == ["MASTER", "OTS", "OTS", "REACTION"]

    # Opt-in elevated_master + listener_ots_relief activates ELEVATED_MASTER + OTS_LISTENER without axis errors
    live_timing = SceneTiming(max_shots=5, elevated_master=True, listener_ots_relief=True)
    live_unit = CoveragePlanner(live_timing).plan(scene, book)
    assert live_unit.timing_problems(live_timing) == []
    assert live_unit.axis_problems() == []
    assert live_unit.shots[0].coverage == "ELEVATED_MASTER"
    assert "elevated high-angle wide two-shot" in live_unit.shots[0].describe(book)

    ots_l = [s for s in live_unit.shots if s.coverage == "OTS_LISTENER"]
    assert len(ots_l) == 1
    # Line 3 is spoken by MARA while camera holds on silent listener THEO over MARA's blurred foreground shoulder!
    assert ots_l[0].subject == "THEO"
    assert ots_l[0].foreground == "MARA"
    assert "blurred foreground shoulder onto silent listener THEO" in ots_l[0].describe(book)

    plan_sf = compile_scene_prompt(
        live_unit,
        characters=briefs,
        setting="Warm tungsten workbench lamp.",
        style="start_frame",
    )
    assert "blurred foreground shoulder (mouth unseen)" in plan_sf.compiled_text.lower()
    assert "listens silently with mouth closed" in plan_sf.compiled_text.lower()

    plan_full = compile_scene_prompt(
        live_unit,
        characters=briefs,
        setting="Warm tungsten workbench lamp.",
        style="full",
    )
    assert "off-lip over shoulder onto silent THEO" in plan_full.compiled_text


def test_continuity_state_entry_motion_describes_arrival_and_omits_when_empty() -> None:
    empty = ContinuityState(positions={"MARA": "at the bench"})
    assert "entry_motion" not in empty.as_dict()
    assert empty.describe() == "Continues from the previous shot: MARA at the bench."

    arriving = ContinuityState(
        entry_motion={"MARA": "stepping in through the steel doorway"},
        positions={"THEO": "standing behind the vise"},
    )
    assert arriving.as_dict()["entry_motion"] == {"MARA": "stepping in through the steel doorway"}
    assert "MARA stepping in through the steel doorway" in arriving.describe()


@needs_ffmpeg
def test_autoqc_single_forward_grab_and_shared_run_autoqc_pass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Ensure cv2 is imported at module top or inside _open; verify sample_frames & run_autoqc share 1 decode pass!
    clip = tmp_path / "qc_sample.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "testsrc=size=320x180:rate=24:duration=2.0",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            str(clip),
        ],
        check=True,
    )
    frames = q.sample_frames(clip, n=6)
    assert len(frames) == 6
    assert all(isinstance(f, np.ndarray) and f.shape == (180, 320, 3) for f in frames)

    # Verify run_autoqc calls sample_frames ONCE and detect_faces 6 times (not 12!) when both anchors & planned_scale set
    sample_calls = {"n": 0}
    detect_calls = {"n": 0}
    orig_sample = q.sample_frames

    def _counted_sample(*a, **k):
        sample_calls["n"] += 1
        return orig_sample(*a, **k)

    def _fake_detect(_frame, *, min_score: float = 0.7):
        detect_calls["n"] += 1
        return [q.FaceBox(x=100, y=30, w=60, h=45, score=0.95, center_x_norm=0.41, height_ratio=0.25)]

    monkeypatch.setattr(q, "sample_frames", _counted_sample)
    monkeypatch.setattr(q, "detect_faces", _fake_detect)
    monkeypatch.setattr(q, "face_embedding", lambda _f, _b: [1.0, 0.0, 0.0])
    monkeypatch.setattr(q, "head_histogram", lambda _f, _b: [0.5, 0.5])

    anchors = [q.IdentityAnchor(character="MARA", clip="ref.mp4", at_s=0.5, screen_side="left", embedding=[1.0, 0.0, 0.0], head_hist=[0.5, 0.5])]
    rep = q.run_autoqc(clip, anchors=anchors, side_of={"MARA": "left"}, planned_scale="MCU", n=6)
    assert rep.identity is not None and rep.identity.issues == []
    assert rep.shot_scale is not None and rep.shot_scale.majority == "MCU" and rep.shot_scale.issues == []
    assert sample_calls["n"] == 1
    assert detect_calls["n"] == 6
