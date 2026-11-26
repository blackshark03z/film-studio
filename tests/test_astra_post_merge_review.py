"""Regression tests for all 16 post-implementation gpt-6.2-astra review findings (2026-11-26)."""
from __future__ import annotations

import argparse
import importlib.util
import json
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from types import SimpleNamespace

from film_pipeline.agentic import kf_check as KC
from film_pipeline.agentic.lane_autopilot import Ctx
from muse_studio.cli import cmd_deliver
from muse_studio.core import causal_state as CS
from muse_studio.core import plate_gate as PG
from muse_studio.core import story_fact_audit as SFA
from muse_studio.core.delivery_packager import DeliveryPackager
from muse_studio.core.film_qc_engine import FilmQCEngine
from muse_studio.core.master_assembler import MasterAssembler
from muse_studio.core.screenplay_compiler import ScreenplayCompiler


# 1. HIGH: kf_check.axis_plan honours shot.blocking.marks over default axis_gaze
def test_kf_check_axis_plan_honours_blocking_marks_over_default_gaze():
    chars = [
        {"id": "CHAR_ANDRE", "name": "Andre", "axis_gaze": "looking screen-left"},    # default: right side
        {"id": "CHAR_BRYCE", "name": "Bryce", "axis_gaze": "looking screen-right"},   # default: left side
    ]
    shot = {
        "shot_id": "S_BRIDGE",
        "is_multi_person": True,
        "characters_present": ["CHAR_ANDRE", "CHAR_BRYCE"],
        "blocking": {
            "marks": {
                "CHAR_ANDRE": {"side": "left", "depth": "mid"},
                "CHAR_BRYCE": {"side": "right", "depth": "mid"},
            }
        },
    }
    faces = [
        {"cx": 0.25, "hr": 0.25, "score": 0.9, "cos": {"CHAR_ANDRE": 0.8, "CHAR_BRYCE": 0.1}},
        {"cx": 0.75, "hr": 0.25, "score": 0.9, "cos": {"CHAR_BRYCE": 0.8, "CHAR_ANDRE": 0.1}},
    ]
    res = KC.judge_kf(shot, chars, faces)
    assert res["items"]["axis"]["status"] == KC.PASS, res
    assert res["verdict"] == KC.PASS, res
    # Same-side marks at two depths must return AXIS_NO_PLAN instead of falling back to axis_gaze
    same_side = {
        **shot,
        "blocking": {"marks": {"CHAR_ANDRE": {"side": "left", "depth": "front"}, "CHAR_BRYCE": {"side": "left", "depth": "back"}}},
    }
    res_same = KC.judge_kf(same_side, chars, [
        {"cx": 0.25, "hr": 0.28, "score": 0.9, "cos": {"CHAR_ANDRE": 0.8, "CHAR_BRYCE": 0.1}},
        {"cx": 0.35, "hr": 0.18, "score": 0.9, "cos": {"CHAR_BRYCE": 0.8, "CHAR_ANDRE": 0.1}},
    ])
    assert res_same["items"]["axis"]["status"] == KC.NOT_RUN and res_same["verdict"] == KC.PASS


# 2 & 11. HIGH + MEDIUM: meaning_guard catches tens-word swaps, 1<->11 swaps, reordered numbers, and moved negation
# while keeping punctuation/number-spelling equivalences at WER 0
@pytest.mark.parametrize("expected, heard, reason", [
    ("Pay twenty one dollars right now.", "Pay fifty one dollars right now.", "NUMBER_MISMATCH"),
    ("Pay 20 today and 50 tomorrow.", "Pay 50 today and 20 tomorrow.", "NUMBER_MISMATCH"),
    ("Please pay 1 today and 11 tomorrow.", "Please pay 11 today and 1 tomorrow.", "NUMBER_MISMATCH"),
    ("Read 1 before the bell and 11 after.", "Read one one before the bell and one after.", "NUMBER_MISMATCH"),
    ("Pay 1 and 11.", "Pay one one and one.", "NUMBER_MISMATCH"),
    ("Do not open the box but do close the door.", "Do open the box but do not close the door.", "NEGATION_MISMATCH"),
    ("I will not pay him today, but I will pay her tomorrow.",
     "I will pay him today, but I will not pay her tomorrow.", "NEGATION_MISMATCH"),
    ("No, I will go.", "No. I will go.", None),
    ("Not 20, but 50.", "Not twenty, but fifty.", None),
    ("Two for one.", "Two for one. Two for one.", None),
    ("One out of ten.", "One out of ten. One out of ten.", None),
    ("Two for one.", "Two for one. Three for one.", "NUMBER_MISMATCH"),
    ("Give me two days to pay the rent.", "Give me two days to pay the rent. Give me more days to pay the rent.", "NUMBER_MISMATCH"),
])
def test_meaning_guard_tens_swap_reordered_numbers_and_moved_negation(expected, heard, reason):
    res = FilmQCEngine.meaning_guard(expected, heard)
    if reason is None:
        assert res["passed"], res
    else:
        assert not res["passed"] and any(r.startswith(reason) for r in res["reasons"]), res


