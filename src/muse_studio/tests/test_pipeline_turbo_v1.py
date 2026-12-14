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


def test_l103_autopilot_cmd_with_spec_env_propagates_spec_env(lane_autopilot):
    AP = lane_autopilot
    import sys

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
    # Pkg57 preserves editable beds until the separate full post-delivery prune.
    beds = {p.name for p in (wdir / "audio").glob("*.wav")}
    assert beds == {"scene_ambience.wav", "foley_sfx.wav"}
    assert not list((wdir / "audio" / "buses").glob("*.wav"))
    MasterAssembler.prune_assemble_scratch(out_mp4, remove_norm_clips=True)
    assert not list((wdir / "audio").rglob("*.wav"))
    assert out_mp4.is_file()


def test_gpt_sol_review_asr_name_and_ordinal_negatives_and_qc_version_bump(monkeypatch, tmp_path: Path):
    """Regressions for GPT Sol 6.1 review findings #2 and #7:
    - Proper names that appear in UK/US spelling map ("Mr. Grey") must NOT lose their capitalization
      or disappear from `meaning_guard` when `asr_currency_norm_v1` is ON.
    - Ordinals ("fourth tablet") must NOT collapse onto cardinals ("four tablets") outside calendar dates.
    - Calendar date equivalence ("November twenty-eighth" <-> "November 28th" <-> "November 28") still passes.
    - `QC_ENGINE_VERSION` is bumped past `"2026-11-26.10"` so previous `.10` QC caches invalidate cleanly.
    """
    from types import SimpleNamespace
    from muse_studio import cli
    from muse_studio.core.film_qc_engine import QC_ENGINE_VERSION

    rules = {"asr_currency_norm_v1": True}

    def _run_verify(expected: str, heard: str) -> dict:
        class _FakeModel:
            def transcribe(self, *_a, **_kw):
                words = [SimpleNamespace(word=w, start=i * 0.2, end=(i + 1) * 0.2, probability=0.95) for i, w in enumerate(heard.split())]
                return [SimpleNamespace(text=heard, words=words)], None

        monkeypatch.setattr(FilmQCEngine, "get_whisper_model", classmethod(lambda cls: _FakeModel()))
        return FilmQCEngine.verify_native_dialogue(tmp_path / "dummy.mp4", expected, max_wer=0.15, world_rules=rules)

    # Finding #2A: Omitting "Grey" from "Mr. Grey..." must FAIL NAME_MISSING even with asr_currency_norm_v1=True
    r_name_drop = _run_verify(
        "Mr. Grey, sign the papers before the hearing begins this morning.",
        "Mister, sign the papers before the hearing begins this morning.",
    )
    assert r_name_drop["passed"] is False, r_name_drop
    assert any("NAME_MISSING" in reason for reason in r_name_drop["meaning_guard"]["reasons"]), r_name_drop

    # Positive counterpart: "Mr. Grey" <-> "Mister Gray" still PASSES
    r_name_ok = _run_verify(
        "Mr. Grey, sign the papers before the hearing begins this morning.",
        "Mister Gray, sign the papers before the hearing begins this morning.",
    )
    assert r_name_ok["passed"] is True, r_name_ok

    # Finding #2B: "fourth tablet" (ordinal) vs "four tablets" (cardinal) must FAIL
    r_ord_drop = _run_verify(
        "Take the fourth tablet from the sealed bottle before breakfast this morning.",
        "Take the four tablets from the sealed bottle before breakfast this morning.",
    )
    assert r_ord_drop["passed"] is False, r_ord_drop
    assert any(
        "NUMBER_MISMATCH" in reason or "ORDINAL_MISMATCH" in reason
        for reason in r_ord_drop["meaning_guard"]["reasons"]
    ), r_ord_drop

    # Positive counterparts: ordinal-to-ordinal and calendar date equivalence still PASS
    r_ord_ok = _run_verify(
        "Take the fourth tablet from the sealed bottle before breakfast this morning.",
        "Take the 4th tablet from the sealed bottle before breakfast this morning.",
    )
    assert r_ord_ok["passed"] is True, r_ord_ok

    r_cal_ok = _run_verify(
        "Issued Friday, November twenty-eighth at ten-fourteen. Four days before his fall.",
        "Issued Friday, November 28 at 1014, four days before his fall.",
    )
    assert r_cal_ok["passed"] is True, r_cal_ok

    # Hundreds/thousands compound ordinals ("East One Hundred Twenty-First Street" <-> "East 121st Street",
    # "one hundred fourth" <-> "104th") must PASS while ordinal-to-cardinal ("104th" vs "104") still FAILS.
    r_121_ok = _run_verify(
        "Turn left onto East One Hundred Twenty-First Street near the clinic.",
        "Turn left onto East 121st Street near the clinic.",
    )
    assert r_121_ok["passed"] is True, r_121_ok

    r_104_ok = _run_verify(
        "File the one hundred fourth chart in the archive drawer today.",
        "File the 104th chart in the archive drawer today.",
    )
    assert r_104_ok["passed"] is True, r_104_ok

    r_104_bad = _run_verify(
        "File the one hundred fourth chart in the archive drawer today.",
        "File the 104 charts in the archive drawer today.",
    )
    assert r_104_bad["passed"] is False, r_104_bad

    r_203_ok = _run_verify(
        "Meet him on the two hundred and third floor before noon.",
        "Meet him on the 203rd floor before noon.",
    )
    assert r_203_ok["passed"] is True, r_203_ok

    r_100th_ok = _run_verify(
        "This marks the one hundredth audit report submitted this year.",
        "This marks the 100th audit report submitted this year.",
    )
    assert r_100th_ok["passed"] is True, r_100th_ok

    # Finding #7: QC_ENGINE_VERSION bumped past 2026-11-26.10 and invalidates .10 cache keys
    assert QC_ENGINE_VERSION == "2026-12-13.1"
    shot = {"shot_id": "S1", "dialogue": "Mr. Grey, sign the papers."}
    k_new = cli._qc_cache_key("sha1", shot, "fp1", 4.0)
    monkeypatch.setattr(cli, "QC_ENGINE_VERSION", "2026-11-26.10", raising=False)
    k_old = cli._qc_cache_key("sha1", shot, "fp1", 4.0)
    assert k_new != k_old


