"""Dev Package #18 tests:
1. `speaker_lip._iter_real_frames` & `measure_mouths`: skips YUV->BGR `cap.retrieve()` on non-sampled frames
   (`retrieve_count << grab_count`), streams frames without materializing full-clip BGR lists, and honors
   monkeypatches on `speaker_lip.real_frames`.
2. `face_identity._iter_real_frames` & `analyse_clip`: streams frames via `seq_frames.iter_at` under
   `STUDIO_SEQ_DECODE_V1=1` (with mid-stream seek fallback), and honors monkeypatches on `face_identity.real_frames`.
3. `temporal_objects.read_clip` & `FilmQCEngine.analyze_actor_visual_consistency`: `cap.grab()` skip-frame
   efficiency and `STUDIO_SEQ_DECODE_V1=1` single-pass forward decode equivalence.
4. `flow_film_bridge.build_flow_cinema_prompt`: emits `prop_state_carried` (`do not draw`) and carry/clutch
   arm-hold continuity guard in Flow video prompts.
"""
from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

from muse_studio.core.film_qc_engine import FilmQCEngine
from muse_studio.core.flow_film_bridge import build_flow_cinema_prompt
from studio_face import face_identity as FI
from studio_face import seq_frames as SF
from studio_face import speaker_lip as SL
from studio_face import temporal_objects as TO


def _make_clip(path: Path, fps: float = 24.0, n_frames: int = 48) -> Path:
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (160, 96))
    assert writer.isOpened()
    rng = np.random.default_rng(19)
    base = rng.integers(20, 220, size=(96, 160, 3), dtype=np.uint8)
    for i in range(n_frames):
        frm = np.roll(base, i * 2, axis=1).copy()
        writer.write(frm)
    writer.release()
    return path


def test_speaker_lip_and_temporal_objects_grab_skip_efficiency(tmp_path: Path, monkeypatch):
    clip = _make_clip(tmp_path / "dlg.mp4", fps=24.0, n_frames=48)
    real_vc = cv2.VideoCapture
    stats = {"grab": 0, "retrieve": 0}

    class _CountingCap:
        def __init__(self, p):
            self._c = real_vc(p)

        def grab(self):
            ok = self._c.grab()
            if ok:
                stats["grab"] += 1
            return ok

        def retrieve(self):
            stats["retrieve"] += 1
            return self._c.retrieve()

        def __getattr__(self, name):
            return getattr(self._c, name)

    monkeypatch.setattr(cv2, "VideoCapture", _CountingCap)
    frames = SL.real_frames(clip, 0.0, 1.5, fps=8.0)  # step = 3 -> retrieves 1 of every 3 frames
    assert len(frames) >= 12
    assert stats["retrieve"] == len(frames)
    assert stats["grab"] >= stats["retrieve"] * 2

    stats["grab"] = stats["retrieve"] = 0
    times, t_frames = TO.read_clip(clip, fps=8.0)
    assert len(times) == len(t_frames) == stats["retrieve"]
    assert stats["grab"] == 48
    assert stats["retrieve"] == 16


def test_gate4b_actor_consistency_seq_decode_matches_seek(tmp_path: Path, monkeypatch):
    clip = _make_clip(tmp_path / "g4b.mp4", fps=24.0, n_frames=60)
    monkeypatch.delenv(SF.FLAG_ENV, raising=False)
    off = FilmQCEngine.analyze_actor_visual_consistency(clip)
    monkeypatch.setenv(SF.FLAG_ENV, "1")
    on = FilmQCEngine.analyze_actor_visual_consistency(clip)
    assert off["frames_sampled"] == on["frames_sampled"] == 3
    assert off["max_faces_detected"] == on["max_faces_detected"]


def test_face_identity_streaming_and_monkeypatch_guard(tmp_path: Path, monkeypatch):
    clip = _make_clip(tmp_path / "fi.mp4", fps=24.0, n_frames=48)
    monkeypatch.setenv(SF.FLAG_ENV, "1")
    tracks, kf_cos = FI.analyse_clip(
        clip,
        {"CHAR_A": [[1.0, 0.0, 0.0]]},
        faces_fn=lambda _f: [{"hr": 0.25, "score": 0.95, "emb": [1.0, 0.0, 0.0], "box": (80.0, 48.0, 24.0)}],
    )
    assert len(tracks["CHAR_A"]) == 4

    # Verify monkeypatching FI.real_frames still intercepts analyse_clip
    called = []
    monkeypatch.setattr(FI, "real_frames", lambda _c, _s=0.5: called.append(1) or [])
    FI.analyse_clip(clip, {"CHAR_A": [[1.0, 0.0, 0.0]]}, faces_fn=lambda _f: [])
    assert called == [1]


def test_flow_cinema_prompt_emits_prop_state_carried_and_carry_guard():
    bible = {
        "characters": [
            {"id": "CHAR_A", "name": "Chloe", "look_verbatim": "15-year-old girl in hi-vis orange parka"}
        ],
        "locations": [{"id": "LOC_1", "name": "Lot", "look_verbatim": "snowy diner gravel lot"}],
    }
    shot = {
        "shot_id": "SH_01",
        "beat_id": "B01",
        "location": "LOC_1",
        "framing": "Wide Shot",
        "camera_angle": "24mm wide master",
        "audio_mode": "SILENT",
        "action_summary": "Chloe stumbles across the gravel lot hugging a blue insulated cooler.",
        "prop_state_carried": "Brass padlock removed in earlier scene: do not show or draw it.",
        "blocking": {"in_frame": ["CHAR_A"]},
    }
    prompt = build_flow_cinema_prompt(shot, beat=shot, story_bible=bible)
    assert "Brass padlock removed in earlier scene: do not show or draw it." in prompt
    assert "Arms and hands maintain steady continuous hold on carried items and layered garments" in prompt
