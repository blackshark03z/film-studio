"""Dev Package #9 tests:
1. Skin-protected `chiaroscuro_contrast` look in `scene_grade.py` + live-action emotional color script
   mapping in `live_action_grammar.py` & `cs_handoff_importer.py` (with `world_rules={}` 100% neutral).
2. Stat-keyed multi-gate video feature & result caches in `FilmQCEngine` (`_SPATIAL_GRID_CACHE`,
   `_MOTION_CACHE`, `_FLOW_CACHE`, `_HARD_CUTS_CACHE`, `_FREEZE_SPANS_CACHE`) eliminating duplicate
   dialogue spatial decodes and repeated video decodes across QC passes.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import cv2
import numpy as np
import pytest

from muse_studio.core import live_action_grammar as lag
from muse_studio.core import scene_grade as sg
from muse_studio.core.film_qc_engine import FilmQCEngine
from muse_studio.core.master_assembler import MasterAssembler


needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")


def _make_synthetic_clip(path: Path, *, fps: int = 24, frames: int = 48) -> Path:
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), float(fps), (320, 180))
    assert writer.isOpened()
    rng = np.random.default_rng(42)
    bg = rng.integers(30, 180, size=(180, 320, 3), dtype=np.uint8)
    for idx in range(frames):
        frame = np.roll(bg, idx * 2, axis=1).copy()
        cv2.rectangle(frame, (40 + idx, 50), (110 + idx, 130), (200, 160, 120), -1)
        writer.write(frame)
    writer.release()
    return path


def test_chiaroscuro_contrast_look_and_live_action_color_script():
    assert sg.look_name("chiaroscuro_contrast") == "chiaroscuro_contrast"
    assert sg.look_name("sculpted chiaroscuro") == "chiaroscuro_contrast"
    look = sg.look_for("chiaroscuro_contrast")
    assert look is not None
    assert look["bs"] > 0 and look["rh"] > 0 and look["contrast"] == pytest.approx(1.06)

    beats = [
        {
            "beat_id": "B01",
            "scene_id": "S1",
            "characters_present": ["CHAR_A"],
            "action_summary": "A tactical guard patrols the dark perimeter with a flashlight.",
            "dialogue": "",
            "dramatic_intensity": 3.0,
        },
        {
            "beat_id": "B02",
            "scene_id": "S2",
            "characters_present": ["CHAR_A", "CHAR_B"],
            "action_summary": "A stands over B across the desk during interrogation.",
            "dialogue": "Tell me who signed the ledger.",
            "dramatic_intensity": 4.5,
        },
        {
            "beat_id": "B03",
            "scene_id": "S3",
            "characters_present": ["CHAR_A", "CHAR_B"],
            "action_summary": "A whispers a tearful farewell before parting.",
            "dialogue": "Goodbye, old friend.",
            "dramatic_intensity": 3.8,
        },
        {
            "beat_id": "B04",
            "scene_id": "S4",
            "characters_present": ["CHAR_A"],
            "action_summary": "A remembers the old workshop.",
            "dialogue": "",
            "is_flashback": True,
            "color_mood": "warm_flashback",
        },
        {
            "beat_id": "B05",
            "scene_id": "S5",
            "characters_present": ["CHAR_A", "CHAR_B"],
            "action_summary": "A hands the clipboard to B.",
            "dialogue": "Here is the morning schedule.",
            "dramatic_intensity": 2.0,
            "color_mood": "desaturated bleak",
        },
    ]

    # Flag OFF -> nothing touched
    off_beats = [dict(b) for b in beats]
    lag.apply_live_action_cinematography_pass(off_beats, {"world_rules": {}})
    assert "color_mood" not in off_beats[0]
    assert "color_mood" not in off_beats[1]

    # Flag ON -> live-action emotional color script mapped per archetype while respecting flashbacks & explicit moods
    lag.apply_live_action_cinematography_pass(beats, {"world_rules": {"live_action_grammar_v1": True}})
    assert beats[0]["color_mood"] == "cold_thriller"
    assert beats[1]["color_mood"] == "chiaroscuro_contrast"
    assert beats[2]["color_mood"] == "warm"
    assert beats[3]["color_mood"] == "warm_flashback"
    assert beats[4]["color_mood"] == "desaturated bleak"


@needs_ffmpeg
def test_chiaroscuro_contrast_preserves_skin_tones_within_delta_e(tmp_path: Path):
    stats = (110.0, 110.0, 110.0, 110.0)
    vf = MasterAssembler._build_di_grade_vf(
        stats, stats, "chiaroscuro_contrast", False, False, clip_dur=1.0, scene_grade=True
    )
    assert "maskedmerge" in vf and "[sg_m]" in vf

    # Build patch chart with human skin tones vs cool/neutral background
    patches = {
        "skin_light": (224, 172, 145),
        "skin_mid": (198, 134, 100),
        "skin_tan": (160, 110, 80),
        "skin_dark": (110, 72, 52),
        "grey": (128, 128, 128),
        "blue": (70, 100, 160),
    }
    img = np.zeros((180, 240, 3), np.uint8)
    for idx, rgb in enumerate(patches.values()):
        r, c = divmod(idx, 3)
        img[r * 90 : (r + 1) * 90, c * 80 : (c + 1) * 80] = rgb[::-1]
    src_png = tmp_path / "patches.png"
    out_png = tmp_path / "graded.png"
    cv2.imwrite(str(src_png), img)

    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-threads",
            "2",
            "-i",
            str(src_png),
            "-filter_complex",
            f"[0:v]scale=1920:1080:flags=neighbor,format=yuv420p,{vf}[v0]",
            "-map",
            "[v0]",
            "-frames:v",
            "1",
            str(out_png),
        ],
        check=True,
    )
    graded = cv2.imread(str(out_png))
    assert graded is not None
    gh, gw = graded.shape[:2]

    def _lab(bgr):
        return cv2.cvtColor(np.asarray(bgr, np.float32).reshape(1, 1, 3) / 255.0, cv2.COLOR_BGR2Lab)[0, 0]

    for idx, name in enumerate(patches):
        r, c = divmod(idx, 3)
        y0, x0 = 45 + r * 90, 40 + c * 80
        de = float(np.linalg.norm(_lab(graded[int(y0 * gh / 180), int(x0 * gw / 240)]) - _lab(img[y0, x0])))
        if name.startswith("skin_"):
            assert de <= 3.0, f"{name} shifted too far: ΔE={de:.2f}"


def test_qc_spatial_grid_and_gate_caches_eliminate_duplicate_decodes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    FilmQCEngine.clear_caches()
    clip = _make_synthetic_clip(tmp_path / "dlg_take.mp4", fps=24, frames=48)

    real_vc = cv2.VideoCapture
    vc_opens = {"count": 0}

    def _counting_vc(*args, **kwargs):
        vc_opens["count"] += 1
        return real_vc(*args, **kwargs)

    monkeypatch.setattr(cv2, "VideoCapture", _counting_vc)

    # Dialogue Gate 3C + _trim_facts non-dialogue spatial check on the SAME clip -> only 1 VideoCapture open!
    sp_dlg = FilmQCEngine.analyze_spatial_continuity(
        clip, has_dialogue=True, speech_start_s=0.4, speech_end_s=1.4, min_duration_s=1.5
    )
    sp_whole = FilmQCEngine.analyze_spatial_continuity(
        clip, has_dialogue=False, min_duration_s=1.5
    )
    assert vc_opens["count"] == 1
    assert "has_internal_cut" in sp_dlg and "has_internal_cut" in sp_whole

    # Motion, Optical Flow, and Hard Cuts caches each decode once and serve subsequent calls from RAM
    vc_opens["count"] = 0
    m1 = FilmQCEngine.analyze_temporal_motion_and_freeze(clip, sample_fps=4, has_dialogue=True)
    m2 = FilmQCEngine.analyze_temporal_motion_and_freeze(clip, sample_fps=4, has_dialogue=True)
    assert m1 == m2 and m1 is not m2
    assert vc_opens["count"] == 1

    vc_opens["count"] = 0
    f1 = FilmQCEngine.analyze_optical_flow(clip)
    f2 = FilmQCEngine.analyze_optical_flow(clip)
    assert f1 == f2 and f1 is not f2
    assert vc_opens["count"] == 1

    vc_opens["count"] = 0
    hc1 = FilmQCEngine.detect_hard_cuts(clip)
    hc2 = FilmQCEngine.detect_hard_cuts(clip)
    assert hc1 == hc2 and hc1 is not hc2
    assert vc_opens["count"] == 1

    stats = FilmQCEngine.cache_stats()
    assert stats["spatial_grid_hits"] == 1
    assert stats["motion_hits"] == 1
    assert stats["flow_hits"] == 1
    assert stats["hard_cuts_hits"] == 1


def test_editorial_v5_silent_shot_auto_settle_not_falsely_rejected(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        FilmQCEngine,
        "probe_clip",
        staticmethod(lambda *a: ({"duration": 10.0, "size_bytes": 500000, "width": 1920, "height": 1080}, None)),
    )
    monkeypatch.setattr(FilmQCEngine, "verify_full_decode", staticmethod(lambda *a: (True, "")))
    monkeypatch.setattr(
        FilmQCEngine,
        "analyze_temporal_motion_and_freeze",
        staticmethod(lambda *a, **k: {"avg_motion_energy": 1.2, "burned_text": {"detected": False}}),
    )
    monkeypatch.setattr(FilmQCEngine, "analyze_optical_flow", staticmethod(lambda *a, **k: {"valid": True}))
    monkeypatch.setattr(FilmQCEngine, "analyze_actor_visual_consistency", staticmethod(lambda *a, **k: {}))
    monkeypatch.setattr(FilmQCEngine, "analyze_audio_signal_and_lipsync", staticmethod(lambda *a, **k: {"rms_dbfs": -30.0}))
    monkeypatch.setattr(
        FilmQCEngine,
        "detect_stray_speech",
        staticmethod(lambda *a, **k: {"checked": True, "confident_words": 0, "words": []}),
    )
    monkeypatch.setattr(FilmQCEngine, "detect_hard_cuts", staticmethod(lambda *a, **k: {"cuts": []}))
    monkeypatch.setattr(
        FilmQCEngine,
        "analyze_spatial_continuity",
        staticmethod(lambda *a, **k: {"has_internal_cut": False, "span_grid_corr": 0.90, "settled_in_s": 2.0, "settled_out_s": 9.75}),
    )

    shot_silent = {
        "shot_id": "SHOT_SILENT_SETTLE",
        "audio_mode": "SILENT_ACTION",
        "duration_s": 10.0,
        "target_trim_duration_s": 3.5,
        "world_rules": {"editorial_continuity_v5": True},
    }
    res = FilmQCEngine.evaluate_generated_clip(Path("offline_silent.mp4"), shot_silent, min_duration_s=2.5)
    assert res["verdict"] == "PASS", res["defects"]
    assert res["metrics"]["trim_window"]["trim_in_s"] == pytest.approx(2.0)
    assert res["metrics"]["trim_window"]["trim_out_s"] == pytest.approx(5.5)