@needs_ffmpeg
def test_gpt_sol_review_low_disk_prune_preserves_normalized_clips_when_otio_enabled(tmp_path: Path, monkeypatch):
    """Regression for GPT Sol 6.1 review finding #6: low-disk early pruning must keep `normalized_clips/` when `otio_export_v1` is ON."""
    import shutil
    from collections import namedtuple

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
    Usage = namedtuple("Usage", ["total", "used", "free"])
    monkeypatch.setattr(shutil, "disk_usage", lambda _p: Usage(100 * 1024**3, 98 * 1024**3, 2 * 1024**3))

    out_mp4 = tmp_path / "out" / "master.mp4"
    rep = MasterAssembler.assemble_project(
        shots_manifest={"shots": [{"shot_id": "S1", "chapter_id": "CH01", "location": "LOC_A", "audio_mode": "NATIVE_DIALOGUE"}]},
        clip_paths_by_shot={"S1": raw},
        output_mp4=out_mp4,
        story_bible={"film_title": "OTIO Low Disk", "world_rules": {"assemble_fast_v1": True, "otio_export_v1": True}},
        export_stems=True,
    )
    assert rep["success"] is True and rep.get("otio"), rep
    norm_clips = list((out_mp4.parent / "_build_master" / "normalized_clips").glob("*.mp4"))
    assert norm_clips and all(p.is_file() for p in norm_clips), "normalized_clips must survive low-disk pruning for OTIO export"

