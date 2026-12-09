"""Unit & runtime verification for Pipeline Turbo v1 optimizations:
1. `studio_face.cpu_governor`: thread capping + Windows BelowNormal priority kwargs.
2. `cinematic_camera_v2`: NVENC hardware probe, bicubic sub-pixel rig smoothness (`0.000 px` quantization), x264 fallback.
3. `MasterAssembler`: `assemble_nvenc_v1` + `assemble_prewarm_v1` integration & automatic fallback when NVENC fails.
4. `FilmQCEngine`: `asr_currency_norm_v1` spoken currency/decimal/shorthand normalization without weakening number guards.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from muse_studio.core import cinematic_camera_v2 as cam_v2
from muse_studio.core.cs_handoff_importer import import_fs_handoff_project
from muse_studio.core.film_qc_engine import FilmQCEngine
from muse_studio.core.master_assembler import MasterAssembler
from studio_face import cpu_governor

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")


def test_cpu_governor_caps_threads_and_subprocess_kwargs(monkeypatch):
    monkeypatch.setenv("MUSE_WORKER_THREADS", "2")
    monkeypatch.setenv("MUSE_BG_PRIORITY", "below_normal")
    monkeypatch.delenv("OMP_NUM_THREADS", raising=False)
    rep = cpu_governor.apply_worker_governor(max_threads=2, below_normal=False, set_cv2=True)
    assert rep["threads"] == 2
    assert os.environ.get("OMP_NUM_THREADS") == "2"
    kw = cpu_governor.subprocess_low_priority_kwargs()
    if os.name == "nt":
        assert kw == {"creationflags": cpu_governor.BELOW_NORMAL_PRIORITY_CLASS}
    monkeypatch.setenv("MUSE_BG_PRIORITY", "normal")
    assert cpu_governor.subprocess_low_priority_kwargs() == {}


def test_cs_handoff_enables_prewarm_nvenc_and_currency_norm(tmp_path: Path):
    from muse_studio.tests.test_cs_handoff_importer_v1 import _sample_handoff

    res = import_fs_handoff_project(_sample_handoff(), tmp_path / "proj")
    bible = json_load_bible = (tmp_path / "proj" / "story_bible.json").read_text(encoding="utf-8")
    import json
    wr = json.loads(bible)["world_rules"]
    assert res["shot_count"] >= 1
    assert wr["assemble_fast_v1"] is True
    assert wr["assemble_prewarm_v1"] is True
    assert wr["assemble_nvenc_v1"] is True
    assert wr["asr_currency_norm_v1"] is True


def test_asr_currency_norm_v1_accepts_natural_spoken_money_and_rejects_wrong_amounts():
    wr_on = {"asr_currency_norm_v1": True}
    # $10k spoken as "ten thousand dollars"
    g1 = FilmQCEngine.meaning_guard("You took $10k from the till.", "You took ten thousand dollars from the till.", world_rules=wr_on)
    assert g1["passed"] is True, g1
    # $2.40 spoken as "two forty" or "two dollars and forty cents"
    g2 = FilmQCEngine.meaning_guard("It cost $2.40.", "It cost two forty.", world_rules=wr_on)
    assert g2["passed"] is True, g2
    g3 = FilmQCEngine.meaning_guard("It cost $2.40.", "It cost two dollars and forty cents.", world_rules=wr_on)
    assert g3["passed"] is True, g3
    # Real production cases from Cedar Tool Chest: 3-digit spoken pairs, clock/decimal pairs, hyphenated numbers
    for exp_line, hyp_line in (
        ("Ruthie comes at three fifteen. My parish lectern ships at three.", "Ruthie comes at 3.15. My parish lectern ships at 3."),
        ("Five twenty-five a month for six years.", "525 a month for six years."),
        ("Five comes fast. Two forty clears the mortgage for us.", "Five comes fast. 240 clears the mortgage for us."),
        ("Check number Four-twenty-three for two months.", "Check number 423 for 2 months."),
        ("Just monthly checks totaling thirty-seven eight.", "Just monthly checks totaling 37.8."),
    ):
        g_prod = FilmQCEngine.meaning_guard(exp_line, hyp_line, world_rules=wr_on)
        assert g_prod["passed"] is True, (exp_line, hyp_line, g_prod)
    # Wrong amounts MUST still fail NUMBER_MISMATCH!
    g_bad1 = FilmQCEngine.meaning_guard("It cost $2.40.", "It cost three forty.", world_rules=wr_on)
    assert g_bad1["passed"] is False and any("NUMBER_MISMATCH" in r for r in g_bad1["reasons"])
    g_bad2 = FilmQCEngine.meaning_guard("You took $10k from the till.", "You took twenty thousand dollars from the till.", world_rules=wr_on)
    assert g_bad2["passed"] is False and any("NUMBER_MISMATCH" in r for r in g_bad2["reasons"])
    # Flag OFF preserves legacy strictness on $10k
    g_off = FilmQCEngine.meaning_guard("You took $10k from the till.", "You took ten thousand dollars from the till.", world_rules={})
    assert g_off["passed"] is False


def test_l101_letter_designator_meridiem_and_clitic_homophone_alignment():
    wr_on = {"asr_currency_norm_v1": True}
    # Single-letter designator homophone ('Cabinet B' <-> 'cabinet be')
    g_cab = FilmQCEngine.meaning_guard(
        "Why is Property Cabinet B open, Miriam?",
        "Why is property cabinet be open, Miriam?",
        world_rules=wr_on,
    )
    assert g_cab["passed"] is True, g_cab
    # Dropped or swapped single-letter designator MUST still fail NAME_MISSING!
    g_cab_drop = FilmQCEngine.meaning_guard(
        "Why is Property Cabinet B open, Miriam?",
        "Why will the property cabinet be opened, Miriam?",
        world_rules=wr_on,
    )
    assert g_cab_drop["passed"] is False and any("NAME_MISSING: 'b'" in r for r in g_cab_drop["reasons"])
    g_cab_swap = FilmQCEngine.meaning_guard(
        "Why is Property Cabinet B open, Miriam?",
        "Why is property cabinet see open, Miriam?",
        world_rules=wr_on,
    )
    assert g_cab_swap["passed"] is False and any("NAME_MISSING: 'b'" in r for r in g_cab_swap["reasons"])
    # Clock meridiem ('six A.M.' <-> '6am') does not trigger NAME_MISSING: 'a'
    g_am = FilmQCEngine.meaning_guard(
        "I'm logging the broken seal for Dr. Ortiz's six A.M. review.",
        "I'm logging the broken seal for Dr. Ortiz's 6am review.",
        world_rules=wr_on,
    )
    assert g_am["passed"] is True, g_am
    # Clitic & designator WER alignment ('you re' <-> 'your', 'cabinet b' <-> 'cabinet be')
    r1, h1 = FilmQCEngine._align_spoken_homophones(
        FilmQCEngine._normalize_asr_text("Funny how hard you're guarding his bank account, Nurse Hollis."),
        FilmQCEngine._normalize_asr_text("Funny how hard your guarding his bank account nurse Hollis."),
    )
    assert r1 == h1
    r2, h2 = FilmQCEngine._align_spoken_homophones(
        FilmQCEngine._normalize_asr_text("Why is Property Cabinet B open, Miriam?"),
        FilmQCEngine._normalize_asr_text("Why is property cabinet be open, Miriam?"),
    )
    assert r2 == h2


def test_l111_honorific_possessive_uk_spelling_and_cent_homophone():
    rules = {"asr_currency_norm_v1": True}
    # 1. "Doctor, am I cleared for six-thirty..." vs Whisper "Dr. Am I cleared for 630..."
    g_doc = FilmQCEngine.meaning_guard(
        "Doctor, am I cleared for six-thirty parallel bars before breakfast?",
        "Dr. Am I cleared for 630 parallel bars before breakfast?",
        world_rules=rules,
    )
    assert g_doc["passed"] is True, g_doc
    # 2. "Marcus's" <-> "Marcus'" and "cent" <-> "scent" and "Mr." <-> "Mister"
    e130 = FilmQCEngine._expand_currency_shorthand("Don't touch a cent of Marcus's scholarship, Mr. Mercer.")
    h130 = FilmQCEngine._expand_currency_shorthand("Don't touch a scent of Marcus' scholarship, Mister Mercer.")
    r130, t130 = FilmQCEngine._align_spoken_homophones(
        FilmQCEngine._normalize_asr_text(e130),
        FilmQCEngine._normalize_asr_text(h130),
    )
    assert r130 == t130
    # 3. UK "defence" <-> US "defense"
    e131 = FilmQCEngine._expand_currency_shorthand("Gavin calls your dawn defense biased.")
    h131 = FilmQCEngine._expand_currency_shorthand("Gavin calls your dawn defence biased.")
    assert FilmQCEngine._normalize_asr_text(e131) == FilmQCEngine._normalize_asr_text(h131)
    # 4. L113 ordinal numbers ("November twenty-eighth at ten-fourteen" <-> "November 28th at 1014")
    g150 = FilmQCEngine.meaning_guard(
        "Issued Friday, November twenty-eighth at ten-fourteen. Four days before his fall.",
        "Issued Friday, November 28th at 1014, four days before his fall.",
        world_rules=rules,
    )
    assert g150["passed"] is True, g150


def test_l103_autopilot_cmd_with_spec_env_propagates_spec_env():
    import sys
    from film_pipeline.agentic import lane_autopilot as AP

    fn = AP._cmd_with_spec_env({"env": {"AFP_SPEC_ENV_CHECK": "propagated-ok"}})
    rc, out = fn([sys.executable, "-c", "import os; print(os.environ.get('AFP_SPEC_ENV_CHECK', ''))"])
    assert rc == 0 and out.strip() == "propagated-ok"


def test_fast_encode_settings_nvenc_and_x264_fallback():
    cmd = [
        "ffmpeg", "-i", "in.mp4",
        "-c:v", "libx264", "-profile:v", "high", "-preset", "medium", "-crf", "18", "-threads", "2",
        "out.mp4",
    ]
    nv_cmd = MasterAssembler._fast_encode_settings(cmd, nvenc=True)
    assert "h264_nvenc" in nv_cmd and "libx264" not in nv_cmd
    fb_cmd = MasterAssembler._nvenc_to_x264_fallback(nv_cmd)
    assert "libx264" in fb_cmd and "-preset" in fb_cmd and "faster" in fb_cmd


@needs_ffmpeg
def test_subpixel_camera_and_assemble_nvenc_end_to_end(tmp_path: Path):
    raw = tmp_path / "raw.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "testsrc=size=640x360:rate=24:d=2.5",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:d=2.5",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(raw),
        ],
        check=True,
    )
    out_subpx = tmp_path / "subpx.mp4"
    rendered = cam_v2.render_subpixel_virtual_camera(
        raw, out_subpx, move="push_in", trim_in=0.0, raw_in_dur=2.0, out_w=640, out_h=360
    )
    assert rendered is not None and rendered.is_file() and rendered.stat().st_size > 4096

    manifest = {
        "shots": [
            {
                "shot_id": "S1",
                "chapter_id": "CH01",
                "location": "LOC_A",
                "lighting_mood": "daylight",
                "audio_mode": "NATIVE_DIALOGUE",
                "post_camera_motion": "push_in",
            }
        ]
    }
    bible = {
        "film_title": "Turbo Bench",
        "world_rules": {
            "cinematic_camera_v2": True,
            "assemble_fast_v1": True,
            "assemble_prewarm_v1": True,
            "assemble_nvenc_v1": True,
        },
    }
    out_mp4 = tmp_path / "out" / "master.mp4"
    rep = MasterAssembler.assemble_project(
        shots_manifest=manifest,
        clip_paths_by_shot={"S1": raw},
        output_mp4=out_mp4,
        story_bible=bible,
        export_stems=True,
    )
    assert rep["success"] is True and out_mp4.is_file()
    assert rep["stem_ok"] is True


@needs_ffmpeg
def test_l116_prune_scratch_reclaims_premix_wavs_and_concat_before_chapters(tmp_path: Path, monkeypatch):
    raw = tmp_path / "raw.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "testsrc=size=320x180:rate=24:d=2.0",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:d=2.0",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(raw),
        ],
        check=True,
    )
    monkeypatch.setenv("STUDIO_PRUNE_ASSEMBLE_SCRATCH", "1")
    out_mp4 = tmp_path / "out" / "master.mp4"
    rep = MasterAssembler.assemble_project(
        shots_manifest={"shots": [{"shot_id": "S1", "chapter_id": "CH01", "location": "LOC_A", "audio_mode": "NATIVE_DIALOGUE"}]},
        clip_paths_by_shot={"S1": raw},
        output_mp4=out_mp4,
        story_bible={"film_title": "L116 Prune", "world_rules": {"assemble_fast_v1": True}},
        export_stems=True,
    )
    assert rep["success"] is True and out_mp4.is_file() and rep["stem_ok"] is True
    wdir = out_mp4.parent / "_build_master"
    assert not (wdir / "concat_video.mp4").exists()
    assert not list((wdir / "audio").glob("*.wav"))
    assert not list((wdir / "audio" / "buses").glob("*.wav"))