# 3 & 12. HIGH + MEDIUM: story_fact_audit ignores unrendered text / missing-duration cards and prevents $50 -> $500 leak
def test_story_fact_audit_only_credits_rendered_cards_and_exact_waivers():
    shots = [
        {"shot_id": "S1", "narration": "Pay within 30 days.", "audio_mode": "SILENT_ACTION", "super_text": "30 days"},
        {"shot_id": "S2", "narration": "Or lose the 80 acres.", "audio_mode": "SILENT_ACTION",
         "scene_card_overlay": "80 ACRES"},  # missing duration -> not assumed rendered
        {"shot_id": "S2B", "narration": "Within 14 days.", "audio_mode": "SILENT_ACTION",
         "scene_card_overlay": "14 DAYS", "target_trim_duration_s": 0.4},
        {"shot_id": "S3", "narration": "We paid $50 and $500.", "audio_mode": "SILENT_ACTION",
         "story_fact_waivers": {"$50": "petty cash"}},
    ]
    res = SFA.audit(shots)
    by_text = {f["text"]: f["status"] for f in res["facts"]}
    assert by_text["30 days"] == "MISSING_CARRIER"
    assert by_text["80 acres"] == "MISSING_CARRIER"
    assert by_text["14 days"] == "MISSING_CARRIER"
    assert by_text["$50"] == "WAIVED"
    assert by_text["$500"] == "MISSING_CARRIER"


def test_story_fact_audit_honours_metrics_trim_window_and_locked_super_text(tmp_path: Path):
    proj = tmp_path / "proj_lock"
    (proj / "MASTER_OUTPUT").mkdir(parents=True)
    (proj / "final").mkdir()
    (proj / "final" / "src.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nPay in 30 days.\n", encoding="utf-8")
    (proj / "shots_manifest.json").write_text(json.dumps({
        "shots": [{"shot_id": "S1", "narration": "Pay in 30 days.", "audio_mode": "SILENT_ACTION",
                   "scene_card_overlay": "30 DAYS", "target_trim_duration_s": 3.0}]
    }), encoding="utf-8")
    # 0.55s QC trim (< 0.6s assembler card floor) -> card not rendered -> MISSING_CARRIER
    (proj / "qc_audit_report.json").write_text(json.dumps({
        "per_shot_qc": {"S1": {"metrics": {"trim_window": {"trim_in_s": 0.0, "trim_out_s": 0.55}}}}
    }), encoding="utf-8")
    rep1 = SFA.audit_project(proj)
    assert rep1["missing_high"] == 1
    # Locked master rendered "3 DAYS", manifest later edited to "30 DAYS" -> audit uses locked "3 DAYS" -> 30 days missing
    (proj / "MASTER_OUTPUT" / "master_lock.json").write_text(json.dumps({
        "super_log": [{"shot_id": "S1", "kind": "card", "text": "3 DAYS", "t0_s": 0.25, "t1_s": 2.0}]
    }), encoding="utf-8")
    rep2 = SFA.audit_project(proj)
    assert rep2["missing_high"] == 1
    # Malformed lock at MASTER_OUTPUT -> lock_error set and card NOT credited
    (proj / "MASTER_OUTPUT" / "master_lock.json").write_text("{bad json", encoding="utf-8")
    rep3 = SFA.audit_project(proj)
    assert rep3.get("lock_error") and rep3["missing_high"] == 1
    # Custom exports/master_lock.json (MASTER_OUTPUT removed) -> discovered and enforced
    (proj / "MASTER_OUTPUT" / "master_lock.json").unlink()
    (proj / "exports").mkdir()
    (proj / "exports" / "master_lock.json").write_text(json.dumps({
        "master_mp4": "delivered.mp4",
        "super_log": [{"shot_id": "S1", "kind": "card", "text": "3 DAYS", "t0_s": 0.25, "t1_s": 2.0}]
    }), encoding="utf-8")
    rep4 = SFA.audit_project(proj)
    assert rep4["missing_high"] == 1
    # Malformed card row missing shot_id invalidates the whole lock
    (proj / "exports" / "master_lock.json").write_text(json.dumps({
        "master_mp4": "delivered.mp4",
        "super_log": [
            {"shot_id": "S1", "kind": "card", "text": "30 DAYS"},
            {"kind": "card", "text": "ORPHAN"},
        ]
    }), encoding="utf-8")
    rep5 = SFA.audit_project(proj)
    assert rep5.get("lock_error") and rep5["missing_high"] == 1
    # --master pointing to older.mp4 when lock names delivered.mp4 -> lock_error and 0 cards credited
    older = proj / "exports" / "older.mp4"
    older.write_bytes(b"mp4")
    (proj / "exports" / "master_lock.json").write_text(json.dumps({
        "master_mp4": "delivered.mp4",
        "super_log": [{"shot_id": "S1", "kind": "card", "text": "30 DAYS"}]
    }), encoding="utf-8")
    rep6 = SFA.audit_project(proj, master_path=older)
    assert rep6.get("lock_error") and rep6["missing_high"] == 1
    # Strict schema fuzz on _resolve_lock_cards (blank text, missing kind, padded name, numeric sha256, float/null size)
    import hashlib
    delivered = proj / "exports" / "delivered.mp4"
    delivered.write_bytes(b"mp4")
    valid_row = {"kind": "card", "shot_id": "S1", "text": "30 DAYS"}
    base_lock = {
        "master_mp4": "delivered.mp4",
        "size_bytes": 3,
        "sha256": hashlib.sha256(b"mp4").hexdigest(),
        "super_log": [valid_row],
    }
    (proj / "exports" / "master_lock.json").write_text(json.dumps(base_lock), encoding="utf-8")
    assert SFA._resolve_lock_cards(proj, delivered) == ({"S1": "30 DAYS"}, None)
    for bad_delta in (
        {"super_log": [valid_row, {"kind": "card", "shot_id": "S2", "text": "   "}]},
        {"super_log": [valid_row, {}]},
        {"master_mp4": " delivered.mp4 "},
        {"sha256": 12},
        {"size_bytes": 3.9},
        {"size_bytes": None},
    ):
        (proj / "exports" / "master_lock.json").write_text(json.dumps({**base_lock, **bad_delta}), encoding="utf-8")
        cards_out, err_out = SFA._resolve_lock_cards(proj, delivered)
        assert cards_out == {} and err_out, bad_delta


