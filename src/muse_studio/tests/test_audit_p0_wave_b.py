"""Wave B P0 regression tests for GPT 6.3 Astra's Stable-195 FilmStudio audit.

Covers:
- G07: Cross-scene unmotivated location/geography jump detection (sequence_continuity + preprod_review).
- G13: Cedar assembly/promotion contradiction & clip SHA-256 integrity gate in `_assemble()`.
- G15: Post-CUT causality re-check on surviving EDL + deterministic `edl_lock` staleness detection.
- G17: Non-SRT (Fountain / story_facts) fact extraction, in-trim ASR fact survival, and honest PARTIAL status.
- G08: `effective_profile_report.json` separating active flags, OFF flags, and NOT_RUN vs PASS gates.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict

import pytest

from muse_studio import cli as CLI
from muse_studio.core import preprod_review as rv
from muse_studio.core import sequence_continuity as seq
from muse_studio.core import story_fact_audit as sfa


def _sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _asm_args(proj: Path) -> Any:
    return SimpleNamespace(
        project_dir=str(proj),
        output=None,
        bgm=None,
        room_tone=None,
        capcut_draft=False,
        color_mood="cinematic_neutral",
        no_grain=True,
        no_timbre_lock=True,
        no_jl_cuts=True,
        with_titles=False,
        no_stems=True,
        promo_kit=False,
        allow_missing=False,
        allow_unproven_audit=True,
        prune_scratch=False,
        no_ui_sync=True,
        prewarm=False,
    )


# --------------------------------------------------------------------------- G07: Cross-Scene Location Jump
def test_g07_cross_scene_unmotivated_location_jump_detected_and_motivated_allowed() -> None:
    s_store = {
        "shot_id": "S01", "beat_id": "B01", "chapter_id": "CH01", "scene_id": "SC01",
        "location": "LOC_STORE", "characters_present": ["CHAR_ANDRE"], "framing": "Medium Close-Up",
        "action_summary": "Andre speaks across the wooden counter.",
        "opening_state": "Andre standing at the store counter.",
        "blocking": {"scene": "SC01", "in_frame": ["CHAR_ANDRE"], "tier": "mcu"},
    }
    s_station_jump = {
        "shot_id": "S02", "beat_id": "B02", "chapter_id": "CH01", "scene_id": "SC02",
        "location": "LOC_STATION", "characters_present": ["CHAR_ANDRE"], "framing": "Medium Close-Up",
        "action_summary": "Andre speaks loudly inside the precinct desk area.",
        "opening_state": "Andre standing inside the precinct.",
        "blocking": {"scene": "SC02", "in_frame": ["CHAR_ANDRE"], "tier": "mcu"},
    }
    # 1. Unmotivated teleport across scenes MUST be caught by sequence_continuity!
    issues = seq.detect_pair_transition_issues(s_store, s_station_jump)
    assert any(i.startswith("SEQ_CROSS_SCENE_UNMOTIVATED_JUMP") for i in issues), issues

    bible = {
        "world_rules": {"sequence_continuity_v1": True, "model_first_preprod_v1": True},
        "characters": [
            {"id": "CHAR_ANDRE", "name": "Andre Quinn", "axis_gaze": "screen-right"},
            {"id": "CHAR_BRYCE", "name": "Bryce Holden", "axis_gaze": "screen-left"},
        ],
        "locations": [
            {"id": "LOC_STORE", "name": "Store"},
            {"id": "LOC_STATION", "name": "Station"},
        ],
    }
    audit_rows = seq.audit_sequence_continuity([s_store, s_station_jump], bible)
    assert any(r["code"] == "SEQ_CROSS_SCENE_UNMOTIVATED_JUMP" and r["severity"] == "HARD" for r in audit_rows), audit_rows

    cc_rows = rv.code_checks([s_store, s_station_jump], bible, None)
    assert any(r["class"] == "CROSS_SCENE_LOCATION_JUMP" and r["severity"] == "HARD" for r in cc_rows), cc_rows

    # 2. Motivated transitions MUST NOT false-positive:
    # (a) Time ellipsis card / marker
    s_station_ellipsis = {**s_station_jump, "scene_card_overlay": "TWO HOURS LATER"}
    assert not any(i.startswith("SEQ_CROSS_SCENE_UNMOTIVATED_JUMP") for i in seq.detect_pair_transition_issues(s_store, s_station_ellipsis))

    # (b) Wide establishing bridge opening the new scene
    s_station_est = {**s_station_jump, "framing": "Wide Establishing Shot", "blocking": {"scene": "SC02", "in_frame": ["CHAR_ANDRE"], "tier": "wide"}}
    assert not any(i.startswith("SEQ_CROSS_SCENE_UNMOTIVATED_JUMP") for i in seq.detect_pair_transition_issues(s_store, s_station_est))

    # (c) Preceding shot has explicit departure/exit
    s_store_exit = {**s_store, "continuity_role": "character_exit", "action_summary": "Andre walks out through the front door toward the street."}
    assert not any(i.startswith("SEQ_CROSS_SCENE_UNMOTIVATED_JUMP") for i in seq.detect_pair_transition_issues(s_store_exit, s_station_jump))

    # (d) Parallel crosscut to a different character
    s_station_other = {**s_station_jump, "characters_present": ["CHAR_BRYCE"], "blocking": {"scene": "SC02", "in_frame": ["CHAR_BRYCE"], "tier": "mcu"}}
    assert not any(i.startswith("SEQ_CROSS_SCENE_UNMOTIVATED_JUMP") for i in seq.detect_pair_transition_issues(s_store, s_station_other))


# --------------------------------------------------------------------------- G13: Cedar Contradiction & SHA-256 Lock
def test_g13_assemble_blocks_qc_verdict_contradiction_and_sha256_swap(tmp_path: Path, monkeypatch, capsys) -> None:
    proj = tmp_path / "cedar_proj"
    proj.mkdir()
    clip = proj / "S01.mp4"
    clip.write_bytes(b"original-video-bytes-0001" * 2000)
    orig_sha = _sha256(clip)

    manifest = {"shots": [{"shot_id": "S01", "scene_id": "SC01", "location": "LOC_1", "characters_present": ["CHAR_A"]}]}
    bible = {"world_rules": {}, "characters": [{"id": "CHAR_A", "name": "Alex"}], "locations": [{"id": "LOC_1", "name": "Room"}]}
    (proj / "shots_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (proj / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")

    called = []
    monkeypatch.setattr(CLI.MasterAssembler, "assemble_project", staticmethod(lambda **kw: called.append(kw) or {"success": True}))

    # Case 1: Cedar failure mode — clip listed in passed_clips, but per_shot_qc.S01.verdict == REJECT (no pin)!
    (proj / "qc_audit_report.json").write_text(json.dumps({
        "passed_clips": {"S01": str(clip)},
        "per_shot_qc": {"S01": {"verdict": "REJECT", "defects": ["DEFECT_LIPSYNC_DRIFT"], "sha256": orig_sha}},
    }), encoding="utf-8")
    rc1 = CLI._assemble(_asm_args(proj))
    out1 = json.loads(capsys.readouterr().out)
    assert rc1 == 1 and out1["error"] == "QC_VERDICT_CONTRADICTION"
    assert called == []

    # Case 2: Silent clip swap on disk after qc-audit PASS (SHA-256 mismatch)!
    (proj / "qc_audit_report.json").write_text(json.dumps({
        "passed_clips": {"S01": str(clip)},
        "per_shot_qc": {"S01": {"verdict": "PASS", "sha256": orig_sha}},
    }), encoding="utf-8")
    clip.write_bytes(b"tampered-video-bytes-9999" * 2000)
    rc2 = CLI._assemble(_asm_args(proj))
    out2 = json.loads(capsys.readouterr().out)
    assert rc2 == 1 and out2["error"] == "CLIP_SHA256_MISMATCH"
    assert called == []

    # Case 3: Legitimate promote-take --allow-qc-reject with matching copy_sha256 and reason -> PASS!
    new_sha = _sha256(clip)
    (proj / "qc_audit_report.json").write_text(json.dumps({
        "passed_clips": {"S01": str(clip)},
        "per_shot_qc": {"S01": {
            "verdict": "PASS",
            "qc_verdict": "REJECT",
            "pin": {"allow_qc_reject": True, "why": "Human reviewed frame strip; eyeline matches."},
            "copy_sha256": new_sha,
            "selected_by": "promote-take",
        }},
    }), encoding="utf-8")
    rc3 = CLI._assemble(_asm_args(proj))
    capsys.readouterr()
    assert rc3 == 0 and len(called) == 1


# --------------------------------------------------------------------------- G15: Post-CUT Causality & EDL Hash Lock
def test_g15_post_cut_causality_recheck_and_edl_lock(tmp_path: Path, monkeypatch, capsys) -> None:
    from muse_studio.core import edl_lock as EDL
    from muse_studio.core import scene_row_review as SR

    proj = tmp_path / "cut_proj"
    proj.mkdir()
    clips = {}
    for sid in ("S01", "S02", "S03"):
        c = proj / f"{sid}.mp4"
        c.write_bytes((f"clip-{sid}-bytes-" * 3000).encode())
        clips[sid] = c

    manifest = {"shots": [
        {
            "shot_id": "S01", "chapter_id": "CH01", "scene_id": "SC01", "location": "LOC_STORE",
            "characters_present": ["CHAR_A"], "framing": "Medium Close-Up",
            "action_summary": "Alex speaks at the store counter.",
            "blocking": {"scene": "SC01", "in_frame": ["CHAR_A"], "tier": "mcu"},
        },
        {
            "shot_id": "S02", "chapter_id": "CH01", "scene_id": "SC02", "location": "LOC_STREET",
            "characters_present": ["CHAR_A"], "framing": "Wide Establishing Shot",
            "action_summary": "Alex walks down the rain-slicked avenue toward the courthouse.",
            "blocking": {"scene": "SC02", "in_frame": ["CHAR_A"], "tier": "wide"},
        },
        {
            "shot_id": "S03", "chapter_id": "CH01", "scene_id": "SC03", "location": "LOC_STATION",
            "characters_present": ["CHAR_A"], "framing": "Medium Close-Up",
            "action_summary": "Alex argues inside the station.",
            "blocking": {"scene": "SC03", "in_frame": ["CHAR_A"], "tier": "mcu"},
        },
    ]}
    bible = {
        "world_rules": {SR.FLAG: True, "sequence_continuity_v1": True},
        "characters": [{"id": "CHAR_A", "name": "Alex"}],
        "locations": [
            {"id": "LOC_STORE", "name": "Store"},
            {"id": "LOC_STREET", "name": "Street"},
            {"id": "LOC_STATION", "name": "Station"},
        ],
    }
    (proj / "shots_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (proj / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    qc_rep = {
        "passed_clips": {sid: str(p) for sid, p in clips.items()},
        "per_shot_qc": {sid: {"verdict": "PASS", "sha256": _sha256(p)} for sid, p in clips.items()},
    }
    (proj / "qc_audit_report.json").write_text(json.dumps(qc_rep), encoding="utf-8")

    # Mark SC01 PASS, SC02 CUT (removing the bridge!), SC03 PASS
    monkeypatch.setattr(SR, "check", lambda *a, **k: {
        "SC01": {"status": "PASS"}, "SC02": {"status": "CUT"}, "SC03": {"status": "PASS"}
    })
    monkeypatch.setattr(SR, "blocking", lambda st: [])
    monkeypatch.setattr(SR, "cut_shot_ids", lambda man, st, b=None: ["S02"])
    called = []
    monkeypatch.setattr(CLI.MasterAssembler, "assemble_project", staticmethod(lambda **kw: called.append(kw) or {"success": True}))

    rc = CLI._assemble(_asm_args(proj))
    out = json.loads(capsys.readouterr().out)
    assert rc == 1 and out["error"] == "POST_CUT_CONTINUITY_BROKEN", out
    assert called == []

    # EDL hash lock must change when trims or order change
    edl1 = EDL.compute_edl(manifest["shots"], clips, qc_rep["per_shot_qc"])
    qc_trimmed = json.loads(json.dumps(qc_rep["per_shot_qc"]))
    qc_trimmed["S01"]["metrics"] = {"trim_window": {"trim_in_s": 0.5, "trim_out_s": 3.0}}
    edl2 = EDL.compute_edl(manifest["shots"], clips, qc_trimmed)
    assert edl1["edl_sha256"] != edl2["edl_sha256"]
    assert EDL.check_edl_staleness(edl1, edl2)["stale"] is True


# --------------------------------------------------------------------------- G17: Non-SRT + In-Trim Survival + Honest Partial
def test_g17_story_fact_audit_fountain_source_in_trim_survival_and_honest_partial(tmp_path: Path) -> None:
    # 1. Fountain source (no SRT!) must still extract & audit HIGH facts (money/deadline/stake)
    proj = tmp_path / "fountain_proj"
    proj.mkdir()
    fountain = proj / "source_original.fountain"
    fountain.write_text(
        "Title: The Last Reading\n\n"
        "INT. COUNTY RECORDS ANNEX - NIGHT\n\n"
        "ELIAS\n"
        "The county says $24,800 within 14 days or the lot goes to auction.\n\n"
        "MARA\n"
        "I signed nothing.\n",
        encoding="utf-8",
    )
    bible = {
        "source_script_path": str(fountain),
        "characters": [
            {"id": "CHAR_ELIAS", "name": "Elias Rowe"},
            {"id": "CHAR_MARA", "name": "Mara Venn"},
        ],
    }
    manifest = {"shots": [
        {
            "shot_id": "S01", "audio_mode": "NATIVE_DIALOGUE", "characters_present": ["CHAR_ELIAS"],
            "dialogue": "The county says $24,800 within 14 days or the lot goes to auction.",
            "target_trim_duration_s": 6.5,
        },
        {
            "shot_id": "S02", "audio_mode": "NATIVE_DIALOGUE", "characters_present": ["CHAR_MARA"],
            "dialogue": "I signed nothing.",
            "target_trim_duration_s": 3.5,
        },
    ]}
    (proj / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    (proj / "shots_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    rep_ok = sfa.audit_project(proj, plan_only=True)
    assert rep_ok.get("source_kind") == "fountain"
    assert not rep_ok.get("srt_error")
    assert rep_ok["missing_high"] == 0
    assert rep_ok["verification_status"] == "PASS"

    # 2. In-trim fact survival: trim S01 to [0.0, 3.0] cutting off "$24,800", "14 days", "auction" at t=4.2..6.2s!
    (proj / "qc_audit_report.json").write_text(json.dumps({
        "per_shot_qc": {
            "S01": {
                "verdict": "PASS",
                "metrics": {
                    "trim_window": {"trim_in_s": 0.0, "trim_out_s": 3.0},
                    "dialogue_qc": {
                        "words": [
                            {"word": "The", "start": 0.2, "end": 0.5},
                            {"word": "county", "start": 0.6, "end": 1.1},
                            {"word": "says", "start": 1.2, "end": 1.6},
                            {"word": "$24,800", "start": 4.2, "end": 4.9},
                            {"word": "within", "start": 5.0, "end": 5.3},
                            {"word": "14", "start": 5.4, "end": 5.6},
                            {"word": "days", "start": 5.7, "end": 5.9},
                            {"word": "auction", "start": 6.0, "end": 6.4},
                        ]
                    },
                },
            }
        }
    }), encoding="utf-8")
    rep_trimmed = sfa.audit_project(proj, plan_only=True)
    assert rep_trimmed["missing_high"] >= 2, rep_trimmed
    assert rep_trimmed["verification_status"] == "FAIL"

    # 3. Honest PARTIAL when no source SRT and no Fountain exist at all
    proj_nosrc = tmp_path / "nosrc_proj"
    proj_nosrc.mkdir()
    (proj_nosrc / "story_bible.json").write_text(json.dumps({"characters": []}), encoding="utf-8")
    (proj_nosrc / "shots_manifest.json").write_text(json.dumps({"shots": [{"shot_id": "S01", "dialogue": "Hello."}]}), encoding="utf-8")
    rep_partial = sfa.audit_project(proj_nosrc, plan_only=True)
    assert rep_partial.get("srt_error")
    assert rep_partial["verification_status"] == "PARTIAL"


# --------------------------------------------------------------------------- G08: Effective Profile Report
def test_g08_effective_profile_report_separates_active_off_and_not_run(tmp_path: Path) -> None:
    from muse_studio.core import effective_profile as EP

    proj = tmp_path / "prof_proj"
    proj.mkdir()
    (proj / "story_bible.json").write_text(json.dumps({
        "world_rules": {
            "model_first_preprod_v1": True,
            "sequence_continuity_v1": True,
            "take_verdict_v1": False,
        }
    }), encoding="utf-8")
    (proj / "shots_manifest.json").write_text(json.dumps({"shots": [{"shot_id": "S01"}]}), encoding="utf-8")
    report = EP.write_effective_profile(proj)
    out_p = proj / EP.REPORT_NAME
    assert out_p.is_file()
    assert "model_first_preprod_v1" in report["active_flags"]
    assert "take_verdict_v1" in report["inactive_flags"]
    assert report["gates"]["take_verdict"]["status"] == "OFF"
    assert report["gates"]["preprod_review"]["status"] == "NOT_RUN"
    assert report["gates"]["qc_audit"]["status"] == "NOT_RUN"
