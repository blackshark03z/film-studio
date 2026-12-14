"""Verification suite for Performance Turbo v3 + Cinematography & Staging Grammar v4."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any, Dict, List

import cv2
import numpy as np

from muse_studio.core import cinematic_camera_v2 as cam_v2
from muse_studio.core import preprod
from muse_studio.core.cs_handoff_importer import (
    HANDOFF_SCHEMA_ID,
    compute_dialogue_lock_sha256,
    compute_story_truth_sha256,
    import_fs_handoff_project,
)
from muse_studio.core.film_qc_engine import FilmQCEngine
from muse_studio.core.master_assembler import MasterAssembler
from muse_studio.core.screenplay_compiler import ScreenplayCompiler


REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"


def _cli_env(tmp_path: Path | None = None) -> Dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC_DIR)
    env["PYTHONIOENCODING"] = "utf-8"
    if tmp_path is not None:
        scratch = tmp_path / "cli_scratch"
        env["MUSE_DATA_DIR"] = str(scratch / "muse-data")
        env["AFP_STATE_DIR"] = str(scratch / "afp")
        env["MUSE_HALT_FILE"] = str(scratch / "muse_halt.json")
    return env


def _make_sample_project(tmp_path: Path) -> Path:
    proj = tmp_path / "fast_cli_proj"
    proj.mkdir(parents=True, exist_ok=True)
    bible = {
        "film_title": "Fast CLI Sample",
        "world_rules": {"cinematic_camera_v2": True, "flow_duration_plan_v1": True},
        "characters": [
            {
                "id": "CHAR_MARCUS",
                "name": "Marcus Holt",
                "role": "Lead",
                "anchor_image": "CHAR_MARCUS.png",
                "look_verbatim": "Adult engineer in navy jacket.",
            },
            {
                "id": "CHAR_ELENA",
                "name": "Elena Vance",
                "role": "Lead",
                "anchor_image": "CHAR_ELENA.png",
                "look_verbatim": "Adult inspector in grey coat.",
            },
        ],
        "locations": [{"id": "LOC_SHOP", "name": "Repair Bay", "look_verbatim": "Steel workbench bay."}],
    }
    manifest = {
        "shots": [
            {
                "shot_id": "S001",
                "order": 1,
                "beat_id": "B001",
                "chapter_id": "CH01",
                "location": "LOC_SHOP",
                "location_name": "Repair Bay",
                "characters_present": ["CHAR_MARCUS", "CHAR_ELENA"],
                "primary_character_id": "CHAR_MARCUS",
                "audio_mode": "NATIVE_DIALOGUE",
                "dialogue": "Check the gauge.",
                "duration_s": 6.0,
                "compiled_prompt": "Marcus checks the brass gauge beside Elena.",
            }
        ]
    }
    (proj / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    (proj / "shots_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (proj / "beats.json").write_text(json.dumps([]), encoding="utf-8")
    return proj


def _make_test_clip(path: Path, *, dur_s: float = 2.0, freq_hz: float = 220.0) -> Path:
    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-f", "lavfi", "-i", f"color=c=0x283442:s=1280x720:r=24:d={dur_s:.2f}",
        "-f", "lavfi", "-i", f"sine=frequency={freq_hz:.1f}:sample_rate=48000:duration={dur_s:.2f}",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k", "-shortest", str(path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    return path


def _write_png(path: Path, shade: int = 80) -> Path:
    img = np.full((160, 160, 3), shade, dtype=np.uint8)
    cv2.rectangle(img, (40, 40), (120, 120), (200, 180, 170), -1)
    assert cv2.imwrite(str(path), img)
    return path


# ---------------------------------------------------------------------- Turbo v3: Fast CLI
def test_cli_lane_design_fast_import_and_no_heavy_modules(tmp_path: Path) -> None:
    env = _cli_env(tmp_path)
    t0 = time.perf_counter()
    res_help = subprocess.run(
        [sys.executable, "-m", "muse_studio.cli", "lane-design", "--help"],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
    )
    dt_help = time.perf_counter() - t0
    assert res_help.returncode == 0, res_help.stderr
    assert dt_help < 1.5, f"lane-design --help too slow: {dt_help:.3f}s"

    proj = _make_sample_project(tmp_path)
    t_plan = time.perf_counter()
    res_plan = subprocess.run(
        [sys.executable, "-m", "muse_studio.cli", "lane-design", str(proj), "plan", "--group", "anchors"],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
    )
    dt_plan = time.perf_counter() - t_plan
    assert res_plan.returncode == 0, res_plan.stdout + res_plan.stderr
    assert dt_plan < 1.5, f"lane-design plan too slow: {dt_plan:.3f}s"
    plan_payload = json.loads(res_plan.stdout)
    assert "CHAR_MARCUS" in plan_payload["planned"]

    t1 = time.perf_counter()
    res_spec = subprocess.run(
        [
            sys.executable, "-m", "muse_studio.cli", "lane-design", str(proj), "spec",
            "--kind", "stills", "--ids", "CHAR_MARCUS",
            "--film-root", str(tmp_path / "afp_film"),
            "--wave-id", "w01", "--account-id", "acctdry", "--lease-key", "dry-lease",
            "--epoch", "1", "--muse-tag", "studio-rt-20261205-98",
        ],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
    )
    dt_spec = time.perf_counter() - t1
    assert res_spec.returncode == 0, res_spec.stdout + res_spec.stderr
    assert dt_spec < 1.5, f"lane-design spec too slow: {dt_spec:.3f}s"
    spec_payload = json.loads(res_spec.stdout)
    assert spec_payload["ok"] is True
    assert spec_payload["spec"]["slots"][0]["shot_id"] == "CHAR_MARCUS"

    probe_code = (
        "import json, sys; import muse_studio.cli as cli; "
        "heavy = [m for m in ('cv2', 'scipy', 'playwright') if m in sys.modules]; "
        "print(json.dumps({'heavy': heavy}))"
    )
    res_imp = subprocess.run(
        [sys.executable, "-c", probe_code],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
    )
    assert res_imp.returncode == 0, res_imp.stderr
    imp_info = json.loads(res_imp.stdout.strip())
    assert imp_info["heavy"] == [], f"CLI eagerly imported heavy modules: {imp_info['heavy']}"


# ---------------------------------------------------------------------- Turbo v3: FilmQCEngine caches & lazy init
def test_film_qc_lazy_models_and_stat_caches(tmp_path: Path, monkeypatch) -> None:
    # Earlier ASR tests can legitimately have loaded a model. Check a fresh
    # import independently, then verify that silent probing never loads it.
    subprocess.run([sys.executable, "-c",
                    "from muse_studio.core.film_qc_engine import FilmQCEngine as QC; "
                    "assert QC._whisper_model is None"], check=True)
    monkeypatch.setattr(FilmQCEngine, "_whisper_model", None)
    FilmQCEngine.clear_caches()

    # 1) Importing FilmQCEngine or running silent pre-probe never triggers faster-whisper loading
    assert "faster_whisper" not in sys.modules or FilmQCEngine._whisper_model is None
    clip = _make_test_clip(tmp_path / "shot_sample.mp4", dur_s=1.2)

    orig_run = subprocess.run
    ffprobe_calls = 0

    def _counting_run(cmd, *args, **kwargs):
        nonlocal ffprobe_calls
        if isinstance(cmd, (list, tuple)) and cmd and "ffprobe" in str(cmd[0]).lower():
            ffprobe_calls += 1
        return orig_run(cmd, *args, **kwargs)

    monkeypatch.setattr("muse_studio.core.film_qc_engine.subprocess.run", _counting_run)

    p1, err1 = FilmQCEngine.probe_clip(clip)
    p2, err2 = FilmQCEngine.probe_clip(clip)
    assert err1 is None and err2 is None
    assert ffprobe_calls == 1, f"Expected 1 ffprobe call across 2 probes, got {ffprobe_calls}"
    assert FilmQCEngine._whisper_model is None
    assert p1 is not None and p2 is not None and p1["width"] == 1280 and p2["height"] == 720
    st = FilmQCEngine.cache_stats()
    assert st["probe_misses"] == 1 and st["probe_hits"] == 1

    # Mutating file content/mtime invalidates ffprobe cache automatically
    time.sleep(0.02)
    clip2 = _make_test_clip(tmp_path / "shot_sample_alt.mp4", dur_s=1.5)
    clip.write_bytes(clip2.read_bytes())
    os.utime(clip, None)
    p3, err3 = FilmQCEngine.probe_clip(clip)
    assert err3 is None and p3 is not None
    assert ffprobe_calls == 2
    assert p3["duration"] >= 1.4

    # 2) Reference anchor + keyframe face embedding caches keyed by (path, mtime_ns, size)
    from studio_face import backend as sf_backend

    anchor_png = _write_png(tmp_path / "anchor.png", shade=70)
    kf_png = _write_png(tmp_path / "kf.png", shade=90)
    detect_calls = 0
    embed_calls = 0

    class _Box:
        def __init__(self) -> None:
            self.x, self.y, self.w, self.h = 40.0, 40.0, 80.0, 80.0
            self.score = 0.96
            self.yaw = 0.0
            self.height_ratio = 0.5
            self.landmarks = np.zeros((5, 2), dtype=np.float32)
            self.raw = np.zeros(15, dtype=np.float32)

    def _fake_detect(_img, min_score=0.5):  # noqa: ARG001
        nonlocal detect_calls
        detect_calls += 1
        return [_Box()]

    def _fake_embed(_img, _box):
        nonlocal embed_calls
        embed_calls += 1
        return [0.25, 0.5, 0.75, 0.1]

    monkeypatch.setattr(sf_backend, "detect_faces", _fake_detect)
    monkeypatch.setattr(sf_backend, "face_embedding", _fake_embed)
    FilmQCEngine.clear_caches()

    r1 = FilmQCEngine.get_reference_face_embeddings({"CHAR_A": [str(anchor_png)]})
    r2 = FilmQCEngine.get_reference_face_embeddings({"CHAR_A": [str(anchor_png)]})
    assert r1 == r2 and "CHAR_A" in r1
    assert detect_calls == 1 and embed_calls == 1

    k1 = FilmQCEngine.get_cached_keyframe_faces(kf_png)
    k2 = FilmQCEngine.get_cached_keyframe_faces(kf_png)
    assert k1 is not None and len(k1) == 1 and k1 == k2
    assert detect_calls == 2 and embed_calls == 2

    fc = FilmQCEngine.cache_stats()["face_identity"]
    assert fc["ref_hits"] == 1 and fc["kf_hits"] == 1

    # Invalidates when keyframe PNG changes
    time.sleep(0.02)
    _write_png(kf_png, shade=115)
    FilmQCEngine.get_cached_keyframe_faces(kf_png)
    assert detect_calls == 3 and embed_calls == 3


# ---------------------------------------------------------------------- Turbo v3: MasterAssembler parallel pre-pass
def test_master_assembler_parallel_prepass_preserves_lufs_and_prewarm(tmp_path: Path) -> None:
    c1 = _make_test_clip(tmp_path / "SH01.mp4", dur_s=2.0, freq_hz=220.0)
    c2 = _make_test_clip(tmp_path / "SH02.mp4", dur_s=2.0, freq_hz=330.0)
    bible = {
        "film_title": "Turbo V3 Master",
        "world_rules": {
            "assemble_fast_v1": True,
            "assemble_prewarm_v1": True,
            "cinematic_camera_v2": True,
        },
        "characters": [{"id": "CHAR_A", "name": "Marcus Holt", "look_verbatim": "Adult man."}],
        "locations": [{"id": "LOC_BAY", "name": "Repair Bay", "look_verbatim": "Steel workshop."}],
    }
    manifest = {
        "shots": [
            {
                "shot_id": "SH01",
                "order": 1,
                "beat_id": "B01",
                "chapter_id": "CH01",
                "location": "LOC_BAY",
                "location_name": "Repair Bay",
                "characters_present": ["CHAR_A"],
                "primary_character_id": "CHAR_A",
                "duration_s": 2.0,
                "target_trim_duration_s": 1.6,
                "framing": "Wide Shot",
                "camera_angle": "24mm wide master establishing room geography",
                "camera_motion": "static",
                "audio_mode": "SILENT_ACTION",
            },
            {
                "shot_id": "SH02",
                "order": 2,
                "beat_id": "B02",
                "chapter_id": "CH01",
                "location": "LOC_BAY",
                "location_name": "Repair Bay",
                "characters_present": ["CHAR_A"],
                "primary_character_id": "CHAR_A",
                "duration_s": 2.0,
                "target_trim_duration_s": 1.6,
                "framing": "Medium Shot",
                "camera_angle": "subtle 12-degree low-angle three-quarter setup",
                "camera_motion": "static",
                "audio_mode": "NATIVE_DIALOGUE",
                "dialogue": "Hold the bay open.",
            },
        ]
    }
    out_mp4 = tmp_path / "out" / "master.mp4"
    res = MasterAssembler.assemble_project(
        shots_manifest=manifest,
        clip_paths_by_shot={"SH01": c1, "SH02": c2},
        output_mp4=out_mp4,
        story_bible=bible,
        with_titles=False,
        export_stems=True,
    )
    assert res["success"] is True, res
    assert out_mp4.is_file() and out_mp4.stat().st_size > 10_000
    assert res["loudness_ok"] is True
    assert res.get("assemble_fast", {}).get("version") == MasterAssembler.FAST_NORM_CACHE_VERSION
    assert res.get("stem_ok") is True
    lufs = (res.get("ebur128") or {}).get("integrated_lufs")
    assert lufs is not None and abs(float(lufs) - (-16.0)) <= 1.5, f"Unexpected LUFS={lufs}"


# ---------------------------------------------------------------------- Cinematography v4
def test_cinematography_v4_crafts_invariants_and_zero_defects(tmp_path: Path) -> None:
    beats: List[Dict[str, Any]] = [
        # S01 opener -> architectural_establishing
        {
            "beat_id": "B01", "scene_id": "S01", "chapter_id": "CH01", "location": "LOC_BAY",
            "location_name": "Repair Bay", "characters_present": ["CHAR_MARCUS", "CHAR_ELENA"],
            "audio_mode": "SILENT_ACTION", "dialogue": "",
            "action_summary": "Dawn light crosses the wet concrete bay.", "framing": "Wide Shot",
        },
        # Standoff across the table -> profile_two_shot_standoff
        {
            "beat_id": "B02", "scene_id": "S01", "chapter_id": "CH01", "location": "LOC_BAY",
            "location_name": "Repair Bay", "characters_present": ["CHAR_MARCUS", "CHAR_ELENA"],
            "speaker_id": "CHAR_MARCUS", "speaker": "Marcus Holt", "audio_mode": "NATIVE_DIALOGUE",
            "dialogue": "Put the inspection stamp down.", "action_summary": "They face a tense standoff across the table.",
            "framing": "Medium Shot",
        },
        # OTS pair
        {
            "beat_id": "B03", "scene_id": "S01", "chapter_id": "CH01", "location": "LOC_BAY",
            "location_name": "Repair Bay", "characters_present": ["CHAR_MARCUS", "CHAR_ELENA"],
            "speaker_id": "CHAR_ELENA", "speaker": "Elena Vance", "audio_mode": "NATIVE_DIALOGUE",
            "dialogue": "Not until you check line four.", "action_summary": "Elena points toward the bay door.",
            "framing": "Over-the-Shoulder",
        },
        # 1-person single inside multi-char scene -> tight_single_clean_wall_anchor
        {
            "beat_id": "B04", "scene_id": "S01", "chapter_id": "CH01", "location": "LOC_BAY",
            "location_name": "Repair Bay", "characters_present": ["CHAR_MARCUS"],
            "speaker_id": "CHAR_MARCUS", "speaker": "Marcus Holt", "audio_mode": "NATIVE_DIALOGUE",
            "dialogue": "Line four already passed pressure test.", "action_summary": "Marcus answers steadily.",
            "framing": "Medium Shot",
        },
        # Doorway jamb / window mullion -> deep_focus_foreground_frame
        {
            "beat_id": "B05", "scene_id": "S01", "chapter_id": "CH01", "location": "LOC_BAY",
            "location_name": "Repair Bay", "characters_present": ["CHAR_MARCUS", "CHAR_ELENA"],
            "speaker_id": "CHAR_ELENA", "speaker": "Elena Vance", "audio_mode": "NATIVE_DIALOGUE",
            "dialogue": "Wait outside for one minute.",
            "action_summary": "Framed past the doorway jamb and window mullion.", "framing": "Medium Wide Shot",
        },
        # Mid-scene arrival -> arrival_eyeline_bridge (35mm)
        {
            "beat_id": "B06", "scene_id": "S01", "chapter_id": "CH01", "location": "LOC_BAY",
            "location_name": "Repair Bay", "characters_present": ["CHAR_CHIEF", "CHAR_MARCUS", "CHAR_ELENA"],
            "scene_events": [{"type": "enter", "character_id": "CHAR_CHIEF"}],
            "audio_mode": "SILENT_ACTION", "dialogue": "",
            "action_summary": "Chief enters past the bay threshold carrying the red seal.", "framing": "Wide Shot",
        },
        # Authority/ultimatum -> low_angle_authority (12-degree)
        {
            "beat_id": "B07", "scene_id": "S01", "chapter_id": "CH01", "location": "LOC_BAY",
            "location_name": "Repair Bay", "characters_present": ["CHAR_CHIEF"],
            "speaker_id": "CHAR_CHIEF", "speaker": "Chief Miller", "audio_mode": "NATIVE_DIALOGUE",
            "dialogue": "Here is my ultimatum: reopen bay two tonight.",
            "action_summary": "Chief delivers the final ruling to the crew.", "framing": "Medium Wide Shot",
        },
        # Grief/cornered realization -> high_angle_vulnerability (12-degree)
        {
            "beat_id": "B08", "scene_id": "S01", "chapter_id": "CH01", "location": "LOC_BAY",
            "location_name": "Repair Bay", "characters_present": ["CHAR_MARCUS"],
            "speaker_id": "CHAR_MARCUS", "speaker": "Marcus Holt", "audio_mode": "NATIVE_DIALOGUE",
            "dialogue": "We cannot patch that valve before morning.",
            "action_summary": "Cornered in quiet grief, Marcus lowers his shoulders.", "framing": "Medium Wide Shot",
        },
        # Realization turn + high dramatic_intensity >= 0.78 -> dolly_push_in_realization (50mm)
        {
            "beat_id": "B09", "scene_id": "S01", "chapter_id": "CH01", "location": "LOC_BAY",
            "location_name": "Repair Bay", "characters_present": ["CHAR_ELENA"],
            "speaker_id": "CHAR_ELENA", "speaker": "Elena Vance", "audio_mode": "NATIVE_DIALOGUE",
            "dialogue": "Wait—look at who signed the morning shift.",
            "action_summary": "Elena has a sudden quiet realization across the bay.", "framing": "Medium Shot",
            "is_scene_turn": True, "dramatic_intensity": 0.85,
        },
        # Scene closing silent aftermath -> pull_back_isolation_wide (35mm)
        {
            "beat_id": "B10", "scene_id": "S01", "chapter_id": "CH01", "location": "LOC_BAY",
            "location_name": "Repair Bay", "characters_present": ["CHAR_MARCUS", "CHAR_ELENA"],
            "audio_mode": "SILENT_ACTION", "dialogue": "",
            "action_summary": "Marcus stands by the dark bench as bay lights dim.", "framing": "Wide Shot",
        },
        # S02 VO pan opener -> env_pan_to_subject_reveal (35mm)
        {
            "beat_id": "B11", "scene_id": "S02", "chapter_id": "CH01", "location": "LOC_OFFICE",
            "location_name": "Supervisor Office", "characters_present": ["CHAR_ELENA"],
            "audio_mode": "NATIVE_OFFSCREEN_VO", "offscreen_narrator": True,
            "voiceover_text": "Two floors up, the dispatch office still smelled of winter coat wool.",
            "dialogue": "", "action_summary": "Elena stands beside the frosted corridor glass.", "framing": "Wide Shot",
        },
        # S02 closing HYBRID_VO -> departure_hold_lingering (35mm)
        {
            "beat_id": "B12", "scene_id": "S02", "chapter_id": "CH01", "location": "LOC_OFFICE",
            "location_name": "Supervisor Office", "characters_present": ["CHAR_ELENA"],
            "audio_mode": "HYBRID_VO",
            "voiceover_text": "She knew the hearing would decide everything tomorrow.",
            "dialogue": "", "action_summary": "Elena exits toward the dimly lit hall.", "framing": "Wide Shot",
        },
        # S03 new location dialogue opener -> establishing_wide_master (24/28mm)
        {
            "beat_id": "B13", "scene_id": "S03", "chapter_id": "CH02", "location": "LOC_DINER",
            "location_name": "Roadside Diner", "characters_present": ["CHAR_MARCUS", "CHAR_CHIEF"],
            "speaker_id": "CHAR_MARCUS", "speaker": "Marcus Holt", "audio_mode": "NATIVE_DIALOGUE",
            "dialogue": "You came early.", "action_summary": "Marcus and Chief sit across the morning booth.",
            "framing": "Medium Shot",
        },
        # Dramatic intensity >= 0.78 without is_scene_turn -> dolly_push_in_realization (50mm)
        {
            "beat_id": "B14", "scene_id": "S03", "chapter_id": "CH02", "location": "LOC_DINER",
            "location_name": "Roadside Diner", "characters_present": ["CHAR_CHIEF"],
            "speaker_id": "CHAR_CHIEF", "speaker": "Chief Miller", "audio_mode": "NATIVE_DIALOGUE",
            "dialogue": "I pulled the county audit at midnight.",
            "action_summary": "Chief holds Marcus's gaze without blinking.", "framing": "Medium Shot",
            "dramatic_intensity": 0.82,
        },
    ]

    char_names = {
        "CHAR_MARCUS": "Marcus Holt",
        "CHAR_ELENA": "Elena Vance",
        "CHAR_CHIEF": "Chief Miller",
    }
    cam_v2.plan_cinematic_coverage(beats, char_names=char_names)

    crafts = {b["shot_craft"] for b in beats}
    required_v4 = {
        "architectural_establishing",
        "establishing_wide_master",
        "env_pan_to_subject_reveal",
        "arrival_eyeline_bridge",
        "pull_back_isolation_wide",
        "departure_hold_lingering",
        "dolly_push_in_realization",
        "low_angle_authority",
        "high_angle_vulnerability",
        "deep_focus_foreground_frame",
        "profile_two_shot_standoff",
        "tight_single_clean_wall_anchor",
    }
    assert required_v4 <= crafts, f"Missing Cinematography v4 crafts: {sorted(required_v4 - crafts)}"

    # Spot-check craft parameters & angle rules
    by_id = {b["beat_id"]: b for b in beats}
    assert by_id["B06"]["lens_mm"] == 35 and by_id["B06"]["continuity_role"] == "arrival_bridge"
    assert by_id["B07"]["camera_angle"].lower().startswith("subtle 12-degree low-angle three-quarter setup")
    assert by_id["B08"]["camera_angle"].lower().startswith("subtle 12-degree high-angle three-quarter setup")
    assert by_id["B09"]["lens_mm"] == 50
    assert by_id["B14"]["shot_craft"] == "dolly_push_in_realization" and by_id["B14"]["lens_mm"] == 50
    assert by_id["B10"]["lens_mm"] == 35 and by_id["B12"]["lens_mm"] == 35
    assert by_id["B11"]["lens_mm"] == 35
    assert by_id["B13"]["lens_mm"] in (24, 28)
    assert "90-degree lateral profile two-shot across the table/aisle" in by_id["B02"]["camera_angle"].lower()
    assert "clean architectural" in by_id["B04"]["blocking"]["spatial_anchor"].lower()

    # Compile with ScreenplayCompiler + check zero eye-level, zero CHAR_* leaks, zero LOOK_TOKEN_DRIFT, zero RED
    bible = {
        "film_title": "Cinematography v4 Test",
        "world_rules": {
            "cinematic_camera_v2": True,
            "flow_duration_plan_v1": True,
            "blocking_v1": True,
        },
        "characters": [
            {"id": "CHAR_MARCUS", "name": "Marcus Holt", "role": "Lead", "look_verbatim": "Weathered mechanic in navy parka."},
            {"id": "CHAR_ELENA", "name": "Elena Vance", "role": "Lead", "look_verbatim": "Inspector in slate grey overcoat."},
            {"id": "CHAR_CHIEF", "name": "Chief Miller", "role": "Supporting", "look_verbatim": "Senior supervisor in canvas vest."},
        ],
        "locations": [
            {"id": "LOC_BAY", "name": "Repair Bay", "look_verbatim": "Brick truck repair bay with wet concrete."},
            {"id": "LOC_OFFICE", "name": "Supervisor Office", "look_verbatim": "Glass-partitioned dispatch office."},
            {"id": "LOC_DINER", "name": "Roadside Diner", "look_verbatim": "Warm diner booth beside foggy window."},
        ],
    }
    compiled = ScreenplayCompiler.compile_shots(bible, beats, strict_bible=False)
    ratings = preprod.rate_manifest(compiled, bible)

    for b, sh in zip(beats, compiled["shots"]):
        ang = str(sh.get("camera_angle") or b.get("camera_angle") or "")
        assert ang and "eye-level" not in ang.lower() and "eye level" not in ang.lower(), b["beat_id"]
        assert "eye-level" not in str(sh.get("camera") or "").lower(), b["beat_id"]

        for txt in (
            b.get("camera_angle") or "",
            b.get("foreground_element") or "",
            (b.get("blocking") or {}).get("spatial_anchor") or "",
        ):
            assert "CHAR_" not in str(txt), f"Leaked CHAR_* ID in {b['beat_id']}: {txt!r}"

        if sh.get("shot_craft") not in cam_v2.FACELESS_CRAFTS and sh.get("primary_character_id"):
            in_fr = (sh.get("blocking") or {}).get("in_frame")
            if isinstance(in_fr, list):
                assert sh["primary_character_id"] in in_fr, f"LOOK_TOKEN_DRIFT in {sh['shot_id']}: {in_fr}"

        assert ratings[sh["shot_id"]]["level"] != "RED", f"RED shot {sh['shot_id']}: {ratings[sh['shot_id']]}"

    # Verify tight_single_clean_wall_anchor prompt instructs clean frame edge margin
    b04_shot = next(s for s in compiled["shots"] if s["beat_id"] == "B04")
    assert "solid architectural surface" in b04_shot["compiled_prompt"]

    # Verify CS handoff importer propagates v4 fields cleanly without CHAR_* leaks
    utts = [
        {
            "utt_id": "U002",
            "beat_id": "B02",
            "scene_id": "S01",
            "role": "dialogue",
            "speaker_id": "CHAR_MARCUS",
            "speaker_name": "Marcus Holt",
            "addressee": "CHAR_ELENA",
            "text": "Put the inspection stamp down.",
            "track_owner": "video_native",
        },
        {
            "utt_id": "U003",
            "beat_id": "B03",
            "scene_id": "S01",
            "role": "dialogue",
            "speaker_id": "CHAR_ELENA",
            "speaker_name": "Elena Vance",
            "addressee": "CHAR_MARCUS",
            "text": "Not until you check line four.",
            "track_owner": "video_native",
        },
        {
            "utt_id": "U004",
            "beat_id": "B04",
            "scene_id": "S01",
            "role": "dialogue",
            "speaker_id": "CHAR_MARCUS",
            "speaker_name": "Marcus Holt",
            "addressee": "CHAR_ELENA",
            "text": "Line four already passed pressure test.",
            "track_owner": "video_native",
        },
    ]
    payload: Dict[str, Any] = {
        "handoff_schema": HANDOFF_SCHEMA_ID,
        "story_id": "STORY_V4",
        "channel_id": "CH_V4",
        "rev_no": 1,
        "title": "Cinematography v4 Import",
        "cs_audio_mode": "native_drama",
        "fs_audio_mode": "native_drama",
        "packaging_directives": {"respect_beat_trim_on_hybrid_vo": True, "include_narration_in_srt": False},
        "needs_backfill": False,
        "ownership_policy": {"dialogue_lock_mode": "strict_hash_lock"},
        "cast": [
            {
                "id": "CHAR_MARCUS",
                "name": "Marcus Holt",
                "role_archetype": "Lead",
                "profession": "Mechanic",
                "look_verbatim": "Weathered mechanic in navy parka.",
            },
            {
                "id": "CHAR_ELENA",
                "name": "Elena Vance",
                "role_archetype": "Lead",
                "profession": "Inspector",
                "look_verbatim": "Inspector in slate grey overcoat.",
            },
        ],
        "locations": [
            {"id": "LOC_BAY", "name": "Repair Bay", "look_verbatim": "Brick truck repair bay with wet concrete."},
        ],
        "props": [],
        "scenes": [
            {"scene_id": "S01", "chapter_id": "CH01", "heading": "INT. REPAIR BAY - DAWN", "story_day": 1, "beat_ids": ["B01", "B02", "B03", "B04"]},
        ],
        "utterances": utts,
        "beats": [
            {
                "beat_id": "B01", "scene_id": "S01", "chapter_id": "CH01", "location_id": "LOC_BAY",
                "characters_present": ["CHAR_MARCUS", "CHAR_ELENA"], "speaker_id": None,
                "audio_mode": "SILENT_ACTION", "action_summary": "Dawn light crosses the wet concrete bay.",
                "estimated_screen_s": 5.0,
            },
            {
                "beat_id": "B02", "scene_id": "S01", "chapter_id": "CH01", "location_id": "LOC_BAY",
                "characters_present": ["CHAR_MARCUS", "CHAR_ELENA"], "speaker_id": "CHAR_MARCUS",
                "audio_mode": "NATIVE_DIALOGUE", "utterance_ids": ["U002"],
                "action_summary": "They face a tense standoff across the table.", "estimated_screen_s": 5.0,
            },
            {
                "beat_id": "B03", "scene_id": "S01", "chapter_id": "CH01", "location_id": "LOC_BAY",
                "characters_present": ["CHAR_MARCUS", "CHAR_ELENA"], "speaker_id": "CHAR_ELENA",
                "audio_mode": "NATIVE_DIALOGUE", "utterance_ids": ["U003"],
                "action_summary": "Elena points toward the bay door.", "framing_hint": "Over-the-Shoulder",
                "estimated_screen_s": 5.0,
            },
            {
                "beat_id": "B04", "scene_id": "S01", "chapter_id": "CH01", "location_id": "LOC_BAY",
                "characters_present": ["CHAR_MARCUS"], "speaker_id": "CHAR_MARCUS",
                "audio_mode": "NATIVE_DIALOGUE", "utterance_ids": ["U004"],
                "action_summary": "Marcus answers steadily.", "estimated_screen_s": 5.0,
            },
        ],
    }
    payload["story_truth_sha256"] = compute_story_truth_sha256(payload)
    payload["dialogue_lock_sha256"] = compute_dialogue_lock_sha256(utts)
    imported = import_fs_handoff_project(payload, tmp_path / "cs_v4_proj", extra_world_rules=bible["world_rules"])
    imported_manifest = json.loads(Path(imported["shots_manifest"]).read_text(encoding="utf-8"))
    assert len(imported_manifest["shots"]) == 4
    assert imported_manifest["shots"][1].get("camera_craft_v4") == "profile_two_shot_standoff"
    assert imported_manifest["shots"][3].get("shot_craft") == "tight_single_clean_wall_anchor"
    for sh in imported_manifest["shots"]:
        assert "CHAR_" not in str(sh.get("camera_angle") or "")
        assert "CHAR_" not in str(sh.get("foreground_element") or "")
        assert "CHAR_" not in str((sh.get("blocking") or {}).get("spatial_anchor") or "")