# 4. HIGH: _null_residual_db rejects a truncated master (duration mismatch > tolerance)
def test_null_residual_rejects_truncated_master(tmp_path: Path):
    def _tone(path: Path, dur: float) -> Path:
        subprocess.run(
            ["ffmpeg", "-y", "-f", "lavfi", "-i", f"sine=frequency=440:duration={dur}",
             "-ar", "48000", "-ac", "2", str(path)],
            check=True, capture_output=True,
        )
        return path

    ref = _tone(tmp_path / "master_short.wav", 1.0)
    dlg = _tone(tmp_path / "dlg_full.wav", 4.0)
    me = tmp_path / "me_full.wav"
    subprocess.run(
        ["ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo:d=4.0", str(me)],
        check=True, capture_output=True,
    )
    res_db = MasterAssembler._null_residual_db(ref, [dlg, me])
    assert res_db is not None and res_db > -5.0, res_db


# 5. HIGH: tools/story_fact_audit.py refuses --out pointing to bible's source_srt_path
def test_story_fact_cli_refuses_overwriting_discovered_source_srt(tmp_path: Path):
    ext_srt = tmp_path / "ext" / "English.srt"
    ext_srt.parent.mkdir(parents=True)
    ext_srt.write_text("1\n00:00:01,000 --> 00:00:02,000\nKeep me safe.\n", encoding="utf-8")
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "story_bible.json").write_text(json.dumps({"source_srt_path": str(ext_srt)}), encoding="utf-8")
    (proj / "shots_manifest.json").write_text(json.dumps({"shots": []}), encoding="utf-8")

    spec = importlib.util.spec_from_file_location(
        "sfa_cli", Path(__file__).resolve().parents[1] / "tools" / "story_fact_audit.py"
    )
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    with pytest.raises(SystemExit):
        tool.main([str(proj), "--out", str(ext_srt)])
    # Also guard bible source_srt_path when an explicit --srt excerpt is supplied
    excerpt = tmp_path / "ext" / "excerpt.srt"
    excerpt.write_text("1\n00:00:01,000 --> 00:00:02,000\nExcerpt.\n", encoding="utf-8")
    with pytest.raises(SystemExit):
        tool.main([str(proj), "--srt", str(excerpt), "--out", str(ext_srt)])
    assert "Keep me safe." in ext_srt.read_text(encoding="utf-8")


# 6. MEDIUM: CapCut draft preserves dissolve timing and emits transition materials without A/V drift
def test_capcut_draft_preserves_dissolve_timing_and_transitions(tmp_path: Path):
    c1 = tmp_path / "c1.mp4"
    c2 = tmp_path / "c2.mp4"
    for p in (c1, c2):
        p.write_bytes(b"00")
    draft = DeliveryPackager.export_capcut_draft_project(
        output_mp4=tmp_path / "master.mp4",
        clip_segments=[
            {"path": c1, "start_s": 0.0, "duration_s": 3.0, "ov_in_s": 0.0, "ov_out_s": 0.4},
            {"path": c2, "start_s": 2.6, "duration_s": 3.0, "ov_in_s": 0.4, "ov_out_s": 0.0},
        ],
    )
    dc = json.loads((draft / "draft_content.json").read_text(encoding="utf-8"))
    assert dc["duration"] == 5_600_000
    assert len(dc["materials"]["transitions"]) == 1
    assert dc["materials"]["transitions"][0]["duration"] == 400_000
    segs = [t for t in dc["tracks"] if t["type"] == "video"][0]["segments"]
    assert segs[0]["target_timerange"] == {"start": 0, "duration": 2_600_000}
    assert segs[1]["target_timerange"] == {"start": 2_600_000, "duration": 3_000_000}


# 7, 8, 9. MEDIUM: custom --output master lock + pruned clips deliver cleanly; blocked rebuild removes stale promos
def test_custom_master_deliver_without_norm_clips_and_stale_promo_cleanup(tmp_path: Path):
    def _clip(path: Path, rgb: tuple[int, int, int], dur: float) -> Path:
        hex_c = f"0x{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}"
        subprocess.run(
            ["ffmpeg", "-y", "-f", "lavfi", "-i", f"color=c={hex_c}:s=640x360:r=24:d={dur}",
             "-f", "lavfi", "-i", f"sine=frequency=330:duration={dur}",
             "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(path)],
            check=True, capture_output=True,
        )
        return path

    proj = tmp_path / "proj"
    proj.mkdir()
    bible = {"film_title": "Quiet Ground", "world_rules": {"audio_policy": "no music"}}
    manifest = {
        "shots": [
            {"shot_id": "S1", "transition_out": "dissolve", "audio_mode": "NATIVE_DIALOGUE"},
            {"shot_id": "S2", "is_climax_closeup": True, "transition_in": "dissolve", "audio_mode": "NATIVE_DIALOGUE"},
        ]
    }
    (proj / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    (proj / "shots_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    c1 = _clip(tmp_path / "S1.mp4", (40, 200, 40), 2.6)
    c2 = _clip(tmp_path / "S2.mp4", (200, 40, 40), 2.6)

    custom_out = tmp_path / "custom_dir" / "cut_v2.mp4"
    rep = MasterAssembler.assemble_project(
        manifest, {"S1": c1, "S2": c2}, custom_out, story_bible=bible,
        with_titles=False, export_stems=True, build_promo_kit=True, enable_film_grain=False, dissolve_s=0.4,
    )
    assert rep["promo_kit"] is not None
    # Prune normalized_clips so deliver must use master_timeline + custom_out's adjacent lock (#7 + #8)
    for f in (custom_out.parent / f"_build_{custom_out.stem}" / "normalized_clips").glob("*.mp4"):
        f.unlink()
    rc = cmd_deliver(argparse.Namespace(project_dir=str(proj), master=str(custom_out)))
    assert rc == 0
    assert (custom_out.parent / "DELIVERY_KIT" / "trailer_1080p.mp4").is_file()

    # Re-assemble with export_stems=False and build_promo_kit=True -> stem gate blocks promos & removes stale promos (#9)
    rep2 = MasterAssembler.assemble_project(
        manifest, {"S1": c1, "S2": c2}, custom_out, story_bible=bible,
        with_titles=False, export_stems=False, build_promo_kit=True, enable_film_grain=False,
    )
    assert rep2["promo_kit"] is None
    assert not (custom_out.parent / "DELIVERY_KIT" / "trailer_1080p.mp4").exists()


# 10, 13, 15. MEDIUM + LOW: compiler preserves beat takes, speaker_id, enforce_speaker_lip_qc; clause-wise lock rule
def test_compiler_preserves_takes_speaker_lip_fields_and_clause_lock_rule(tmp_path: Path):
    assert CS._is_global_locked_rule("The camera never moves. Do not cut without a motivated reason.") is True
    assert CS._is_global_locked_rule("The camera never moves, and do not cut without a motivated reason.") is True
    assert CS._is_global_locked_rule("no camera move without a motivating action (post camera motion stays off on locked-off shots)") is False
    assert CS.beat_generability({"generability": {"level": "GREEN", "takes": 1}}, multi_action=True)["takes"] == 1

    bible = {
        "project_title": "p",
        "film_title": "Quiet Ground",
        "world_rules": {"audio_policy": "no music"},
        "characters": [{"id": "CHAR_A", "name": "Andre", "anchor_image": "a.png", "look_verbatim": "A farmer."}],
        "locations": [{"id": "LOC_Y", "name": "Yard", "look_verbatim": "A yard."}],
    }
    beats = [{
        "beat_id": "B1", "chapter_id": "CH01", "location": "LOC_Y", "characters_present": ["CHAR_A"],
        "speaker": "Andre", "speaker_id": "CHAR_A", "enforce_speaker_lip_qc": True,
        "dialogue": "I'll take it.", "action_summary": "Andre speaks.",
        "generability": {"level": "GREEN", "reason": "single speaker", "takes": 2},
    }]
    (tmp_path / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    (tmp_path / "beats.json").write_text(json.dumps(beats), encoding="utf-8")
    _, _, man = ScreenplayCompiler.compile_project_dir(tmp_path)
    shot = man["shots"][0]
    assert shot["generability"]["takes"] == 2
    assert shot["speaker_id"] == "CHAR_A"
    assert shot["enforce_speaker_lip_qc"] is True
    dummy = SimpleNamespace(manifest_shot=lambda _sid: shot, video={"S1": {"rejected": []}})
    assert Ctx._variant_ok(dummy, "S1") is True


# 14 & 16. MEDIUM + LOW: retire_predated_stills respects flag_on=False; reverse_plate rejects corrupt PNG without master
def test_retire_respects_flag_off_and_reverse_plate_checks_corrupt_image(tmp_path: Path):
    # #16: corrupt reverse plate > 5 KB with no master plate
    setups = tmp_path / "setups"
    setups.mkdir()
    bad_rev = setups / "LOC_BARN__reverse_plate.png"
    bad_rev.write_bytes(b"not_a_png" * 1000)
    res_rev = PG.reverse_plate(setups, "LOC_BARN")
    assert res_rev["ok"] is False and res_rev["reason"] == "unreadable"

    # #14: retire_predated_stills --apply must not unbind when blocking_v1 is False
    proj = tmp_path / "proj_ret"
    (proj / "assets" / "keyframes").mkdir(parents=True)
    (proj / "story_bible.json").write_text(json.dumps({"world_rules": {"blocking_v1": False}}), encoding="utf-8")
    (proj / "shots_manifest.json").write_text(json.dumps({
        "shots": [{"shot_id": "S1", "beat_id": "B1", "keyframe_key": "K_NEW",
                   "blocking": {"warnings": ["BLOCKING_STILL_PREDATES"]}}]
    }), encoding="utf-8")
    idx_p = proj / "assets" / "keyframes" / "keyframes_index.json"
    idx_p.write_text(json.dumps({"S1": "old.png"}), encoding="utf-8")

    spec = importlib.util.spec_from_file_location(
        "retire_tool", Path(__file__).resolve().parents[1] / "tools" / "retire_predated_stills.py"
    )
    rtool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rtool)
    assert rtool.main([str(proj), "--apply"]) == 0
    assert json.loads(idx_p.read_text(encoding="utf-8")) == {"S1": "old.png"}


def test_extract_clip_face_boxes_does_not_clamp_to_half_master_duration(tmp_path: Path):
    seen_ss: list[str] = []
    real_run = subprocess.run

    def spy(cmd, *a, **k):
        if isinstance(cmd, list) and "-ss" in cmd:
            seen_ss.append(cmd[cmd.index("-ss") + 1])
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    with patch.object(DeliveryPackager, "_probe_video_info", return_value=(100.0, 1920, 1080)), \
         patch("subprocess.run", side_effect=spy):
        DeliveryPackager.extract_clip_face_boxes(tmp_path / "master.mp4", sample_ts=81.0)
    assert seen_ss == ["81.00"]


def test_m3_boundary_parity_between_autopilot_and_muse_helpers(tmp_path: Path):
    from film_pipeline.agentic import lane_autopilot as AP
    from film_pipeline.agentic import lane_jobs
    from muse_studio.core import design_check, design_stills, job_dir, preprod_review, ref_pack as rp, take_chaining as tc

    assert rp.MAX_STILL_REFS == job_dir.STILL_MAX_REFS == lane_jobs.STILL_MAX_REFS == 4

    proj = tmp_path / "proj"
    (proj / "assets" / "setups").mkdir(parents=True)
    (proj / "assets" / "anchors").mkdir(parents=True)
    (proj / "assets" / "setups" / "KF_S1.png").write_bytes(b"kf1-bytes")
    (proj / "assets" / "anchors" / "CHAR_A.png").write_bytes(b"anchor-bytes")

    (proj / "design_stills.json").write_text(json.dumps({
        "version": 1,
        "items": [{
            "shot_id": "KF_S1",
            "design_kind": "plate",
            "kf_id": "KF_S1",
            "compiled_prompt": "16:9 room scene",
            "aspect_ratio": "16:9",
            "extra_refs": ["assets/anchors/CHAR_A.png"],
            "design_target": "assets/setups/KF_S1.png",
        }],
    }), encoding="utf-8")

    shot = {
        "shot_id": "S1",
        "compiled_prompt": "16:9 video shot",
        "duration_s": 10.0,
        "audio_mode": "NATIVE_DIALOGUE",
        "dialogue": "Hello there.",
        "speaker": "CHAR_A",
        "first_frame_path": "assets/setups/KF_S1.png",
        "extra_refs": ["assets/anchors/CHAR_A.png"],
        "order": 1,
        "chain": {"decision": "NONE", "prev_shot_id": None},
    }
    shot2 = {
        "shot_id": "S2",
        "compiled_prompt": "16:9 follow shot",
        "duration_s": 10.0,
        "audio_mode": "SILENT_ACTION",
        "dialogue": None,
        "speaker": None,
        "first_frame_path": "assets/setups/KF_S1.png",
        "extra_refs": [],
        "order": 2,
        "chain": {"decision": "CHAIN", "prev_shot_id": "S1"},
    }
    (proj / "shots_manifest.json").write_text(json.dumps({"shots": [shot, shot2]}), encoding="utf-8")

    assert AP._load_design_items(proj) == design_stills.load_design_items(proj)
    assert AP._design_fingerprint(proj, "KF_S1") == design_check.render_fingerprint(
        design_check.resolve_paths(proj, design_stills.load_design_items(proj)["KF_S1"]), False
    )
    assert AP._design_fingerprint(proj, "S1") == design_check.render_fingerprint(
        design_check.resolve_paths(proj, shot), False
    )
    assert AP.take_chaining.chain_dependencies([shot2, shot]) == tc.chain_dependencies([shot2, shot])
    assert AP.keyframes_block(proj) == preprod_review.keyframes_block(proj) == ""
    (proj / "PREPROD_REVIEW.json").write_text(
        json.dumps({"keyframes_blocked": True, "summary": {"hard_open": 2}}), encoding="utf-8"
    )
    assert AP.keyframes_block(proj) == preprod_review.keyframes_block(proj)


def test_kf_check_reference_set_and_params(tmp_path: Path):
    import cv2
    import film_pipeline.drama.autoqc as autoqc
    from film_pipeline.agentic import kf_check
    from muse_studio.core.keyframe_composer import KeyframeComposer as KC
    from muse_studio.tests import ref_pack_fixture as F

    proj = F.make_project(tmp_path, rules={"ref_pack_v2": True})
    for _ in range(4):
        bible = json.loads((proj / "story_bible.json").read_text(encoding="utf-8"))
        manifest = json.loads((proj / "shots_manifest.json").read_text(encoding="utf-8"))
        anchors, setups = proj / "assets" / "anchors", proj / "assets" / "setups"
        ids = [i.kf_id for i in KC.plan_missing_character_turnarounds(bible, anchors, manifest=manifest)]
        ids += [i.kf_id for i in KC.plan_missing_location_plates(bible, setups, manifest=manifest)]
        if not ids:
            break
        for n, kf_id in enumerate(ids):
            where = anchors if kf_id.startswith("CHAR_") else setups
            F.png(where / f"{kf_id}.png", seed=100 + n)

    assert "ref_set" not in kf_check.PARAMS
    bible = json.loads((proj / "story_bible.json").read_text(encoding="utf-8"))

    class Box:
        score = 1.0

    def fake_detect(img, min_score=0.5):
        return [Box()] if img is not None else []

    real = (autoqc.detect_faces, autoqc.face_embedding)
    autoqc.detect_faces = fake_detect
    autoqc.face_embedding = lambda img, box: [1.0]
    try:
        reads = []
        orig = cv2.imread
        cv2.imread = lambda p, *a: (reads.append(Path(p).name), orig(p, *a))[1]
        try:
            kf_check.reference_embeddings(proj, bible["characters"][:1], ref_pack_v2=False)
            off = list(reads)
            reads.clear()
            kf_check.reference_embeddings(proj, bible["characters"][:1], ref_pack_v2=True)
            on = list(reads)
        finally:
            cv2.imread = orig
    finally:
        autoqc.detect_faces, autoqc.face_embedding = real
    assert off == ["CHAR_ANDRE.png"]
    assert on[0] == "CHAR_ANDRE__front_neutral.png" and "CHAR_ANDRE__profile.png" not in on


def test_astra_delta_fixes_autopilot_bridge_and_falsy_face_gate(tmp_path: Path):
    from contextlib import ExitStack
    from film_pipeline.agentic import lane_autopilot as AP
    from muse_studio.core import take_chaining as tc
    from muse_studio.core.film_qc_engine import FilmQCEngine as QC

    # 1 & 2. Unannotated shots parity with take_chaining.chain_dependencies (no subprocess needed)
    unannotated = [
        {"shot_id": "S1", "order": 1, "chapter_id": "CH01", "location": "L1", "characters_present": ["A"], "shot_role": "dialogue"},
        {"shot_id": "S2", "order": 2, "chapter_id": "CH01", "location": "L1", "characters_present": ["A"], "shot_role": "dialogue"},
        {"shot_id": "S3", "order": 3, "chapter_id": "CH01", "location": "L1", "characters_present": ["A"], "shot_role": "reaction_or_action"},
        {"shot_id": "S4", "order": 4, "chapter_id": "CH01", "location": "L1", "characters_present": ["A"], "shot_role": "dialogue"},
        {"shot_id": "S5", "order": 5, "chapter_id": "CH01", "location": "L1", "characters_present": ["A"], "shot_role": "dialogue",
         "continuity": {"scene_key": ["CH01", "L1", None], "characters": {"A": {"wet": "soaked"}}}},
    ]
    assert AP.take_chaining.chain_dependencies(unannotated) == tc.chain_dependencies(unannotated)

    # 3. refresh fails closed on rc != 0 (even with {"applied": []}) and on empty/malformed output on rc == 0
    r_err = AP.take_chaining.refresh(tmp_path, cmd=lambda argv: (1, '{"applied": []}'))
    assert "error" in r_err and r_err["error"].startswith("EXIT_1")
    r_bad = AP.take_chaining.refresh(tmp_path, cmd=lambda argv: (0, "not-json"))
    assert "error" in r_bad and r_bad["error"].startswith("MALFORMED_OUTPUT")
    for payload in ('{"status": "ok"}', '{"applied": [], "waiting": 1}', '{"applied": [1], "waiting": []}'):
        r_shape = AP.take_chaining.refresh(tmp_path, cmd=lambda argv, p=payload: (0, p))
        assert "error" in r_shape and r_shape["error"].startswith("MALFORMED_OUTPUT")
    r_ok = AP.take_chaining.refresh(tmp_path, cmd=lambda argv: (0, '{"applied": ["S2"], "waiting": []}'))
    assert r_ok == {"applied": ["S2"], "waiting": []}

    # 4. unreadable existing ref fails closed to "" instead of silently omitting ref from digest
    proj = tmp_path / "p"
    (proj / "assets").mkdir(parents=True)
    ref = proj / "assets" / "ref.png"
    ref.write_bytes(b"img")
    (proj / "shots_manifest.json").write_text(json.dumps({"shots": [{
        "shot_id": "S1", "compiled_prompt": "p", "first_frame_path": "assets/ref.png", "extra_refs": [],
    }]}), encoding="utf-8")
    real_open = open
    def fail_open(p, *a, **kw):
        if Path(p) == ref:
            raise PermissionError("locked")
        return real_open(p, *a, **kw)
    with patch("builtins.open", side_effect=fail_open):
        assert AP._design_fingerprint(proj, "S1") == ""

    # 5. face_gate=False does not crash Gate 3E wardrobe check
    with ExitStack() as s:
        for m in ("analyze_temporal_motion_and_freeze", "analyze_optical_flow",
                  "analyze_actor_visual_consistency", "analyze_audio_signal_and_lipsync",
                  "detect_stray_speech", "analyze_spatial_continuity", "detect_hard_cuts"):
            s.enter_context(patch.object(QC, m, return_value={}))
        s.enter_context(patch.object(QC, "probe_clip", return_value=({"duration": 8, "size_bytes": 200000, "width": 1920, "height": 1080}, None)))
        s.enter_context(patch.object(QC, "verify_full_decode", return_value=(True, "")))
        res = QC.evaluate_generated_clip(tmp_path / "dummy.mp4", {"face_gate": False})
        assert res["verdict"] in ("PASS", "REJECT")


def test_phase_b_fixes_batch_receipt_string_failed_shots_and_reconcile(tmp_path: Path):
    import sqlite3
    from film_pipeline.agentic import lane_autopilot as AP, lane_intake as LI, lane_jobs as LJ

    # 1. _normalize_batch_group: canonical slot resolution for failed_shots/failed_keyframes; fail closed on malformed
    req_map = {"r508": "S508", "r509": "S509"}
    assert LI._normalize_batch_group(
        "failed_shots", ["S508", {"slot_id": "S509"}], valid_slots={"S508", "S509"}, req_to_slot=req_map,
    ) == [{"slot_id": "S508"}, {"slot_id": "S509"}]
    assert LI._normalize_batch_group(
        "failed_shots", [{"request_id": "r508"}], valid_slots={"S508", "S509"}, req_to_slot=req_map,
    ) == [{"request_id": "r508"}]
    assert LI._normalize_batch_group("failed_keyframes", ["KF_S1"], valid_slots={"KF_S1"}) == [{"slot_id": "KF_S1"}]
    for bad in (
        ("shots", ["S508"]),
        ("failed_shots", [""]),
        ("failed_shots", [" S508 "]),
        ("failed_shots", [123]),
        ("failed_shots", ["UNKNOWN_SLOT"]),
        ("failed_shots", ["S508", "S508"]),
        ("failed_shots", ["S508", {"slot_id": "S508"}]),
        ("failed_shots", [{"slot_id": 123}]),
        ("failed_shots", [{"slot_id": None, "request_id": "r508"}]),
        ("failed_shots", [{"slot_id": "S508", "request_id": None}]),
        ("failed_shots", [{"slot_id": ""}]),
        ("failed_shots", [{"slot_id": " S508 "}]),
        ("failed_shots", [{}]),
        ("failed_shots", [{"request_id": 123}]),
        ("failed_shots", [{"request_id": "r_unknown"}]),
        ("failed_shots", [{"slot_id": "S508", "request_id": "r509"}]),
        ("failed_shots", ["S508", {"request_id": "r508"}]),
        ("failed_shots", [{"request_id": "r508"}, "S508"]),
    ):
        assert LI._normalize_batch_group(
            bad[0], bad[1], valid_slots={"S508", "S509"}, req_to_slot=req_map,
        ) is None, f"expected malformed for {bad!r}"

    # 2. _batch_entries holds unknown/duplicate/non-str failed_shots across ALL children and reads staged copies
    bdir = tmp_path / "c4435e3cc474"
    vc = bdir / "verified_clips"
    vc.mkdir(parents=True)
    br = vc / "batch_receipt.json"
    br.write_text(json.dumps({
        "batch_id": "c4435e3cc474",
        "shots": [{"slot_id": "S509", "request_id": "r509", "shot_id": "S509", "sha256": "a" * 64}],
        "failed_shots": ["S508"],
    }), encoding="utf-8")
    ev = SimpleNamespace(batch_dir=bdir, batch_receipts=[br])
    e508, p508 = LI._batch_entries(ev, {"slot_id": "S508", "request_id": "r508"}, valid_slots={"S508", "S509"}, req_to_slot=req_map)
    assert p508 == "" and len(e508) == 1 and e508[0]["__group"] == "failed_shots" and e508[0]["slot_id"] == "S508"
    e509, p509 = LI._batch_entries(ev, {"slot_id": "S509", "request_id": "r509"}, valid_slots={"S508", "S509"}, req_to_slot=req_map)
    assert p509 == "" and len(e509) == 1 and e509[0]["__group"] == "shots" and e509[0]["sha256"] == "a" * 64
    _, p_unk = LI._batch_entries(ev, {"slot_id": "S509", "request_id": "r509"}, valid_slots={"S509"}, req_to_slot={"r509": "S509"})
    assert p_unk == "BATCH_RECEIPT_MALFORMED"
    # Cross-group duplicate across failed_shots + failed_keyframes fails closed
    br.write_text(json.dumps({
        "batch_id": "c4435e3cc474",
        "shots": [{"slot_id": "S509", "request_id": "r509"}],
        "failed_shots": ["S508"],
        "failed_keyframes": [{"request_id": "r508"}],
    }), encoding="utf-8")
    _, p_xdup = LI._batch_entries(ev, {"slot_id": "S509", "request_id": "r509"}, valid_slots={"S508", "S509"}, req_to_slot=req_map)
    assert p_xdup == "BATCH_RECEIPT_MALFORMED"
    assert "BATCH_RECEIPT_MALFORMED" in LI.REQUEST_HELD_REASONS
    assert "BATCH_RECEIPT_MALFORMED" in AP.REQUEST_HELD_REASONS

    # 3. Finding #1: _malformed_batch_receipt_reconcile_problem checks staged copies against archive (no live TOCTOU)
    afp_root = tmp_path / "film_pkg"
    job_dir = tmp_path / "muse_proj" / "jobs" / "b1"
    live_vc = job_dir / "BATCHES_V2" / "b1" / "verified_clips"
    live_vc.mkdir(parents=True)
    req = {"batch_id": "b1", "kind": "video", "slots": [
        {"slot_id": "S508", "request_id": "r508"}, {"slot_id": "S509", "request_id": "r509"},
    ]}
    live_br = live_vc / "batch_receipt.json"
    good_bytes = json.dumps({"batch_id": "b1", "shots": [{"slot_id": "S509"}], "failed_shots": ["S508"]}).encode("utf-8")
    live_br.write_bytes(good_bytes)
    arch_vc = afp_root / "takes" / "jobs" / "b1" / "intake" / "BATCHES_V2" / "b1" / "verified_clips"
    arch_vc.mkdir(parents=True)
    arch_br = arch_vc / "batch_receipt.json"
    arch_br.write_bytes(good_bytes)
    stage_afp = afp_root / ".staging" / "b1"
    staged_br = stage_afp / "BATCHES_V2" / "b1" / "verified_clips" / "batch_receipt.json"
    staged_br.parent.mkdir(parents=True)
    staged_br.write_bytes(good_bytes)
    rel_br = "BATCHES_V2/b1/verified_clips/batch_receipt.json"
    ev_ok = SimpleNamespace(batch_dir=job_dir / "BATCHES_V2" / "b1", batch_receipts=[live_br])
    # Even if live_br mutates after stage(), the staged copy matches archive and is the copy _batch_entries reads!
    live_br.write_text("{corrupt-after-stage", encoding="utf-8")
    assert LI._malformed_batch_receipt_reconcile_problem(
        afp_root, job_dir, "b1", req, ev_ok, stage_afp=stage_afp, stage_shas={rel_br: LI.sha256_file(staged_br)},
    ) == ""
    entries_staged, prob_staged = LI._batch_entries(
        ev_ok, {"slot_id": "S508", "request_id": "r508"},
        valid_slots={"S508", "S509"}, req_to_slot=req_map, job_dir=job_dir, stage_afp=stage_afp,
    )
    assert prob_staged == "" and len(entries_staged) == 1 and entries_staged[0]["slot_id"] == "S508"
    # Missing live receipt -> refused
    ev_missing = SimpleNamespace(batch_dir=job_dir / "BATCHES_V2" / "b1", batch_receipts=[])
    assert "missing" in LI._malformed_batch_receipt_reconcile_problem(afp_root, job_dir, "b1", req, ev_missing)
    # Replaced staged receipt (bytes changed before stage) -> refused
    staged_br.write_text(json.dumps({"batch_id": "b1", "shots": [{"slot_id": "S509"}], "failed_shots": []}), encoding="utf-8")
    assert "changed" in LI._malformed_batch_receipt_reconcile_problem(
        afp_root, job_dir, "b1", req, ev_ok, stage_afp=stage_afp, stage_shas={rel_br: LI.sha256_file(staged_br)},
    )
    # Missing archived receipt -> refused
    arch_br.unlink()
    assert "archived" in LI._malformed_batch_receipt_reconcile_problem(
        afp_root, job_dir, "b1", req, ev_ok, stage_afp=stage_afp,
    )

    # 4. Finding #6: autopilot _request_held_eligible accepts mixed BATCH_RECEIPT_MALFORMED + settled FAILED_TERMINAL sibling
    jdb = tmp_path / "jobs.sqlite3"
    con = sqlite3.connect(str(jdb))
    con.execute("CREATE TABLE jobs (job_key TEXT, job_dir TEXT)")
    con.execute("CREATE TABLE children (job_key TEXT, state TEXT, reason TEXT, take_id TEXT)")
    con.execute("INSERT INTO jobs VALUES ('k1', 'jd_mix')")
    con.execute("INSERT INTO children VALUES ('k1', 'AMBIGUOUS', 'BATCH_RECEIPT_MALFORMED', '')")
    con.execute("INSERT INTO children VALUES ('k1', 'FAILED_TERMINAL', 'RECEIPT_EXPLICIT_FAILURE', '')")
    con.execute("INSERT INTO jobs VALUES ('k2', 'jd_bad')")
    con.execute("INSERT INTO children VALUES ('k2', 'AMBIGUOUS', 'BATCH_RECEIPT_MALFORMED', '')")
    con.execute("INSERT INTO children VALUES ('k2', 'AMBIGUOUS', 'LANE_CUSTODY_AMBIGUOUS', '')")
    con.commit()
    con.close()
    dummy_ap = SimpleNamespace(_job_children=None, cfg={"jobs_db": str(jdb)})
    assert AP.Ctx._request_held_eligible(dummy_ap, "jd_mix") is True
    assert AP.Ctx._request_held_eligible(dummy_ap, "jd_bad") is False






