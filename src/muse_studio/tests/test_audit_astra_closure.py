"""Adversarial regression suite closing EVERY CRITICAL, HIGH, and MEDIUM finding from GPT 6.3 Astra's review.

Replays every exact counterexample from Section 4 of Astra's audit:
- C01/C02: G10 fail-closed parity across {}, code_only without state, hard_open=1 without flag, CS handoff missing review,
           empty lens_tasks, deleted lens answers, and post-review shots_manifest.json tamper.
- C03/H08: G15 EDL lock ENFORCED BEFORE MasterAssembler.assemble_project() (EDL_LOCK_STALE) + --allow-missing bridge drop.
- C04/H15: G09 PROMPT_ACTION_DROPPED catches sanitizer-erased must_show actions; exterior ambient tone, wall/ledge insert
           surfaces, and mouth-action silence clause no longer self-contradict.
- H01/H02/M01: G03 catches 70s middle drop, reversed spans, duplicate spans; narrative bracketed action cues keep real
               duration (never 0s); 'MARA: Hold on' + 'ELIAS: We must go.' split cleanly; 'Mara: No.' & 'MARA:No.' caught.
- H03/H04: G06 catches ditransitive role reversal ('Mara hands Elias the brass key'), wrong recipient ('to Anna'),
           number swaps ('Receipt 00631' vs '99999'), and stops false-positive negation on 'without speaking'.
- H06/H07/M08: G13 production QC_AUDIT_REQUIRED, missing verdict/SHA fail-closed, null-safe CLIP_HASH_UNREADABLE.
- H09/H10/M06: G17 ASR missing fact word & post-trim word (3.1s after [0,3]) fail instead of false PASS; empty Fountain PARTIAL.
- H11/M02/M03/H13: G08 effective_profile uses real validators (never PASS on RESTAGE/scoped/stale EDL); SILENT_ACTION
                   checked BEFORE voiceover_text; cinema_staging_v2 elevates cross-scene jump; authored dialogue trim kept.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from muse_studio import cli as CLI
from muse_studio.core import edl_lock as EDL
from muse_studio.core import effective_profile as EP
from muse_studio.core import preprod as PP
from muse_studio.core import preprod_review as RV
from muse_studio.core import story_fact_audit as SFA
from muse_studio.core.animatic_builder import AnimaticBuilder
from muse_studio.core.screenplay_compiler import ScreenplayCompiler
from muse_studio.core.srt_normalizer import SRTNormalizer


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _asm_args(proj: Path, **extra: Any) -> Any:
    base = dict(
        project_dir=str(proj), output=None, bgm=None, room_tone=None, capcut_draft=False,
        color_mood="cinematic_neutral", no_grain=True, no_timbre_lock=True, no_jl_cuts=True,
        with_titles=False, no_stems=True, promo_kit=False, allow_missing=False,
        allow_unproven_audit=True, prune_scratch=False, no_ui_sync=True, prewarm=False,
    )
    base.update(extra)
    return SimpleNamespace(**base)


def test_c01_c02_g10_all_astra_bypass_counterexamples_fail_closed_with_parity(lane_autopilot, tmp_path: Path) -> None:
    # 1. CS handoff dir with shots_manifest + story_bible (no preprod/manifest.json, no PREPROD_REVIEW.json) -> BLOCK!
    AP = lane_autopilot
    cs_dir = tmp_path / "cs_handoff"
    cs_dir.mkdir()
    (cs_dir / "shots_manifest.json").write_text('{"shots": []}', encoding="utf-8")
    (cs_dir / "story_bible.json").write_text('{"story_id": "cs1"}', encoding="utf-8")
    assert RV.keyframes_block(cs_dir) and RV.keyframes_block(cs_dir) == AP.keyframes_block(cs_dir)

    # 2. Empty report {} -> BLOCK!
    empty_rep = tmp_path / "empty_rep"
    empty_rep.mkdir()
    (empty_rep / "PREPROD_REVIEW.json").write_text("{}", encoding="utf-8")
    assert RV.keyframes_block(empty_rep) and RV.keyframes_block(empty_rep) == AP.keyframes_block(empty_rep)

    # 3. code_only=True WITHOUT review_state.json -> BLOCK!
    co_dir = tmp_path / "code_only_nostate"
    co_dir.mkdir()
    (co_dir / "PREPROD_REVIEW.json").write_text(json.dumps({
        "code_only": True, "keyframes_blocked": False, "summary": {"hard_open": 0}
    }), encoding="utf-8")
    assert RV.keyframes_block(co_dir) and RV.keyframes_block(co_dir) == AP.keyframes_block(co_dir)

    # 4. summary.hard_open=1 without keyframes_blocked=True -> BLOCK!
    ho_dir = tmp_path / "hard_open_noflag"
    ho_dir.mkdir()
    (ho_dir / "PREPROD_REVIEW.json").write_text(json.dumps({
        "keyframes_blocked": False, "summary": {"hard_open": 1}
    }), encoding="utf-8")
    assert RV.keyframes_block(ho_dir) and RV.keyframes_block(ho_dir) == AP.keyframes_block(ho_dir)

    # 5. Empty lens_tasks list in review_state.json -> BLOCK!
    el_dir = tmp_path / "empty_tasks"
    (el_dir / "preprod" / "review").mkdir(parents=True)
    (el_dir / "preprod" / "review" / "review_state.json").write_text(json.dumps({
        "chapters": ["CH01"], "lens_tasks": []
    }), encoding="utf-8")
    (el_dir / "PREPROD_REVIEW.json").write_text(json.dumps({"keyframes_blocked": False}), encoding="utf-8")
    assert RV.keyframes_block(el_dir) and RV.keyframes_block(el_dir) == AP.keyframes_block(el_dir)

    # 6. Verified hashes match beats/bible/manifest/answers, then test ALL Astra R2 tamper/bypass vectors!
    v_dir = tmp_path / "verified_tamper"
    (v_dir / "preprod" / "review").mkdir(parents=True)
    (v_dir / "preprod" / "answers").mkdir(parents=True)
    b_p, bi_p, m_p = v_dir / "beats.json", v_dir / "story_bible.json", v_dir / "shots_manifest.json"
    b_p.write_text("[]", encoding="utf-8")
    bi_p.write_text("{}", encoding="utf-8")
    m_p.write_text('{"shots": []}', encoding="utf-8")
    tasks = []
    ans_hashes = {}
    for lens in RV.LENSES:
        ap = v_dir / "preprod" / "answers" / f"review_{lens}_CH01.json"
        ap.write_text(json.dumps({"lens": lens, "chapter_id": "CH01", "findings": []}), encoding="utf-8")
        tasks.append({"chapter_id": "CH01", "lens": lens, "answer": str(ap)})
        ans_hashes[ap.name] = _sha(ap)
    st_p = v_dir / "preprod" / "review" / "review_state.json"
    st_p.write_text(json.dumps({"chapters": ["CH01"], "lens_tasks": tasks}), encoding="utf-8")
    valid_rep = {
        "schema_version": "preprod/1",
        "checks_version": RV.CHECKS_VERSION,
        "findings": [],
        "keyframes_blocked": False, "exit_code": 0, "lenses_verified": True,
        "summary": {"hard_open": 0},
        "reviewed_hashes": {
            "beats_sha256": _sha(b_p), "bible_sha256": _sha(bi_p), "manifest_sha256": _sha(m_p),
            "review_state_sha256": _sha(st_p), "answers_sha256": ans_hashes,
        },
    }
    rep_p = v_dir / "PREPROD_REVIEW.json"
    rep_p.write_text(json.dumps(valid_rep), encoding="utf-8")
    assert RV.keyframes_block(v_dir) == "" and AP.keyframes_block(v_dir) == ""

    # 6a. Tamper shots_manifest.json -> BLOCK!
    m_p.write_text('{"shots": [{"shot_id": "S99"}]}', encoding="utf-8")
    assert "shots_manifest.json" in RV.keyframes_block(v_dir) and RV.keyframes_block(v_dir) == AP.keyframes_block(v_dir)
    # 6b. Delete reviewed shots_manifest.json -> BLOCK! (Astra P0-01 #7)
    m_p.unlink()
    assert "missing" in RV.keyframes_block(v_dir) and RV.keyframes_block(v_dir) == AP.keyframes_block(v_dir)
    m_p.write_text('{"shots": []}', encoding="utf-8")

    # 6c. Replace lens answer with {} -> BLOCK! (Astra P0-01 #1)
    c_ans = v_dir / "preprod" / "answers" / "review_continuity_CH01.json"
    c_ans.write_text("{}", encoding="utf-8")
    assert RV.keyframes_block(v_dir) and RV.keyframes_block(v_dir) == AP.keyframes_block(v_dir)
    # 6d. Replace lens answer with new HARD finding -> BLOCK! (Astra P0-01 #2)
    c_ans.write_text(json.dumps({
        "lens": "continuity", "chapter_id": "CH01",
        "findings": [{"beat_id": "B01", "severity": "HARD", "class": "PROP_STATE", "finding": "bad"}],
    }), encoding="utf-8")
    assert RV.keyframes_block(v_dir) and RV.keyframes_block(v_dir) == AP.keyframes_block(v_dir)
    # 6e. Delete one lens answer -> BLOCK!
    c_ans.unlink()
    assert RV.keyframes_block(v_dir) and RV.keyframes_block(v_dir) == AP.keyframes_block(v_dir)
    c_ans.write_text(json.dumps({"lens": "continuity", "chapter_id": "CH01", "findings": []}), encoding="utf-8")

    # 6f. Delete review_state.json + answers on a real film -> BLOCK! (Astra P0-01 #3)
    st_p.unlink()
    assert RV.keyframes_block(v_dir) and RV.keyframes_block(v_dir) == AP.keyframes_block(v_dir)
    st_p.write_text(json.dumps({"chapters": ["CH01"], "lens_tasks": tasks}), encoding="utf-8")

    # 6g. Minimal {"keyframes_blocked": false} -> BLOCK! (Astra P0-01 #4)
    rep_p.write_text(json.dumps({"keyframes_blocked": False}), encoding="utf-8")
    assert RV.keyframes_block(v_dir) and RV.keyframes_block(v_dir) == AP.keyframes_block(v_dir)
    # 6h. lenses_verified=true missing reviewed_hashes -> BLOCK! (Astra P0-01 #5)
    rep_p.write_text(json.dumps({"keyframes_blocked": False, "exit_code": 0, "lenses_verified": True, "summary": {"hard_open": 0}}), encoding="utf-8")
    assert RV.keyframes_block(v_dir) and RV.keyframes_block(v_dir) == AP.keyframes_block(v_dir)
    # 6i. hard_open="1" wrong type -> BLOCK! (Astra P0-01 #6)
    rep_p.write_text(json.dumps({**valid_rep, "summary": {"hard_open": "1"}}), encoding="utf-8")
    assert RV.keyframes_block(v_dir) and RV.keyframes_block(v_dir) == AP.keyframes_block(v_dir)


def test_c03_h08_edl_review_lock_enforced_pre_assemble_and_allow_missing_bridge_drop(tmp_path: Path, monkeypatch, capsys) -> None:
    proj = tmp_path / "edl_enforced"
    proj.mkdir()
    c1, c2, c3 = proj / "S1.mp4", proj / "S2.mp4", proj / "S3.mp4"
    for c in (c1, c2, c3):
        c.write_bytes(b"video-bytes-" * 3000)
    shots = [
        {"shot_id": "S1", "scene_id": "SC1", "location": "LOC_A", "characters_present": ["CHAR_1"], "framing": "MCU"},
        {"shot_id": "S2", "scene_id": "SC2", "location": "LOC_ROAD", "characters_present": ["CHAR_1"], "framing": "Wide Shot"},
        {"shot_id": "S3", "scene_id": "SC3", "location": "LOC_B", "characters_present": ["CHAR_1"], "framing": "MCU"},
    ]
    (proj / "shots_manifest.json").write_text(json.dumps({"shots": shots}), encoding="utf-8")
    (proj / "story_bible.json").write_text(json.dumps({"world_rules": {}}), encoding="utf-8")
    qc_map = {sid: {"verdict": "PASS", "sha256": _sha(c)} for sid, c in (("S1", c1), ("S2", c2), ("S3", c3))}
    (proj / "qc_audit_report.json").write_text(json.dumps({
        "passed_clips": {"S1": str(c1), "S2": str(c2), "S3": str(c3)},
        "per_shot_qc": qc_map,
    }), encoding="utf-8")

    # Save reviewed EDL lock, then change trim window on S1 -> MUST fail closed BEFORE assemble_project!
    reviewed = EDL.compute_edl(shots, {"S1": c1, "S2": c2, "S3": c3}, qc_map)
    (proj / EDL.EDL_REVIEW_LOCK_NAME).write_text(json.dumps(reviewed), encoding="utf-8")
    qc_map["S1"]["metrics"] = {"trim_window": {"trim_in_s": 0.5, "trim_out_s": 2.5}}
    (proj / "qc_audit_report.json").write_text(json.dumps({
        "passed_clips": {"S1": str(c1), "S2": str(c2), "S3": str(c3)},
        "per_shot_qc": qc_map,
    }), encoding="utf-8")
    called = []
    monkeypatch.setattr(CLI.MasterAssembler, "assemble_project", staticmethod(lambda **kw: called.append(kw) or {"success": True}))
    rc = CLI._assemble(_asm_args(proj))
    out = json.loads(capsys.readouterr().out)
    assert rc == 1 and out["error"] == "EDL_LOCK_STALE" and "S1" in out["changed_shots"]
    assert called == []

    # Astra P0-02: reviewed EDL lock containing non-object JSON ([] or null) MUST fail closed BEFORE assembler!
    for bad_json in ("[]", "null"):
        (proj / EDL.EDL_REVIEW_LOCK_NAME).write_text(bad_json, encoding="utf-8")
        rc_bad = CLI._assemble(_asm_args(proj))
        out_bad = json.loads(capsys.readouterr().out)
        assert rc_bad == 1 and out_bad["error"] == "EDL_LOCK_UNREADABLE" and called == []

    # Astra P0-02: changing target_trim_duration_s (3s -> 8s) with recommended_trim present MUST mark EDL stale!
    sh_a = [{"shot_id": "S1", "target_trim_duration_s": 3.0}]
    sh_b = [{"shot_id": "S1", "target_trim_duration_s": 8.0}]
    qc_rt = {"S1": {"verdict": "PASS", "sha256": _sha(c1), "recommended_trim": [0.0, 2.0]}}
    e_a = EDL.compute_edl(sh_a, {"S1": c1}, qc_rt)
    e_b = EDL.compute_edl(sh_b, {"S1": c1}, qc_rt)
    assert EDL.check_edl_staleness(e_a, e_b)["stale"] is True

    # Remove EDL lock, drop S2 via --allow-missing -> POST_CUT_CONTINUITY_BROKEN catches S1->S3 jump!
    (proj / EDL.EDL_REVIEW_LOCK_NAME).unlink()
    (proj / "qc_audit_report.json").write_text(json.dumps({
        "passed_clips": {"S1": str(c1), "S3": str(c3)},
        "per_shot_qc": {"S1": qc_map["S1"], "S3": qc_map["S3"]},
    }), encoding="utf-8")
    rc2 = CLI._assemble(_asm_args(proj, allow_missing=True))
    out2 = json.loads(capsys.readouterr().out)
    assert rc2 == 1 and out2["error"] == "POST_CUT_CONTINUITY_BROKEN" and called == []

    # Astra P0-02: post-assemble verify_master_timeline catches master_lock.json mismatch!
    (proj / "qc_audit_report.json").write_text(json.dumps({
        "passed_clips": {"S1": str(c1), "S2": str(c2), "S3": str(c3)},
        "per_shot_qc": qc_map,
    }), encoding="utf-8")
    def _fake_bad_master(**kw):
        mp = Path(kw["output_mp4"])
        mp.parent.mkdir(parents=True, exist_ok=True)
        mp.write_bytes(b"mp4")
        (mp.parent / "master_lock.json").write_text(json.dumps({
            "master_mp4": mp.name, "sha256": _sha(mp), "size_bytes": mp.stat().st_size, "super_log": [],
            "shot_timeline": [{"shot_id": "S1", "duration_s": 2.0}, {"shot_id": "S3", "duration_s": 2.0}],  # S2 dropped silently!
        }), encoding="utf-8")
        return {"success": True}
    monkeypatch.setattr(CLI.MasterAssembler, "assemble_project", staticmethod(_fake_bad_master))
    rc3 = CLI._assemble(_asm_args(proj))
    out3 = json.loads(capsys.readouterr().out)
    assert rc3 == 1 and out3["error"] == "EDL_TIMELINE_MISMATCH"


def test_c04_h15_h13_sanitizer_action_loss_and_exterior_prompt_hygiene() -> None:
    bible = {
        "world_rules": {"cinema_staging_v2": True, "model_first_preprod_v1": True},
        "must_show": ["Mara opens the ledger on the oak counter."],
        "characters": [{"id": "CHAR_M", "name": "Mara Venn", "look_verbatim": "Woman in coat.", "axis_gaze": "screen-right"}],
        "locations": [
            {"id": "LOC_IN", "name": "Records Annex", "look_verbatim": "Dim oak counter."},
            {"id": "LOC_EXT", "name": "Annex Service Walk", "location_type": "EXT", "look_verbatim": "Wet asphalt curb at dawn."},
        ],
    }
    beats = [
        {
            "beat_id": "B01", "chapter_id": "CH01", "scene_id": "SC01", "location": "LOC_IN",
            "characters_present": ["CHAR_M"], "framing": "Medium Shot",
            "action_summary": "Mara opens the ledger on the oak counter.",
            "opening_state": "Mara standing behind the closed ledger.",
        },
        {
            "beat_id": "B02", "chapter_id": "CH01", "scene_id": "SC01", "location": "LOC_IN",
            "characters_present": ["CHAR_M"], "framing": "Close-Up",
            "action_summary": "Mara opens her mouth slightly, then closes it silently.",
            "opening_state": "Mara looking screen-right.",
        },
        {
            "beat_id": "B03", "chapter_id": "CH01", "scene_id": "SC02", "location": "LOC_EXT",
            "characters_present": ["CHAR_M"], "framing": "Medium Shot",
            "speaker": "Mara Venn", "dialogue": "No.", "target_trim_duration_s": 4.2,
            "action_summary": "Mara speaks once at the gate.",
            "opening_state": "Mara at the chain-link gate.",
        },
        {
            "beat_id": "B04", "chapter_id": "CH01", "scene_id": "SC02", "location": "LOC_EXT",
            "characters_present": [], "framing": "Insert Shot", "cutaway_type": "prop_insert",
            "action_summary": "Insert: tarnished brass key on the damp concrete gate ledge; no hands, no face.",
            "opening_state": "Key resting on concrete gate ledge.",
        },
    ]
    man = ScreenplayCompiler.compile_shots(bible, beats, strict_bible=False)
    s1, s2, s3, s4 = man["shots"]
    # C04: sanitizer stripped "opens the ledger" -> preprod_review flags HARD PROMPT_ACTION_DROPPED!
    assert s1.get("action_sanitized_from")
    cc = RV.code_checks(beats, bible, man)
    assert any(f["class"] == "PROMPT_ACTION_DROPPED" and f["severity"] == "HARD" and f["beat_id"] == "B01" for f in cc), cc
    # H15: mouth action does not contradict itself with "zero mouth opening"
    assert "zero mouth opening" not in s2["compiled_prompt"].lower()
    # H15: exterior location uses outdoor ambient (not interior ambient) & outdoor ledge insert (not tabletop interior)
    assert "outdoor ambient tone" in s3["compiled_prompt"].lower()
    assert "tabletop surface" not in s4["compiled_prompt"].lower() and "concrete ledge" in s4["compiled_prompt"].lower()
    # H13: authored target_trim_duration_s preserved on NATIVE_DIALOGUE!
    assert s3["target_trim_duration_s"] == 4.2
    # Preserving a deliberate prop action must not contradict itself with "Hands stay naturally out of frame"
    beats_pres = [dict(beats[0], preserve_prop_action=True)]
    man_pres = ScreenplayCompiler.compile_shots(bible, beats_pres, strict_bible=False)
    p_pres = man_pres["shots"][0]["compiled_prompt"].lower()
    assert "opens the ledger" in p_pres
    assert "hands stay naturally out of frame" not in p_pres


def test_h01_h02_m01_srt_action_cues_mid_gap_order_and_speaker_splits(tmp_path: Path) -> None:
    srt = tmp_path / "sample.srt"
    srt.write_text(
        "1\n00:00:00,000 --> 00:00:04,000\nMARA: Hold on\n\n"
        "2\n00:00:04,000 --> 00:00:08,000\nELIAS: We must go.\n\n"
        "3\n00:00:08,000 --> 00:00:26,000\n[Elias offers Mara his mother's brass key across the gate rail.]\n\n"
        "4\n00:01:50,000 --> 00:02:10,000\nMara:No.\n\n"
        "5\n00:02:15,000 --> 00:02:35,000\n[Mara locks the public entrance door under the wall clock.]\n\n"
        "6\n00:02:40,000 --> 00:03:00,000\nELIAS: I will.\n\n"
        "7\n00:04:40,000 --> 00:05:00,000\n[The first morning bus passes between them.]\n",
        encoding="utf-8",
    )
    # H02 + M01: speaker breaks across cues + narrative action cues keep real duration (not 0s)!
    segs, _ = PP.segment_srt(srt)
    assert any(s["text"] == "Hold on" and s.get("speaker_hint") == "MARA" for s in segs), segs
    assert any(s["text"] == "We must go." and s.get("speaker_hint") == "ELIAS" for s in segs), segs
    assert any(s["text"] == "No." and s.get("speaker_hint") == "Mara" for s in segs), segs
    act_segs = [s for s in segs if s.get("kind") == "action"]
    assert len(act_segs) == 3 and all(s["end_s"] > s["start_s"] for s in act_segs), act_segs

    # H01: 70s middle drop (110..180s) & reversed spans [150-300, 0-150] & duplicate [0-300, 0-300] MUST FAIL!
    gap70 = SRTNormalizer.audit_srt_coverage(srt, [
        {"beat_id": f"B{i}", "source_start_s": i * 10.0, "source_end_s": (i + 1) * 10.0, "duration_s": 5.0}
        for i in list(range(0, 11)) + list(range(18, 30))
    ])
    assert not gap70["passed"] and any("UNCOVERED_SRT_GAP" in e for e in gap70["errors"]), gap70

    rev = SRTNormalizer.audit_srt_coverage(srt, [
        {"beat_id": "B1", "source_start_s": 150.0, "source_end_s": 300.0, "duration_s": 50.0},
        {"beat_id": "B2", "source_start_s": 0.0, "source_end_s": 150.0, "duration_s": 50.0},
    ])
    assert not rev["passed"] and any("SOURCE_ORDER_REGRESSION" in e for e in rev["errors"]), rev

    dup = SRTNormalizer.audit_srt_coverage(srt, [
        {"beat_id": "B1", "source_start_s": 0.0, "source_end_s": 300.0, "duration_s": 50.0},
        {"beat_id": "B2", "source_start_s": 0.0, "source_end_s": 300.0, "duration_s": 50.0},
    ])
    assert not dup["passed"] and any("DUPLICATE_SOURCE_SPAN" in e for e in dup["errors"]), dup


def test_h03_g06_ditransitive_wrong_recipient_numbers_and_benign_without() -> None:
    req = "Elias hands the brass key to Mara."
    # Ditransitive reversal caught!
    assert RV._must_show_semantic_mismatch(req, "Mara hands Elias the brass key.")[0] == "MUST_SHOW_ROLE_REVERSAL"
    assert RV._must_show_semantic_mismatch(req, "Mara gives Elias the brass key.")[0] == "MUST_SHOW_ROLE_REVERSAL"
    # Wrong recipient caught!
    assert RV._must_show_semantic_mismatch(req, "Elias hands the brass key to Anna.")[0] == "MUST_SHOW_RECIPIENT_MISMATCH"
    # Benign 'without speaking' is NOT a false-positive negation!
    assert RV._must_show_semantic_mismatch(req, "Elias hands the brass key to Mara without speaking.") is None
    # Number/code swaps caught!
    assert RV._must_show_semantic_mismatch("Receipt 00631", "Receipt 99999")[0] == "MUST_SHOW_NUMBER_MISMATCH"
    assert RV._must_show_semantic_mismatch("Case 4187 Lot 12", "Case 7000 Lot 20")[0] == "MUST_SHOW_NUMBER_MISMATCH"


def test_h09_m06_g17_asr_missing_fact_post_trim_and_empty_fountain(tmp_path: Path) -> None:
    proj = tmp_path / "asr_trim"
    proj.mkdir()
    fountain = proj / "source_original.fountain"
    fountain.write_text("INT. ROOM - NIGHT\n\nELIAS\nPay $24,800.\n", encoding="utf-8")
    (proj / "story_bible.json").write_text(json.dumps({"source_script_path": str(fountain), "characters": []}), encoding="utf-8")
    (proj / "shots_manifest.json").write_text(json.dumps({"shots": [{
        "shot_id": "S1", "audio_mode": "NATIVE_DIALOGUE", "dialogue": "Pay $24,800.", "target_trim_duration_s": 3.0,
    }]}), encoding="utf-8")

    # 1. ASR only transcribed "Pay" inside [0, 3] (missing "$24,800") -> MUST FAIL (not fall back to script)!
    (proj / "qc_audit_report.json").write_text(json.dumps({"per_shot_qc": {"S1": {
        "metrics": {"trim_window": {"trim_in_s": 0.0, "trim_out_s": 3.0},
                    "dialogue_qc": {"words": [{"word": "Pay", "start": 0.5, "end": 1.0}]}}
    }}}), encoding="utf-8")
    r1 = SFA.audit_project(proj, plan_only=True)
    assert r1["missing_high"] == 1 and r1["verification_status"] == "FAIL", r1

    # 2. "$24,800" starts at 3.1s (AFTER trim_out=3.0s) -> MUST FAIL (never credited by 150ms slop)!
    (proj / "qc_audit_report.json").write_text(json.dumps({"per_shot_qc": {"S1": {
        "metrics": {"trim_window": {"trim_in_s": 0.0, "trim_out_s": 3.0},
                    "dialogue_qc": {"words": [
                        {"word": "Pay", "start": 0.5, "end": 1.0},
                        {"word": "$24,800", "start": 3.1, "end": 3.8},
                    ]}}
    }}}), encoding="utf-8")
    r2 = SFA.audit_project(proj, plan_only=True)
    assert r2["missing_high"] == 1 and r2["verification_status"] == "FAIL", r2

    # 3. Empty Fountain -> PARTIAL, NEVER PASS!
    empty_p = tmp_path / "empty_fountain"
    empty_p.mkdir()
    ef = empty_p / "source_original.fountain"
    ef.write_text("Title: Empty\n\n", encoding="utf-8")
    (empty_p / "story_bible.json").write_text(json.dumps({"source_script_path": str(ef)}), encoding="utf-8")
    (empty_p / "shots_manifest.json").write_text('{"shots": []}', encoding="utf-8")
    r3 = SFA.audit_project(empty_p, plan_only=True)
    assert r3["verification_status"] == "PARTIAL" and r3.get("srt_error")


def test_h11_m02_effective_profile_real_validators_and_silent_action_precedence(tmp_path: Path) -> None:
    # H11: effective_profile MUST NOT report PASS on incomplete review, scoped/REJECT QC, RESTAGE scene_review, or stale EDL!
    proj = tmp_path / "bad_profile"
    (proj / "MASTER_OUTPUT").mkdir(parents=True)
    clip = proj / "S1.mp4"
    clip.write_bytes(b"clip-bytes" * 1000)
    (proj / "story_bible.json").write_text(json.dumps({"world_rules": {"scene_row_review_v1": True}}), encoding="utf-8")
    (proj / "shots_manifest.json").write_text(json.dumps({"shots": [{"shot_id": "S1"}]}), encoding="utf-8")
    (proj / "PREPROD_REVIEW.json").write_text(json.dumps({"lenses_verified": True}), encoding="utf-8")  # missing keyframes_blocked!
    (proj / "qc_audit_report.json").write_text(json.dumps({
        "audit_scope": "wave_1", "passed_clips": {"S1": str(clip)}, "per_shot_qc": {"S1": {"verdict": "REJECT"}}
    }), encoding="utf-8")
    (proj / "scene_review.json").write_text(json.dumps({"SC01": {"verdict": "RESTAGE"}}), encoding="utf-8")
    (proj / "MASTER_OUTPUT" / "edl_lock.json").write_text(json.dumps({"edl_sha256": "0" * 64, "entries": []}), encoding="utf-8")

    prof = EP.build_effective_profile(proj)
    assert prof["gates"]["preprod_review"]["status"] == "FAIL"
    assert prof["gates"]["qc_audit"]["status"] == "FAIL"
    assert prof["gates"]["scene_review"]["status"] == "FAIL"
    assert prof["gates"]["edl_lock"]["status"] == "STALE"

    # M02: SILENT_ACTION takes precedence even if stale voiceover_text metadata leaked onto shot!
    assert AnimaticBuilder._effective_vo_text({
        "audio_mode": "SILENT_ACTION", "voiceover_text": "Stale leaked VO", "narration": "Visual note"
    }) == ""


def test_astra_r2_p0_closure_all_new_counterexamples(tmp_path: Path, monkeypatch, capsys) -> None:
    """Direct regression proof for every Astra Round 2 P0.3, P0.4, P0.5, P0.6, P0.7, and P1 counterexample."""
    from muse_studio.core import sequence_continuity as SEQ

    # P0-03 (G09): Real B008 compound must_show where sanitizer strips "opens" while nouns stay in Setting/Set layout lock!
    bible_b008 = {
        "world_rules": {"cinema_staging_v2": True, "model_first_preprod_v1": True},
        "must_show": ["Fluorescent light clicks off and back on while Elias steps back and Mara opens the ledger without writing."],
        "characters": [{"id": "CHAR_M", "name": "Mara Venn", "look_verbatim": "Woman in charcoal cardigan.", "axis_gaze": "screen-right"}],
        "locations": [{
            "id": "LOC_ANNEX", "name": "Records Annex",
            "look_verbatim": "Oak intake counter with dark-green intake ledger on clerk side.",
            "set_facts": ["Oak intake counter holds the dark-green intake ledger on screen-left."],
        }],
    }
    b008 = [{
        "beat_id": "B008", "chapter_id": "CH01", "scene_id": "SC01", "location": "LOC_ANNEX",
        "characters_present": ["CHAR_M"], "framing": "Medium Shot",
        "action_summary": "Mara opens the closed dark-green intake ledger flat on her side of the oak counter, then rests still beside the blank page without writing.",
        "opening_state": "Mara standing behind the closed ledger on the oak counter.",
    }]
    man_b008 = ScreenplayCompiler.compile_shots(bible_b008, b008, strict_bible=False)
    assert man_b008["shots"][0].get("action_sanitized_from")
    cc_b008 = RV.code_checks(b008, bible_b008, man_b008)
    assert any(f["class"] == "PROMPT_ACTION_DROPPED" and f["severity"] == "HARD" and f["beat_id"] == "B008" for f in cc_b008), cc_b008

    # P0-04 (G06): Field-number swap, wrong giver, wrong giver+recipient, state opposition, and _must_show_cover parity!
    assert RV._must_show_semantic_mismatch("Case 4187 Lot 12", "Case 12 Lot 4187")[0] == "MUST_SHOW_NUMBER_MISMATCH"
    assert RV._must_show_semantic_mismatch("Elias hands the brass key to Mara.", "Anna hands the brass key to Mara.")[0] == "MUST_SHOW_GIVER_MISMATCH"
    assert RV._must_show_semantic_mismatch("Elias hands the brass key to Mara.", "Mara hands the brass key to Anna.")[0] == "MUST_SHOW_GIVER_MISMATCH"
    assert RV._must_show_semantic_mismatch("Mara opens the ledger.", "Mara stands beside the closed ledger.")[0] == "MUST_SHOW_STATE_OPPOSED"
    cov = RV._must_show_cover(
        [{"beat_id": "B1", "action_summary": "Mara hands Elias the brass key.", "opening_state": ""}],
        {"must_show": ["Elias hands the brass key to Mara."]},
    )
    assert cov[0]["covers"] == []

    # P0-05 + P0-07 (G13 & G08): Shared validator blocks ALL 3 Astra P0-05 bypasses AND effective_profile agrees 100%!
    proj = tmp_path / "p05_qc"
    proj.mkdir()
    clip = proj / "S1.mp4"
    clip.write_bytes(b"real-clip-bytes" * 2000)
    csha = _sha(clip)
    (proj / "shots_manifest.json").write_text(json.dumps({"shots": [{"shot_id": "S1", "scene_id": "SC1", "location": "LOC1"}]}), encoding="utf-8")
    (proj / "story_bible.json").write_text(json.dumps({"world_rules": {"model_first_preprod_v1": True}}), encoding="utf-8")
    called = []
    monkeypatch.setattr(CLI.MasterAssembler, "assemble_project", staticmethod(lambda **kw: called.append(kw) or {"success": True}))

    bad_qc_cases = [
        # 1. Missing SHA EVEN WITH --allow-unproven-audit!
        ({"passed_clips": {"S1": str(clip)}, "per_shot_qc": {"S1": {"verdict": "PASS"}}}, "CLIP_SHA256_MISMATCH"),
        # 2. verdict=REJECT with bare pin (no promote-take)!
        ({"passed_clips": {"S1": str(clip)}, "per_shot_qc": {"S1": {
            "verdict": "REJECT", "sha256": csha, "pin": {"allow_qc_reject": True, "why": "ok"}
        }}}, "QC_VERDICT_CONTRADICTION"),
        # 3. verdict=PASS, qc_verdict=REJECT with manual pin (missing selected_by=promote-take)!
        ({"passed_clips": {"S1": str(clip)}, "per_shot_qc": {"S1": {
            "verdict": "PASS", "qc_verdict": "REJECT", "sha256": csha, "pin": {"allow_qc_reject": True, "why": "ok"}
        }}}, "QC_VERDICT_CONTRADICTION"),
        # 4. Missing verdict!
        ({"passed_clips": {"S1": str(clip)}, "per_shot_qc": {"S1": {"sha256": csha}}}, "QC_VERDICT_CONTRADICTION"),
        # 5. Wrong SHA!
        ({"passed_clips": {"S1": str(clip)}, "per_shot_qc": {"S1": {"verdict": "PASS", "sha256": "f" * 64}}}, "CLIP_SHA256_MISMATCH"),
        # 6. promote-take missing copy_sha256!
        ({"passed_clips": {"S1": str(clip)}, "per_shot_qc": {"S1": {
            "verdict": "PASS", "qc_verdict": "REJECT", "selected_by": "promote-take",
            "pin": {"allow_qc_reject": True, "why": "checked"}, "sha256": csha
        }}}, "QC_VERDICT_CONTRADICTION"),
    ]
    for qc_doc, want_err in bad_qc_cases:
        (proj / "qc_audit_report.json").write_text(json.dumps(qc_doc), encoding="utf-8")
        rc = CLI._assemble(_asm_args(proj))  # note: _asm_args sets allow_unproven_audit=True!
        out = json.loads(capsys.readouterr().out)
        assert rc == 1 and out["error"] == want_err and called == [], (qc_doc, out)
        assert EP.build_effective_profile(proj)["gates"]["qc_audit"]["status"] == "FAIL", qc_doc

    # P0-06 (G17): Empty ASR [], ASR None, missing trim, short [0, 0.5] trim, and 30ms sliver overlap MUST ALL FAIL!
    sfa_dir = tmp_path / "p06_sfa"
    sfa_dir.mkdir()
    fn = sfa_dir / "source_original.fountain"
    fn.write_text("INT. ROOM - NIGHT\n\nELIAS\nPay $24,800.\n", encoding="utf-8")
    (sfa_dir / "story_bible.json").write_text(json.dumps({"source_script_path": str(fn), "characters": []}), encoding="utf-8")
    (sfa_dir / "shots_manifest.json").write_text(json.dumps({"shots": [{
        "shot_id": "S1", "audio_mode": "NATIVE_DIALOGUE", "dialogue": "Pay $24,800.", "target_trim_duration_s": 3.0,
    }]}), encoding="utf-8")
    for qc_metrics in (
        {"trim_window": {"trim_in_s": 0.0, "trim_out_s": 3.0}, "dialogue_qc": {"words": []}},
        {"trim_window": {"trim_in_s": 0.0, "trim_out_s": 3.0}, "dialogue_qc": {"words": None}},
        {"dialogue_qc": {"words": [{"word": "Pay", "start": 0.2, "end": 0.4}]}},  # missing trim_window
        {"trim_window": {"trim_in_s": 0.0, "trim_out_s": 0.5}, "dialogue_qc": {"words": [{"word": "Pay", "start": 0.1, "end": 0.3}]}},
        {"trim_window": {"trim_in_s": 0.0, "trim_out_s": 3.0}, "dialogue_qc": {"words": [
            {"word": "Pay", "start": 0.2, "end": 0.6},
            {"word": "$24,800", "start": 2.97, "end": 3.90},  # only 30ms inside trim!
        ]}},
    ):
        (sfa_dir / "qc_audit_report.json").write_text(json.dumps({"per_shot_qc": {"S1": {"metrics": qc_metrics}}}), encoding="utf-8")
        r = SFA.audit_project(sfa_dir, plan_only=True)
        assert r["missing_high"] == 1 and r["verification_status"] == "FAIL", (qc_metrics, r)

    # P1 (G03 + G07): 10s regression + local duplicate span caught; bare scene_transition="cut" & subtext do NOT exempt G07!
    srt_p = tmp_path / "p1.srt"
    srt_p.write_text("1\n00:00:00,000 --> 00:00:30,000\nLine one.\n\n2\n00:00:30,000 --> 00:01:00,000\nLine two.\n", encoding="utf-8")
    reg10 = SRTNormalizer.audit_srt_coverage(srt_p, [
        {"beat_id": "B1", "source_start_s": 20.0, "source_end_s": 35.0, "duration_s": 10.0},
        {"beat_id": "B2", "source_start_s": 10.0, "source_end_s": 60.0, "duration_s": 10.0},
    ])
    assert any("SOURCE_ORDER_REGRESSION" in e for e in reg10["errors"]), reg10
    dup10 = SRTNormalizer.audit_srt_coverage(srt_p, [
        {"beat_id": "B1", "source_start_s": 0.0, "source_end_s": 10.0, "duration_s": 10.0},
        {"beat_id": "B2", "source_start_s": 0.0, "source_end_s": 10.0, "duration_s": 10.0},
        {"beat_id": "B3", "source_start_s": 10.0, "source_end_s": 60.0, "duration_s": 10.0},
    ])
    assert any("DUPLICATE_SOURCE_SPAN" in e for e in dup10["errors"]), dup10
    iss_cut = SEQ.detect_pair_transition_issues(
        {"shot_id": "S1", "scene_id": "SC1", "location": "LOC_A", "characters_present": ["C1"], "framing": "MCU"},
        {"shot_id": "S2", "scene_id": "SC2", "location": "LOC_B", "characters_present": ["C1"], "framing": "MCU",
         "scene_transition": "cut", "subtext": "Hours later outside the building."},
    )
    assert any(i.startswith("SEQ_CROSS_SCENE_UNMOTIVATED_JUMP") for i in iss_cut), iss_cut


def test_astra_r3_p0a_g10_verify_schema_manifest_rerun_and_chapters_empty(lane_autopilot, tmp_path: Path) -> None:
    """Direct regression proof for R3-C01, R3-C02, and L01 across preprod_review, lane_autopilot, and effective_profile."""
    AP = lane_autopilot
    p = tmp_path / "r3_g10"
    (p / "preprod" / "review").mkdir(parents=True)
    (p / "preprod" / "answers").mkdir(parents=True)
    bible = {
        "story_id": "r3_g10",
        "world_rules": {"model_first_preprod_v1": True},
        "must_show": ["Mara opens the ledger without writing."],
        "characters": [{"id": "CHAR_M", "name": "Mara Venn", "look_verbatim": "Woman in charcoal wool cardigan.", "axis_gaze": "screen-right", "anchor_image": "CHAR_M.png"}],
        "locations": [{"id": "LOC_1", "name": "Records Annex", "look_verbatim": "Oak intake counter with dark-green ledger."}],
    }
    beats = [{
        "beat_id": "B008", "chapter_id": "CH01", "scene_id": "SC01", "location": "LOC_1",
        "characters_present": ["CHAR_M"], "framing": "Medium Shot", "preserve_prop_action": True,
        "action_summary": "Mara opens the dark-green intake ledger flat on the oak counter without writing.",
        "opening_state": "Mara standing behind the closed ledger on the oak counter.",
    }]
    (p / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    (p / "beats.json").write_text(json.dumps(beats), encoding="utf-8")
    man = ScreenplayCompiler.compile_shots(bible, beats, audio_mode="native_drama", strict_bible=True, long_shots=True)
    for sh in man["shots"]:
        sh["generability"] = {"level": "GREEN", "reasons": []}
    (p / "shots_manifest.json").write_text(json.dumps(man), encoding="utf-8")

    # Prepare & answer all 3 lenses cleanly -> review_gate exits 0 and both keyframe gates allow
    prep = RV.review_prepare(p)
    for t in prep["plan"]:
        Path(t["answer"]).write_text(json.dumps({"lens": t["lens"], "chapter_id": t["chapter_id"], "findings": []}), encoding="utf-8")
    code0, rep0 = RV.review_gate(p)
    assert code0 == 0 and rep0["lenses_verified"] is True and rep0["keyframes_blocked"] is False
    assert RV.keyframes_block(p) == "" and AP.keyframes_block(p) == ""
    assert EP.build_effective_profile(p)["gates"]["preprod_review"]["status"] == "PASS"

    rep_p = p / "PREPROD_REVIEW.json"
    st_p = p / "preprod" / "review" / "review_state.json"
    base_rep = json.loads(rep_p.read_text(encoding="utf-8"))
    base_st = st_p.read_text(encoding="utf-8")

    # R3-C01 + L01: ALL 9 bypass mutations MUST fail closed with parity across preprod_review, lane_autopilot & effective_profile!
    mutations = [
        ("delete review_state_sha256", {**base_rep, "reviewed_hashes": {k: v for k, v in base_rep["reviewed_hashes"].items() if k != "review_state_sha256"}}),
        ("forged verify={}", {**base_rep, "verify": {}}),
        ("obsolete checks_version", {**base_rep, "checks_version": "obsolete"}),
        ("negative hard_open", {**base_rep, "summary": {**base_rep["summary"], "hard_open": -1}}),
        ("bool exit_code=False", {**base_rep, "exit_code": False}),
        ("missing schema_version", {k: v for k, v in base_rep.items() if k != "schema_version"}),
        ("open HARD in findings list with summary.hard_open=0", {
            **base_rep,
            "findings": [{"class": "AXIS_MISMATCH", "severity": "HARD", "status": "open", "beat_id": "B008", "finding": "bad"}],
        }),
    ]
    for label, mutated in mutations:
        rep_p.write_text(json.dumps(mutated), encoding="utf-8")
        blk_r = RV.keyframes_block(p)
        blk_a = AP.keyframes_block(p)
        assert blk_r and blk_r == blk_a, (label, blk_r, blk_a)
        assert EP.build_effective_profile(p)["gates"]["preprod_review"]["status"] in ("FAIL", "PENDING"), label

    # Forged verify={} + deleted review_state.json -> BLOCK!
    st_p.unlink()
    rep_p.write_text(json.dumps({**base_rep, "verify": {}}), encoding="utf-8")
    assert RV.keyframes_block(p) and RV.keyframes_block(p) == AP.keyframes_block(p)
    # Forged verify block with fake verify_r01_state.json={} and valid hashes -> BLOCK!
    fake_vst = p / "preprod" / "review" / "verify_r01_state.json"
    fake_vst.write_text("{}", encoding="utf-8")
    fake_vans = p / "preprod" / "answers" / "verify_r01_continuity.json"
    fake_vans.write_text("{}", encoding="utf-8")
    rep_p.write_text(json.dumps({
        **base_rep,
        "verify": {"round": 1, "beats": ["B008"], "closed": 0, "kept_open": 0, "new": 0, "skipped": [], "answered": ["continuity"]},
        "reviewed_hashes": {
            **base_rep["reviewed_hashes"],
            "verify_state_sha256": _sha(fake_vst),
            "verify_answers_sha256": {fake_vans.name: _sha(fake_vans)},
        },
    }), encoding="utf-8")
    assert RV.keyframes_block(p) and RV.keyframes_block(p) == AP.keyframes_block(p)
    fake_vst.unlink()
    fake_vans.unlink()
    st_p.write_text(base_st, encoding="utf-8")
    rep_p.write_text(json.dumps(base_rep), encoding="utf-8")
    assert RV.keyframes_block(p) == "" and AP.keyframes_block(p) == ""

    # R3-C02 (#1) + P0-F: Edit ONLY shots_manifest.json B008 compiled prompt (without action_sanitized_from) ->
    # code_checks catches PROMPT_ACTION_DROPPED AND review_gate invalidates stale answers instead of rubber-stamping!
    man_tampered = json.loads((p / "shots_manifest.json").read_text(encoding="utf-8"))
    man_tampered["shots"][0]["compiled_prompt"] = man_tampered["shots"][0]["compiled_prompt"].replace(
        "opens the dark-green intake ledger flat", "stands beside the closed dark-green intake ledger"
    )
    (p / "shots_manifest.json").write_text(json.dumps(man_tampered), encoding="utf-8")
    cc_unmarked = RV.code_checks(beats, bible, man_tampered)
    assert any(f["class"] == "PROMPT_ACTION_DROPPED" and f["severity"] == "HARD" for f in cc_unmarked), cc_unmarked
    # Even if attacker deletes manifest_sha256 from review_state.json, review_gate still invalidates answers!
    st_nomsha = json.loads(st_p.read_text(encoding="utf-8"))
    st_nomsha.pop("manifest_sha256", None)
    st_p.write_text(json.dumps(st_nomsha), encoding="utf-8")
    code_t, rep_t = RV.review_gate(p)
    assert code_t == RV.EXIT_REVIEW_WAITING and rep_t["keyframes_blocked"] is True
    assert RV.keyframes_block(p) and RV.keyframes_block(p) == AP.keyframes_block(p)
    assert EP.build_effective_profile(p)["gates"]["preprod_review"]["status"] in ("FAIL", "PENDING")

    # Strict-bible B008 sanitizer test (matching production compile flags strict_bible=True, long_shots=True, cinema_staging_v2=True)
    bible_cs = {**bible, "world_rules": {**bible["world_rules"], "cinema_staging_v2": True}}
    beats_no_pres = [{k: v for k, v in beats[0].items() if k != "preserve_prop_action"}]
    man_strict_san = ScreenplayCompiler.compile_shots(
        bible_cs, beats_no_pres, audio_mode="native_drama", strict_bible=True, long_shots=True
    )
    assert man_strict_san["shots"][0].get("action_sanitized_from")
    cc_strict_san = RV.code_checks(beats_no_pres, bible_cs, man_strict_san)
    assert any(f["class"] == "PROMPT_ACTION_DROPPED" and f["severity"] == "HARD" and f["beat_id"] == "B008" for f in cc_strict_san)

    # R3-C02 (#2): Tampered review_state.json with chapters=[] and only 1 lens task -> review_gate MUST return EXIT_REVIEW_WAITING!
    (p / "shots_manifest.json").write_text(json.dumps(man), encoding="utf-8")
    prep2 = RV.review_prepare(p)
    only_one = prep2["plan"][:1]
    Path(only_one[0]["answer"]).write_text(json.dumps({"lens": only_one[0]["lens"], "chapter_id": "CH01", "findings": []}), encoding="utf-8")
    st_doc = json.loads(st_p.read_text(encoding="utf-8"))
    st_doc["chapters"] = []
    st_doc["lens_tasks"] = only_one
    st_p.write_text(json.dumps(st_doc), encoding="utf-8")
    code_one, rep_one = RV.review_gate(p)
    assert code_one == RV.EXIT_REVIEW_WAITING and rep_one["keyframes_blocked"] is True
    assert RV.keyframes_block(p) and RV.keyframes_block(p) == AP.keyframes_block(p)


def test_astra_r3_p0b_p0c_p0d_p0e_p0f_and_p1_all_counterexamples(tmp_path: Path, monkeypatch, capsys) -> None:
    """Direct regression proof for R3-C03, R3-C04, R3-C05, R3-H01, R3-H02, R3-H03, M06, M08, H01 single-cue, and B040 hands."""
    # P0-F / R3-H01: Wrong object, missing transfer verb, and wrong currency unit MUST fail semantic mismatch & coverage!
    assert RV._must_show_semantic_mismatch("Elias hands the brass key to Mara.", "Elias hands the brass ring to Mara.")[0] == "MUST_SHOW_OBJECT_MISMATCH"
    assert RV._must_show_semantic_mismatch("Elias hands the brass key to Mara.", "Elias stands by the brass key next to Mara.")[0] == "MUST_SHOW_ACTION_MISSING"
    assert RV._must_show_semantic_mismatch("Elias pays 12 dollars.", "Elias pays 12 euros.")[0] == "MUST_SHOW_UNIT_MISMATCH"
    cov_obj = RV._must_show_cover(
        [{"beat_id": "B1", "action_summary": "Elias hands the brass ring to Mara.", "opening_state": ""}],
        {"must_show": ["Elias hands the brass key to Mara."]},
    )
    assert cov_obj[0]["covers"] == []

    # P0-B / R3-C03: Master with S1 duration_s=8.0 vs EDL 3.0s MUST fail EDL_TIMELINE_MISMATCH, NOT write edl_lock.json,
    # AND effective_profile MUST mark BOTH master_lock and edl_lock as FAIL!
    p_edl = tmp_path / "r3_edl_dur"
    p_edl.mkdir()
    c1 = p_edl / "S1.mp4"
    c1.write_bytes(b"clip-s1-bytes" * 2000)
    c1_sha = _sha(c1)
    shots = [{"shot_id": "S1", "scene_id": "SC1", "location": "LOC1", "target_trim_duration_s": 3.0}]
    (p_edl / "shots_manifest.json").write_text(json.dumps({"shots": shots}), encoding="utf-8")
    (p_edl / "story_bible.json").write_text(json.dumps({"world_rules": {"model_first_preprod_v1": True}}), encoding="utf-8")
    qc_ok = {
        "passed_clips": {"S1": str(c1)},
        "per_shot_qc": {"S1": {"verdict": "PASS", "sha256": c1_sha, "metrics": {"trim_window": {"trim_in_s": 0.0, "trim_out_s": 3.0}}}},
    }
    (p_edl / "qc_audit_report.json").write_text(json.dumps(qc_ok), encoding="utf-8")
    def _fake_wrong_dur_master(**kw):
        mp = Path(kw["output_mp4"])
        mp.parent.mkdir(parents=True, exist_ok=True)
        mp.write_bytes(b"wrong-dur-mp4")
        (mp.parent / "master_lock.json").write_text(json.dumps({
            "master_mp4": mp.name, "sha256": _sha(mp), "super_log": [],
            "shot_timeline": [{"shot_id": "S1", "start_s": 0.0, "end_s": 8.0, "duration_s": 8.0}],
        }), encoding="utf-8")
        return {"success": True}
    monkeypatch.setattr(CLI.MasterAssembler, "assemble_project", staticmethod(_fake_wrong_dur_master))
    rc_dur = CLI._assemble(_asm_args(p_edl))
    out_dur = json.loads(capsys.readouterr().out)
    assert rc_dur == 1 and out_dur["error"] == "EDL_TIMELINE_MISMATCH", out_dur
    assert not (p_edl / "MASTER_OUTPUT" / EDL.EDL_LOCK_NAME).exists()
    prof_dur = EP.build_effective_profile(p_edl)
    assert prof_dur["gates"]["master_lock"]["status"] == "FAIL", prof_dur["gates"]
    assert prof_dur["gates"]["edl_lock"]["status"] == "FAIL", prof_dur["gates"]

    # P0-C / R3-C04 + M06: Missing trim with word outside target/master (3.1-3.8s > 3.0s), recommended_trim 8s vs target 3s,
    # malformed trim_out_s="bad", dialogue_qc missing "words", and master_lock missing shot_timeline -> ALL FAIL!
    p_sfa = tmp_path / "r3_sfa"
    (p_sfa / "MASTER_OUTPUT").mkdir(parents=True)
    fn = p_sfa / "source_original.fountain"
    fn.write_text("INT. ROOM - NIGHT\n\nELIAS\nPay $24,800.\n", encoding="utf-8")
    (p_sfa / "story_bible.json").write_text(json.dumps({"source_script_path": str(fn), "world_rules": {"model_first_preprod_v1": True}}), encoding="utf-8")
    (p_sfa / "shots_manifest.json").write_text(json.dumps({"shots": [{
        "shot_id": "S1", "audio_mode": "NATIVE_DIALOGUE", "dialogue": "Pay $24,800.", "target_trim_duration_s": 3.0,
    }]}), encoding="utf-8")
    mp = p_sfa / "MASTER_OUTPUT" / "final_master_1080p.mp4"
    mp.write_bytes(b"mp4-master")
    ml_good = {"master_mp4": mp.name, "sha256": _sha(mp), "super_log": [], "shot_timeline": [{"shot_id": "S1", "duration_s": 3.0}]}
    (p_sfa / "MASTER_OUTPUT" / "master_lock.json").write_text(json.dumps(ml_good), encoding="utf-8")
    words_outside = [
        {"word": "Pay", "start": 0.1, "end": 0.3},
        {"word": "$24,800", "start": 3.1, "end": 3.8},
    ]
    for q_rec in (
        {"metrics": {"dialogue_qc": {"words": words_outside}}},
        {"recommended_trim": [0.0, 8.0], "metrics": {"dialogue_qc": {"words": words_outside}}},
        {"metrics": {"trim_window": {"trim_in_s": 0.0, "trim_out_s": "bad"}, "dialogue_qc": {"words": words_outside}}},
        {"metrics": {"trim_window": {"trim_in_s": 0.0, "trim_out_s": 3.0}, "dialogue_qc": {"confidence": 0.9}}},
    ):
        (p_sfa / "qc_audit_report.json").write_text(json.dumps({"per_shot_qc": {"S1": q_rec}}), encoding="utf-8")
        r_plan = SFA.audit_project(p_sfa, plan_only=True)
        r_mast = SFA.audit_project(p_sfa, master_path=mp)
        assert r_plan["missing_high"] == 1 and r_plan["verification_status"] == "FAIL", (q_rec, r_plan)
        assert r_mast["missing_high"] == 1 and r_mast["verification_status"] == "FAIL", (q_rec, r_mast)
    # M06: master_lock with valid sha256 + size_bytes but missing shot_timeline -> credits 0 shots, timeline_error FAIL!
    (p_sfa / "MASTER_OUTPUT" / "master_lock.json").write_text(json.dumps({
        "master_mp4": mp.name, "sha256": _sha(mp), "size_bytes": mp.stat().st_size, "super_log": []
    }), encoding="utf-8")
    (p_sfa / "qc_audit_report.json").write_text(json.dumps({"per_shot_qc": {"S1": {
        "metrics": {"trim_window": {"trim_in_s": 0.0, "trim_out_s": 3.0},
                    "dialogue_qc": {"words": [{"word": "Pay", "start": 0.1, "end": 0.3}, {"word": "$24,800", "start": 0.5, "end": 1.2}]}}
    }}}), encoding="utf-8")
    r_m06 = SFA.audit_project(p_sfa, master_path=mp)
    assert r_m06.get("timeline_error") and r_m06["missing_high"] == 1 and r_m06["verification_status"] == "FAIL", r_m06

    # P0-D / R3-C05: SRT source 'Pay $24,800.' where master ASR only keeps 'Pay' -> _master_story_fact_gate MUST fail (ok=False)!
    p_srt = tmp_path / "r3_srt_gate"
    (p_srt / "MASTER_OUTPUT").mkdir(parents=True)
    srt_f = p_srt / "source.srt"
    srt_f.write_text("1\n00:00:00,000 --> 00:00:03,000\nPay $24,800.\n", encoding="utf-8")
    bible_srt = {"source_srt_path": str(srt_f), "world_rules": {"model_first_preprod_v1": True}}
    (p_srt / "story_bible.json").write_text(json.dumps(bible_srt), encoding="utf-8")
    (p_srt / "shots_manifest.json").write_text(json.dumps({"shots": [{
        "shot_id": "S1", "audio_mode": "NATIVE_DIALOGUE", "dialogue": "Pay $24,800.", "target_trim_duration_s": 3.0,
        "source_start_s": 0.0, "source_end_s": 3.0,
    }]}), encoding="utf-8")
    mp2 = p_srt / "MASTER_OUTPUT" / "final_master_1080p.mp4"
    mp2.write_bytes(b"mp4-srt-master")
    (p_srt / "MASTER_OUTPUT" / "master_lock.json").write_text(json.dumps({
        "master_mp4": mp2.name, "sha256": _sha(mp2), "super_log": [], "shot_timeline": [{"shot_id": "S1", "duration_s": 3.0}]
    }), encoding="utf-8")
    (p_srt / "qc_audit_report.json").write_text(json.dumps({"per_shot_qc": {"S1": {
        "metrics": {"trim_window": {"trim_in_s": 0.0, "trim_out_s": 3.0},
                    "dialogue_qc": {"words": [{"word": "Pay", "start": 0.1, "end": 0.4}]}}
    }}}), encoding="utf-8")
    gate_srt = CLI._master_story_fact_gate(p_srt, bible_srt, mp2)
    assert gate_srt is not None and gate_srt["ok"] is False and gate_srt["missing_high"] == 1, gate_srt
    # Empty ASR words=[] with 0 HIGH facts (PARTIAL) -> _master_story_fact_gate MUST still return ok=False!
    srt_f.write_text("1\n00:00:00,000 --> 00:00:03,000\nHello there.\n", encoding="utf-8")
    (p_srt / "shots_manifest.json").write_text(json.dumps({"shots": [{
        "shot_id": "S1", "audio_mode": "NATIVE_DIALOGUE", "dialogue": "Hello there.", "target_trim_duration_s": 3.0,
        "source_start_s": 0.0, "source_end_s": 3.0,
    }]}), encoding="utf-8")
    (p_srt / "qc_audit_report.json").write_text(json.dumps({"per_shot_qc": {"S1": {
        "metrics": {"trim_window": {"trim_in_s": 0.0, "trim_out_s": 3.0}, "dialogue_qc": {"words": []}}
    }}}), encoding="utf-8")
    gate_empty_asr = CLI._master_story_fact_gate(p_srt, bible_srt, mp2)
    assert gate_empty_asr is not None and gate_empty_asr["ok"] is False and gate_empty_asr.get("asr_error"), gate_empty_asr

    # P0-E / R3-H02, R3-H03, M08: Exact CLI <-> effective_profile parity for judge pin, reviewer/trim provenance,
    # hand_placed empty fingerprint, missing render fingerprint, model-first OFF, AND unreadable hash!
    p_qc = tmp_path / "r3_qc_parity"
    p_qc.mkdir()
    clip_q = p_qc / "S1.mp4"
    clip_q.write_bytes(b"clip-qc-parity" * 2000)
    qsha = _sha(clip_q)
    (p_qc / "shots_manifest.json").write_text(json.dumps({"shots": [{"shot_id": "S1", "scene_id": "SC1", "location": "LOC1"}]}), encoding="utf-8")
    (p_qc / "story_bible.json").write_text(json.dumps({"world_rules": {"model_first_preprod_v1": True}}), encoding="utf-8")
    called_q = []
    monkeypatch.setattr(CLI.MasterAssembler, "assemble_project", staticmethod(lambda **kw: called_q.append(kw) or {"success": True}))
    # 1. Judge pin with empty stamps & new defect -> BOTH _assemble and effective_profile BLOCK!
    (p_qc / "qc_audit_report.json").write_text(json.dumps({
        "passed_clips": {"S1": str(clip_q)},
        "per_shot_qc": {"S1": {
            "verdict": "PASS", "qc_verdict": "REJECT", "selected_by": "promote-take",
            "copy_sha256": qsha, "sha256": qsha, "defects": ["NEW_DEFECT"],
            "pin": {"allow_qc_reject": True, "why": "checked", "approved_by": "lead", "trim_in_s": 0.0, "trim_out_s": 3.0, "judge": {}},
        }},
    }), encoding="utf-8")
    rc_j = CLI._assemble(_asm_args(p_qc))
    out_j = json.loads(capsys.readouterr().out)
    assert rc_j == 1 and out_j["error"] == "QC_VERDICT_CONTRADICTION" and called_q == []
    assert EP.build_effective_profile(p_qc)["gates"]["qc_audit"]["status"] == "FAIL"
    # 2. Promote-take missing reviewer & trim binding in model_first_preprod_v1=True -> BOTH BLOCK!
    (p_qc / "qc_audit_report.json").write_text(json.dumps({
        "passed_clips": {"S1": str(clip_q)},
        "per_shot_qc": {"S1": {
            "verdict": "PASS", "qc_verdict": "REJECT", "selected_by": "promote-take",
            "copy_sha256": qsha, "sha256": qsha,
            "pin": {"allow_qc_reject": True, "why": "checked"},
        }},
    }), encoding="utf-8")
    rc_p = CLI._assemble(_asm_args(p_qc))
    out_p = json.loads(capsys.readouterr().out)
    assert rc_p == 1 and out_p["error"] == "QC_VERDICT_CONTRADICTION" and called_q == []
    assert EP.build_effective_profile(p_qc)["gates"]["qc_audit"]["status"] == "FAIL"
    # 3. Hand-placed empty fingerprint without --allow-unproven-audit in model_first=True -> BOTH BLOCK!
    (p_qc / "qc_audit_report.json").write_text(json.dumps({
        "passed_clips": {"S1": str(clip_q)},
        "per_shot_qc": {"S1": {"verdict": "PASS", "sha256": qsha, "fingerprint": ""}},
    }), encoding="utf-8")
    rc_hp = CLI._assemble(_asm_args(p_qc, allow_unproven_audit=False))
    out_hp = json.loads(capsys.readouterr().out)
    assert rc_hp == 1 and out_hp["error"] == "QC_AUDIT_STALE" and called_q == []
    assert EP.build_effective_profile(p_qc)["gates"]["qc_audit"]["status"] == "FAIL"
    # 4. M08 explicit unreadable hash test (hash_fn -> None -> structured CLIP_HASH_UNREADABLE, no crash!)
    monkeypatch.setattr(CLI, "_file_sha256", lambda _path: None)
    (p_qc / "qc_audit_report.json").write_text(json.dumps({
        "passed_clips": {"S1": str(clip_q)},
        "per_shot_qc": {"S1": {"verdict": "PASS", "sha256": qsha}},
    }), encoding="utf-8")
    rc_u = CLI._assemble(_asm_args(p_qc))
    out_u = json.loads(capsys.readouterr().out)
    assert rc_u == 1 and out_u["error"] == "CLIP_SHA256_MISMATCH" and out_u["shots"]["S1"]["reason"] == "CLIP_HASH_UNREADABLE"
    assert called_q == []
    # 5. R3-H02: model_first_preprod_v1=OFF policy parity between cli._assemble() and effective_profile!
    monkeypatch.undo()
    monkeypatch.setattr(CLI.MasterAssembler, "assemble_project", staticmethod(lambda **kw: called_q.append(kw) or {"success": True}))
    p_off = tmp_path / "r3_qc_mf_off"
    p_off.mkdir()
    clip_off = p_off / "S1.mp4"
    clip_off.write_bytes(b"clip-off" * 2000)
    (p_off / "shots_manifest.json").write_text(json.dumps({"shots": [{"shot_id": "S1", "scene_id": "SC1", "location": "LOC1"}]}), encoding="utf-8")
    (p_off / "story_bible.json").write_text(json.dumps({"world_rules": {}}), encoding="utf-8")
    # Hand-placed take with fingerprint="" and verdict="PASS" under model-first OFF -> BOTH allow!
    (p_off / "qc_audit_report.json").write_text(json.dumps({
        "passed_clips": {"S1": str(clip_off)},
        "per_shot_qc": {"S1": {"verdict": "PASS", "fingerprint": ""}},
    }), encoding="utf-8")
    rc_off_ok = CLI._assemble(_asm_args(p_off, allow_unproven_audit=False))
    capsys.readouterr()
    assert rc_off_ok == 0 and EP.build_effective_profile(p_off)["gates"]["qc_audit"]["status"] == "PASS"
    # Missing render fingerprint (not hand-placed) under model-first OFF without --allow-unproven-audit -> BOTH FAIL!
    (p_off / "qc_audit_report.json").write_text(json.dumps({
        "passed_clips": {"S1": str(clip_off)},
        "per_shot_qc": {"S1": {"verdict": "PASS"}},
    }), encoding="utf-8")
    rc_off_fp = CLI._assemble(_asm_args(p_off, allow_unproven_audit=False))
    out_off_fp = json.loads(capsys.readouterr().out)
    assert rc_off_fp == 1 and out_off_fp["error"] == "QC_AUDIT_STALE"
    assert EP.build_effective_profile(p_off)["gates"]["qc_audit"]["status"] == "FAIL"

    # P1 (H01 single cue drop): dropping ONLY cue 2 from a 4-cue SRT MUST fail UNCOVERED_SRT_CUES!
    srt_4 = tmp_path / "four_cues.srt"
    srt_4.write_text(
        "1\n00:00:00,000 --> 00:00:10,000\nLine one.\n\n"
        "2\n00:00:10,000 --> 00:00:18,000\nLine two dropped.\n\n"
        "3\n00:00:18,000 --> 00:00:30,000\nLine three.\n\n"
        "4\n00:00:30,000 --> 00:00:40,000\nLine four.\n",
        encoding="utf-8",
    )
    cov_drop2 = SRTNormalizer.audit_srt_coverage(srt_4, [
        {"beat_id": "B1", "source_start_s": 0.0, "source_end_s": 10.0, "duration_s": 5.0},
        {"beat_id": "B3", "source_start_s": 18.0, "source_end_s": 30.0, "duration_s": 5.0},
        {"beat_id": "B4", "source_start_s": 30.0, "source_end_s": 40.0, "duration_s": 5.0},
    ])
    assert not cov_drop2["passed"] and cov_drop2["uncovered_cue_indices"] == [2]
    assert any("UNCOVERED_SRT_CUES" in e for e in cov_drop2["errors"]), cov_drop2

    # P1 (B040 pocketed-hands prompt hygiene): multi-person preserve_prop_action beat with hands in coat pockets
    # MUST NOT emit the ambiguous "Both hands clearly visible with five distinct fingers each"!
    bible_b40 = {
        "world_rules": {"cinema_staging_v2": True, "model_first_preprod_v1": True},
        "characters": [
            {"id": "CHAR_M", "name": "Mara Venn", "look_verbatim": "Woman in wool coat.", "axis_gaze": "screen-right", "anchor_image": "CHAR_M.png"},
            {"id": "CHAR_E", "name": "Elias Rowe", "look_verbatim": "Man in olive jacket.", "axis_gaze": "screen-left", "anchor_image": "CHAR_E.png"},
        ],
        "locations": [{"id": "LOC_W", "name": "Service Walk", "location_type": "EXT", "look_verbatim": "Wet gate ledge."}],
    }
    beats_b40 = [{
        "beat_id": "B040", "chapter_id": "CH01", "scene_id": "SC02", "location": "LOC_W",
        "characters_present": ["CHAR_M", "CHAR_E"], "framing": "Medium Two-Shot", "preserve_prop_action": True,
        "action_summary": "Elias lowers the brass key onto the ledge while Mara keeps her hands in her coat pockets.",
        "opening_state": "Mara standing motionless on screen-left with hands inside her coat pockets and Elias holding the brass key.",
    }]
    man_b40 = ScreenplayCompiler.compile_shots(bible_b40, beats_b40, strict_bible=True)
    p40 = man_b40["shots"][0]["compiled_prompt"]
    assert "Both hands clearly visible with five distinct fingers each" not in p40
    assert "pocketed hands remain hidden" in p40.lower()


def test_astra_r4_p0_1_to_5_and_p1_all_counterexamples(lane_autopilot, tmp_path: Path, monkeypatch, capsys) -> None:
    """Direct regression proof for EVERY Astra Round 4 finding: R4-C01..C05, R4-H01..H04, and P1 H01 3-cue/0.01s."""
    # --- P0-1 (R4-C01 + R4-H01) & P0-5 (R4-H04): G10 state/version/header tamper + clause-bound transfer checks ---
    AP = lane_autopilot
    p1 = tmp_path / "r4_g10"
    (p1 / "preprod" / "review").mkdir(parents=True)
    (p1 / "preprod" / "answers").mkdir(parents=True)
    bible_r4 = {
        "story_id": "r4_g10",
        "world_rules": {"model_first_preprod_v1": True, "review_s1_v1": True, "gap_g7_v1": True},
        "must_show": ["Mara opens the ledger without writing."],
        "characters": [{"id": "CHAR_M", "name": "Mara Venn", "look_verbatim": "Woman in charcoal wool cardigan.", "axis_gaze": "screen-right", "anchor_image": "CHAR_M.png"}],
        "locations": [{"id": "LOC_1", "name": "Records Annex", "look_verbatim": "Oak intake counter with dark-green ledger."}],
    }
    beats_r4 = [{
        "beat_id": "B008", "chapter_id": "CH01", "scene_id": "SC01", "location": "LOC_1",
        "characters_present": ["CHAR_M"], "framing": "Medium Shot", "preserve_prop_action": True,
        "action_summary": "Mara opens the dark-green intake ledger flat on the oak counter without writing.",
        "opening_state": "Mara standing behind the closed ledger on the oak counter.",
    }]
    (p1 / "story_bible.json").write_text(json.dumps(bible_r4), encoding="utf-8")
    (p1 / "beats.json").write_text(json.dumps(beats_r4), encoding="utf-8")
    man_r4 = ScreenplayCompiler.compile_shots(bible_r4, beats_r4, audio_mode="native_drama", strict_bible=True, long_shots=True)
    for sh in man_r4["shots"]:
        sh["generability"] = {"level": "GREEN", "reasons": []}
    (p1 / "shots_manifest.json").write_text(json.dumps(man_r4), encoding="utf-8")
    prep = RV.review_prepare(p1)
    for t in prep["plan"]:
        Path(t["answer"]).write_text(json.dumps({"lens": t["lens"], "chapter_id": t["chapter_id"], "findings": []}), encoding="utf-8")
    c0, _ = RV.review_gate(p1)
    assert c0 == 0 and RV.keyframes_block(p1) == "" and AP.keyframes_block(p1) == ""

    rep_p = p1 / "PREPROD_REVIEW.json"
    st_p = p1 / "preprod" / "review" / "review_state.json"
    base_rep = json.loads(rep_p.read_text(encoding="utf-8"))
    # R4-H01: forged schema_version & downgraded checks_version (/4+gap-g7/1 -> /3) MUST BLOCK on both KF gates & profile!
    for bad_ver in (
        {**base_rep, "schema_version": "forged/99"},
        {**base_rep, "checks_version": "preprod-review/3"},
    ):
        rep_p.write_text(json.dumps(bad_ver), encoding="utf-8")
        br, ba = RV.keyframes_block(p1), AP.keyframes_block(p1)
        assert br and br == ba, (bad_ver, br, ba)
        assert EP.build_effective_profile(p1)["gates"]["preprod_review"]["status"] == "FAIL"
    rep_p.write_text(json.dumps(base_rep), encoding="utf-8")

    # R4-C01: Alter B008 compiled prompt to [0.50-9.5s] AND delete chapter_hashes (keeping stale manifest_sha256) ->
    # code_checks catches PROMPT_ACTION_DROPPED AND review_gate MUST return EXIT_REVIEW_WAITING (never rubber-stamp)!
    m_alt = json.loads((p1 / "shots_manifest.json").read_text(encoding="utf-8"))
    m_alt["shots"][0]["compiled_prompt"] = (
        "Setting: Oak intake counter with dark-green ledger. "
        "[0-0.5s] Mara standing behind the closed ledger. "
        "[0.50-9.5s] Mara stands beside the closed ledger."
    )
    (p1 / "shots_manifest.json").write_text(json.dumps(m_alt), encoding="utf-8")
    cc_050 = RV.code_checks(beats_r4, bible_r4, m_alt)
    assert any(f["class"] == "PROMPT_ACTION_DROPPED" and f["severity"] == "HARD" for f in cc_050), cc_050
    # Even with timestamp bracket header completely stripped, PROMPT_ACTION_DROPPED still fires!
    m_nohdr = json.loads(json.dumps(m_alt))
    m_nohdr["shots"][0]["compiled_prompt"] = "Setting: Oak intake counter. Mara stands beside the closed ledger."
    cc_nohdr = RV.code_checks(beats_r4, bible_r4, m_nohdr)
    assert any(f["class"] == "PROMPT_ACTION_DROPPED" and f["severity"] == "HARD" for f in cc_nohdr), cc_nohdr

    st_no_ch = json.loads(st_p.read_text(encoding="utf-8"))
    st_no_ch.pop("chapter_hashes", None)
    st_p.write_text(json.dumps(st_no_ch), encoding="utf-8")
    c_rerun, rep_rerun = RV.review_gate(p1)
    assert c_rerun == RV.EXIT_REVIEW_WAITING and rep_rerun["keyframes_blocked"] is True
    assert RV.keyframes_block(p1) and RV.keyframes_block(p1) == AP.keyframes_block(p1)
    assert EP.build_effective_profile(p1)["gates"]["preprod_review"]["status"] in ("FAIL", "PENDING")

    # P0-5 / R4-H04: Clause-bound transferred object & nominal 'his hands' counterexamples!
    req_k = "Elias hands the brass key to Mara."
    cand_ring_desk = "Elias hands the brass ring to Mara. The brass key stays on the desk."
    cand_pockets = "Elias stands by the brass key next to Mara, his hands in his pockets."
    assert RV._must_show_semantic_mismatch(req_k, cand_ring_desk)[0] == "MUST_SHOW_OBJECT_MISMATCH"
    assert RV._must_show_semantic_mismatch(req_k, cand_pockets)[0] == "MUST_SHOW_ACTION_MISSING"
    assert RV._must_show_cover([{"beat_id": "B1", "action_summary": cand_ring_desk, "opening_state": ""}], {"must_show": [req_k]})[0]["covers"] == []
    assert RV._must_show_cover([{"beat_id": "B1", "action_summary": cand_pockets, "opening_state": ""}], {"must_show": [req_k]})[0]["covers"] == []

    # --- P0-2 (R4-C02 + R4-C03): Strict master_lock timeline, SHA, and missing master_lock enforcement ---
    p2 = tmp_path / "r4_g15"
    p2.mkdir()
    c1 = p2 / "S1.mp4"
    c1.write_bytes(b"clip-r4-s1" * 2000)
    c1_sha = _sha(c1)
    (p2 / "shots_manifest.json").write_text(json.dumps({"shots": [{"shot_id": "S1", "scene_id": "SC1", "location": "LOC1", "target_trim_duration_s": 3.0}]}), encoding="utf-8")
    (p2 / "story_bible.json").write_text(json.dumps({"world_rules": {}}), encoding="utf-8")
    (p2 / "qc_audit_report.json").write_text(json.dumps({
        "passed_clips": {"S1": str(c1)},
        "per_shot_qc": {"S1": {"verdict": "PASS", "sha256": c1_sha, "fingerprint": "", "metrics": {"trim_window": {"trim_in_s": 0.0, "trim_out_s": 3.0}}}},
    }), encoding="utf-8")

    # R4-C02: Every malformed/missing/conflicting/non-contiguous timeline row MUST fail EDL_TIMELINE_MISMATCH & NOT write edl_lock.json!
    bad_timelines = [
        [{"shot_id": "S1"}],
        [{"shot_id": "S1", "duration_s": "8"}],
        [{"shot_id": "S1", "start_s": 0.0, "end_s": 8.0, "duration_s": 3.0}],
        [{"shot_id": "S1", "start_s": 10.0, "end_s": 13.0, "duration_s": 3.0}],
        [{"shot_id": "S1", "start_s": 0.0, "duration_s": 3.0, "trim_out_s": "bad"}],
    ]
    for bad_tl in bad_timelines:
        def _fake_tl(tl=bad_tl, **kw):
            mp = Path(kw["output_mp4"])
            mp.parent.mkdir(parents=True, exist_ok=True)
            mp.write_bytes(b"master-r4-bytes")
            edl_p = mp.parent / EDL.EDL_LOCK_NAME
            if edl_p.exists():
                edl_p.unlink()
            (mp.parent / "master_lock.json").write_text(json.dumps({
                "master_mp4": mp.name, "sha256": _sha(mp), "size_bytes": mp.stat().st_size, "super_log": [], "shot_timeline": tl,
            }), encoding="utf-8")
            return {"success": True}
        monkeypatch.setattr(CLI.MasterAssembler, "assemble_project", staticmethod(_fake_tl))
        rc_b = CLI._assemble(_asm_args(p2, allow_unproven_audit=False))
        out_b = json.loads(capsys.readouterr().out)
        assert rc_b == 1 and out_b["error"] == "EDL_TIMELINE_MISMATCH", (bad_tl, out_b)
        assert not (p2 / "MASTER_OUTPUT" / EDL.EDL_LOCK_NAME).exists(), bad_tl
        prof_b = EP.build_effective_profile(p2)
        assert prof_b["gates"]["master_lock"]["status"] == "FAIL" and prof_b["gates"]["edl_lock"]["status"] == "FAIL", (bad_tl, prof_b["gates"])

    # R4-C03: Missing master_lock.json AND wrong master_lock SHA (even when model-first OFF) MUST fail & NEVER write edl_lock.json!
    def _fake_no_lock(**kw):
        mp = Path(kw["output_mp4"])
        mp.parent.mkdir(parents=True, exist_ok=True)
        mp.write_bytes(b"master-no-lock")
        for fn_rm in ("master_lock.json", EDL.EDL_LOCK_NAME):
            if (mp.parent / fn_rm).exists():
                (mp.parent / fn_rm).unlink()
        return {"success": True}
    monkeypatch.setattr(CLI.MasterAssembler, "assemble_project", staticmethod(_fake_no_lock))
    rc_nl = CLI._assemble(_asm_args(p2, allow_unproven_audit=False))
    out_nl = json.loads(capsys.readouterr().out)
    assert rc_nl == 1 and out_nl["error"] == "MASTER_LOCK_MISSING"
    assert not (p2 / "MASTER_OUTPUT" / EDL.EDL_LOCK_NAME).exists()

    def _fake_bad_sha(**kw):
        mp = Path(kw["output_mp4"])
        mp.parent.mkdir(parents=True, exist_ok=True)
        mp.write_bytes(b"master-real-bytes")
        if (mp.parent / EDL.EDL_LOCK_NAME).exists():
            (mp.parent / EDL.EDL_LOCK_NAME).unlink()
        (mp.parent / "master_lock.json").write_text(json.dumps({
            "master_mp4": mp.name, "sha256": "0" * 64, "size_bytes": mp.stat().st_size, "super_log": [],
            "shot_timeline": [{"shot_id": "S1", "start_s": 0.0, "end_s": 3.0, "duration_s": 3.0}],
        }), encoding="utf-8")
        return {"success": True}
    monkeypatch.setattr(CLI.MasterAssembler, "assemble_project", staticmethod(_fake_bad_sha))
    rc_bs = CLI._assemble(_asm_args(p2, allow_unproven_audit=False))
    out_bs = json.loads(capsys.readouterr().out)
    assert rc_bs == 1 and out_bs["error"] == "MASTER_LOCK_SHA_MISMATCH"
    assert not (p2 / "MASTER_OUTPUT" / EDL.EDL_LOCK_NAME).exists()
    prof_bs = EP.build_effective_profile(p2)
    assert prof_bs["gates"]["master_lock"]["status"] == "FAIL" and prof_bs["gates"]["edl_lock"]["status"] == "FAIL"

    # --- P0-3 (R4-C04 + R4-C05): Shared trim resolver ([2,8] never shifts [0,3]) & master missing ASR MUST FAIL ---
    p3 = tmp_path / "r4_g17"
    (p3 / "MASTER_OUTPUT").mkdir(parents=True)
    fn3 = p3 / "source_original.fountain"
    fn3.write_text("INT. ROOM - NIGHT\n\nELIAS\nPay $24,800.\n", encoding="utf-8")
    bible3 = {"source_script_path": str(fn3), "world_rules": {"model_first_preprod_v1": True}}
    (p3 / "story_bible.json").write_text(json.dumps(bible3), encoding="utf-8")
    (p3 / "shots_manifest.json").write_text(json.dumps({"shots": [{
        "shot_id": "S1", "audio_mode": "NATIVE_DIALOGUE", "dialogue": "Pay $24,800.", "target_trim_duration_s": 3.0,
    }]}), encoding="utf-8")
    mp3 = p3 / "MASTER_OUTPUT" / "final_master_1080p.mp4"
    mp3.write_bytes(b"mp4-r4-g17")
    (p3 / "MASTER_OUTPUT" / "master_lock.json").write_text(json.dumps({
        "master_mp4": mp3.name, "sha256": _sha(mp3), "size_bytes": mp3.stat().st_size, "super_log": [],
        "shot_timeline": [{"shot_id": "S1", "start_s": 0.0, "end_s": 3.0, "duration_s": 3.0}],
    }), encoding="utf-8")
    # R4-C04: recommended_trim=[2, 8] + target=3.0 + words $24,800 at [3.1, 3.8] -> trim is [0.0, 3.0], NOT [2.0, 5.0] -> FAIL!
    (p3 / "qc_audit_report.json").write_text(json.dumps({"per_shot_qc": {"S1": {
        "recommended_trim": [2.0, 8.0],
        "metrics": {"dialogue_qc": {"words": [{"word": "Pay", "start": 0.1, "end": 0.3}, {"word": "$24,800", "start": 3.1, "end": 3.8}]}},
    }}}), encoding="utf-8")
    assert EDL.resolve_shot_trim({"target_trim_duration_s": 3.0}, {"recommended_trim": [2.0, 8.0]}, master_dur=3.0) == (0.0, 3.0, False)
    r_c04 = SFA.audit_project(p3, master_path=mp3)
    assert r_c04["missing_high"] == 1 and r_c04["verification_status"] == "FAIL", r_c04
    g_c04 = CLI._master_story_fact_gate(p3, bible3, mp3)
    assert g_c04 is not None and g_c04["ok"] is False and g_c04["missing_high"] == 1, g_c04

    # R4-C05: Master NATIVE_DIALOGUE shot with NO ASR in QC metrics at all -> MUST FAIL (never credit planned dialogue)!
    (p3 / "qc_audit_report.json").write_text(json.dumps({"per_shot_qc": {"S1": {"verdict": "PASS", "metrics": {}}}}), encoding="utf-8")
    r_c05 = SFA.audit_project(p3, master_path=mp3)
    assert r_c05["missing_high"] == 1 and r_c05["verification_status"] == "FAIL" and "S1" in (r_c05.get("asr_unverified_shots") or []), r_c05
    g_c05 = CLI._master_story_fact_gate(p3, bible3, mp3)
    assert g_c05 is not None and g_c05["ok"] is False and g_c05.get("asr_error"), g_c05

    # --- P0-4 (R4-H02 + R4-H03): Strict reviewer trim binding & passed_clips vs failed_or_missing contradiction ---
    p4 = tmp_path / "r4_g13"
    p4.mkdir()
    c4 = p4 / "S1.mp4"
    c4.write_bytes(b"clip-r4-g13" * 2000)
    c4_sha = _sha(c4)
    (p4 / "shots_manifest.json").write_text(json.dumps({"shots": [{"shot_id": "S1", "scene_id": "SC1", "location": "LOC1"}]}), encoding="utf-8")
    (p4 / "story_bible.json").write_text(json.dumps({"world_rules": {"model_first_preprod_v1": True}}), encoding="utf-8")
    called4 = []
    monkeypatch.setattr(CLI.MasterAssembler, "assemble_project", staticmethod(lambda **kw: called4.append(kw) or {"success": True}))
    bad_r4_pins = [
        # Missing trim in pin even though metrics.trim_window=[0,3] exists!
        {"allow_qc_reject": True, "why": "ok", "approved_by": "lead"},
        # Pin trim [5,8] disagrees with metrics.trim_window [0,3]!
        {"allow_qc_reject": True, "why": "ok", "approved_by": "lead", "trim_in_s": 5.0, "trim_out_s": 8.0},
        # Non-numeric pin trim "bad"/"bad"!
        {"allow_qc_reject": True, "why": "ok", "approved_by": "lead", "trim_in_s": "bad", "trim_out_s": "bad"},
    ]
    for bpin in bad_r4_pins:
        (p4 / "qc_audit_report.json").write_text(json.dumps({
            "passed_clips": {"S1": str(c4)},
            "per_shot_qc": {"S1": {
                "verdict": "PASS", "qc_verdict": "REJECT", "selected_by": "promote-take",
                "copy_sha256": c4_sha, "sha256": c4_sha, "pin": bpin,
                "metrics": {"trim_window": {"trim_in_s": 0.0, "trim_out_s": 3.0}},
            }},
        }), encoding="utf-8")
        rc_bp = CLI._assemble(_asm_args(p4))
        out_bp = json.loads(capsys.readouterr().out)
        assert rc_bp == 1 and out_bp["error"] == "QC_VERDICT_CONTRADICTION" and called4 == [], (bpin, out_bp)
        assert EP.build_effective_profile(p4)["gates"]["qc_audit"]["status"] == "FAIL", bpin

    # R4-H03: S1 in BOTH passed_clips and failed_or_missing -> BOTH CLI & effective_profile FAIL!
    (p4 / "qc_audit_report.json").write_text(json.dumps({
        "passed_clips": {"S1": str(c4)},
        "failed_or_missing": [{"shot_id": "S1", "reason": "REJECT"}],
        "per_shot_qc": {"S1": {"verdict": "PASS", "sha256": c4_sha}},
    }), encoding="utf-8")
    rc_fm = CLI._assemble(_asm_args(p4))
    out_fm = json.loads(capsys.readouterr().out)
    assert rc_fm == 1 and out_fm["error"] == "QC_VERDICT_CONTRADICTION" and called4 == []
    assert EP.build_effective_profile(p4)["gates"]["qc_audit"]["status"] == "FAIL"

    # --- P1 (H01): 3-cue SRT dropping cue #2 AND 0.01s sliver overlap MUST BOTH FAIL UNCOVERED_SRT_CUES! ---
    srt_3 = tmp_path / "three_cues.srt"
    srt_3.write_text(
        "1\n00:00:00,000 --> 00:00:10,000\nCue one.\n\n"
        "2\n00:00:10,000 --> 00:00:18,000\nCue two dropped.\n\n"
        "3\n00:00:18,000 --> 00:00:30,000\nCue three.\n",
        encoding="utf-8",
    )
    cov_3 = SRTNormalizer.audit_srt_coverage(srt_3, [
        {"beat_id": "B1", "source_start_s": 0.0, "source_end_s": 10.0, "duration_s": 5.0},
        {"beat_id": "B3", "source_start_s": 18.0, "source_end_s": 30.0, "duration_s": 5.0},
    ])
    assert not cov_3["passed"] and any("UNCOVERED_SRT_CUES" in e for e in cov_3["errors"]), cov_3
    cov_sliver = SRTNormalizer.audit_srt_coverage(srt_3, [
        {"beat_id": "B1", "source_start_s": 0.0, "source_end_s": 10.01, "duration_s": 5.0},
        {"beat_id": "B3", "source_start_s": 18.0, "source_end_s": 30.0, "duration_s": 5.0},
    ])
    assert not cov_sliver["passed"] and cov_sliver["uncovered_cue_indices"] == [2]
    assert any("UNCOVERED_SRT_CUES" in e for e in cov_sliver["errors"]), cov_sliver


def test_astra_r5_all_four_blockers_closed(tmp_path: Path, monkeypatch, capsys) -> None:
    """Direct regression proof for R5-C01 (zero false-positive HARDs on macro inserts & spatial-prep transfers),
    R5-C02 (missing timeline fields & untracked master MP4), R5-C03 (pin vs target trim & audit-fp OFF),
    and R5-H01 (clause-bound transfer object & lowercase/split recipient)."""
    # R5-H01 (G06): all 3 Astra R5 transfer counterexamples + spatial-prep wrong object MUST fail semantic mismatch & coverage == []!
    req_k = "Elias hands the brass key to Mara."
    for bad_cand, want_cls in (
        ("Elias hands the brass ring over. Mara leaves the brass key on the desk.", "MUST_SHOW_OBJECT_MISMATCH"),
        ("Elias hands the brass key to the clerk. Mara watches.", "MUST_SHOW_RECIPIENT_MISMATCH"),
        ("Elias hands the brass key to his brother while Mara watches.", "MUST_SHOW_RECIPIENT_MISMATCH"),
        ("Elias slides the brass ring across the counter to Mara.", "MUST_SHOW_OBJECT_MISMATCH"),
    ):
        m = RV._must_show_semantic_mismatch(req_k, bad_cand)
        assert m is not None and m[0] == want_cls, (bad_cand, m)
        cov = RV._must_show_cover([{"beat_id": "B1", "action_summary": bad_cand, "opening_state": ""}], {"must_show": [req_k]})
        assert cov[0]["covers"] == [], (bad_cand, cov)

    # R5-C01 positive controls: spatial-prep transfer ("past the gate line onto Mara's side") passes cleanly,
    # and macro prop_insert with boilerplate camera negation ("the camera does not move; no hands, no face") emits 0 false-positive HARDs!
    req_entrust = "Elias entrusts his mother's brass key to Mara at the gate after she refuses it; it is no longer evidence, only a key."
    good_b42 = (
        "Leaning slightly forward over the wet concrete gatepost ledge, Elias gently nudges the tarnished brass key "
        "past the gate line onto Mara's side of the wet concrete ledge in one steady motion, leaving the key on her side after her refusal."
    )
    assert RV._must_show_semantic_mismatch(req_entrust, good_b42) is None
    bible_r5 = {
        "world_rules": {"model_first_preprod_v1": True, "review_s1_v1": True},
        "must_show": [req_entrust],
        "characters": [
            {"id": "CHAR_E", "name": "Elias Rowe", "look_verbatim": "Man in olive jacket.", "axis_gaze": "screen-left", "anchor_image": "CHAR_E.png"},
            {"id": "CHAR_M", "name": "Mara Venn", "look_verbatim": "Woman in wool coat.", "axis_gaze": "screen-right", "anchor_image": "CHAR_M.png"},
        ],
        "locations": [{"id": "LOC_W", "name": "Service Walk", "look_verbatim": "Wet concrete gatepost ledge."}],
    }
    beats_r5 = [
        {
            "beat_id": "B041", "chapter_id": "CH01", "scene_id": "SC02", "location": "LOC_W",
            "characters_present": [], "framing": "Macro Insert", "is_macro_insert": True,
            "action_summary": "Insert: antique tarnished brass key resting alone on the wet concrete ledge; no hands, no face in frame.",
            "opening_state": "Static macro shot of the antique brass key resting alone on the wet concrete ledge.",
        },
        {
            "beat_id": "B042", "chapter_id": "CH01", "scene_id": "SC02", "location": "LOC_W",
            "characters_present": ["CHAR_E", "CHAR_M"], "framing": "Medium Two-Shot",
            "action_summary": good_b42,
            "opening_state": "Elias on screen-right and Mara on screen-left across the wet concrete gatepost ledge.",
        },
    ]
    man_r5 = {
        "shots": [
            {
                "shot_id": "S041", "beat_id": "B041", "is_macro_insert": True,
                "generability": {"level": "GREEN", "reasons": []},
                "compiled_prompt": "Macro insert of antique tarnished brass key resting on wet concrete ledge; the camera does not move; no hands, no face in frame.",
            },
            {
                "shot_id": "S042", "beat_id": "B042",
                "generability": {"level": "GREEN", "reasons": []},
                "compiled_prompt": f"Setting: Wet concrete gatepost ledge. [0-0.5s] Opening state. [0.5-5.0s] {good_b42} The camera does not move.",
            },
        ]
    }
    cc_r5 = RV.code_checks(beats_r5, bible_r5, man_r5)
    assert not [f for f in cc_r5 if f.get("severity") == "HARD"], cc_r5

    # R5-C02 (G15): missing start_s / end_s / clip_sha256 / trim / speed in shot_timeline MUST FAIL EDL_TIMELINE_MISMATCH & NOT write edl_lock.json;
    # and missing master_lock.json with an MP4 on disk MUST mark profile master_lock=FAIL & edl_lock=FAIL!
    p2 = tmp_path / "r5_g15"
    p2.mkdir()
    c1 = p2 / "S1.mp4"
    c1.write_bytes(b"clip-r5-s1" * 2000)
    c1_sha = _sha(c1)
    (p2 / "shots_manifest.json").write_text(json.dumps({"shots": [{"shot_id": "S1", "scene_id": "SC1", "location": "LOC1", "target_trim_duration_s": 3.0}]}), encoding="utf-8")
    (p2 / "story_bible.json").write_text(json.dumps({"world_rules": {}}), encoding="utf-8")
    (p2 / "qc_audit_report.json").write_text(json.dumps({
        "passed_clips": {"S1": str(c1)},
        "per_shot_qc": {"S1": {"verdict": "PASS", "sha256": c1_sha, "fingerprint": "", "metrics": {"trim_window": {"trim_in_s": 0.0, "trim_out_s": 3.0}}}},
    }), encoding="utf-8")
    full_row = {
        "shot_id": "S1", "start_s": 0.0, "end_s": 3.0, "duration_s": 3.0,
        "trim_in_s": 0.0, "trim_out_s": 3.0, "speed_factor": 1.0, "clip_sha256": c1_sha,
    }
    incomplete_rows = [
        {"shot_id": "S1", "duration_s": 3.0},
        {k: v for k, v in full_row.items() if k != "clip_sha256"},
        {k: v for k, v in full_row.items() if k != "trim_out_s"},
        {k: v for k, v in full_row.items() if k != "speed_factor"},
        {**{k: v for k, v in full_row.items() if k != "start_s"}, "end_s": 99.0},
    ]
    for bad_row in incomplete_rows:
        def _fake_inc(row=bad_row, **kw):
            mp = Path(kw["output_mp4"])
            mp.parent.mkdir(parents=True, exist_ok=True)
            mp.write_bytes(b"master-r5-bytes")
            edl_p = mp.parent / EDL.EDL_LOCK_NAME
            if edl_p.exists():
                edl_p.unlink()
            (mp.parent / "master_lock.json").write_text(json.dumps({
                "master_mp4": mp.name, "sha256": _sha(mp), "size_bytes": mp.stat().st_size, "super_log": [], "shot_timeline": [row],
            }), encoding="utf-8")
            return {"success": True}
        monkeypatch.setattr(CLI.MasterAssembler, "assemble_project", staticmethod(_fake_inc))
        rc = CLI._assemble(_asm_args(p2, allow_unproven_audit=False))
        out = json.loads(capsys.readouterr().out)
        assert rc == 1 and out["error"] == "EDL_TIMELINE_MISMATCH", (bad_row, out)
        assert not (p2 / "MASTER_OUTPUT" / EDL.EDL_LOCK_NAME).exists()
        prof = EP.build_effective_profile(p2)
        assert prof["gates"]["master_lock"]["status"] == "FAIL" and prof["gates"]["edl_lock"]["status"] == "FAIL"

    # Untracked master MP4 without master_lock.json -> profile MUST report FAIL/FAIL (not NOT_RUN)!
    (p2 / "MASTER_OUTPUT" / "master_lock.json").unlink()
    prof_nolock = EP.build_effective_profile(p2)
    assert prof_nolock["gates"]["master_lock"]["status"] == "FAIL" and prof_nolock["gates"]["edl_lock"]["status"] == "FAIL"

    # Positive control: full 7-field timeline row + matching SHA PASSES!
    def _fake_good(**kw):
        mp = Path(kw["output_mp4"])
        mp.parent.mkdir(parents=True, exist_ok=True)
        mp.write_bytes(b"master-r5-good")
        (mp.parent / "master_lock.json").write_text(json.dumps({
            "master_mp4": mp.name, "sha256": _sha(mp), "size_bytes": mp.stat().st_size, "super_log": [], "shot_timeline": [full_row],
        }), encoding="utf-8")
        return {"success": True}
    monkeypatch.setattr(CLI.MasterAssembler, "assemble_project", staticmethod(_fake_good))
    rc_ok = CLI._assemble(_asm_args(p2, allow_unproven_audit=False))
    capsys.readouterr()
    assert rc_ok == 0 and (p2 / "MASTER_OUTPUT" / EDL.EDL_LOCK_NAME).is_file()
    prof_ok = EP.build_effective_profile(p2)
    assert prof_ok["gates"]["master_lock"]["status"] == "PASS" and prof_ok["gates"]["edl_lock"]["status"] == "PASS"

    # R5-C03 (G13): Reviewer pin [5,8] when metrics.trim_window is ABSENT and target_trim_duration_s=3.0 (EDL [0,3]) ->
    # BOTH _assemble() and effective_profile MUST BLOCK!
    p3 = tmp_path / "r5_g13"
    p3.mkdir()
    c3 = p3 / "S1.mp4"
    c3.write_bytes(b"clip-r5-g13" * 2000)
    c3_sha = _sha(c3)
    (p3 / "shots_manifest.json").write_text(json.dumps({"shots": [{
        "shot_id": "S1", "scene_id": "SC1", "location": "LOC1", "target_trim_duration_s": 3.0,
    }]}), encoding="utf-8")
    (p3 / "story_bible.json").write_text(json.dumps({"world_rules": {"model_first_preprod_v1": True}}), encoding="utf-8")
    called3 = []
    monkeypatch.setattr(CLI.MasterAssembler, "assemble_project", staticmethod(lambda **kw: called3.append(kw) or {"success": True}))
    (p3 / "qc_audit_report.json").write_text(json.dumps({
        "passed_clips": {"S1": str(c3)},
        "per_shot_qc": {"S1": {
            "verdict": "PASS", "qc_verdict": "REJECT", "selected_by": "promote-take",
            "copy_sha256": c3_sha, "sha256": c3_sha,
            "pin": {"allow_qc_reject": True, "why": "approved 5-8", "approved_by": "lead", "trim_in_s": 5.0, "trim_out_s": 8.0},
            "metrics": {},
        }},
    }), encoding="utf-8")
    rc_pin = CLI._assemble(_asm_args(p3))
    out_pin = json.loads(capsys.readouterr().out)
    assert rc_pin == 1 and out_pin["error"] == "QC_VERDICT_CONTRADICTION" and called3 == [], out_pin
    assert EP.build_effective_profile(p3)["gates"]["qc_audit"]["status"] == "FAIL"

    # R5-C03 OFF edge case: audit-level render_fingerprints present + per-shot fingerprint="" + missing verdict -> BOTH BLOCK!
    (p3 / "story_bible.json").write_text(json.dumps({"world_rules": {}}), encoding="utf-8")
    (p3 / "qc_audit_report.json").write_text(json.dumps({
        "passed_clips": {"S1": str(c3)},
        "render_fingerprints": {"S1": "fp_real_123"},
        "per_shot_qc": {"S1": {"fingerprint": ""}},
    }), encoding="utf-8")
    rc_off_fp = CLI._assemble(_asm_args(p3))
    out_off_fp = json.loads(capsys.readouterr().out)
    assert rc_off_fp == 1 and out_off_fp["error"] == "QC_VERDICT_CONTRADICTION" and called3 == [], out_off_fp
    assert EP.build_effective_profile(p3)["gates"]["qc_audit"]["status"] == "FAIL"


def test_astra_r6_all_blockers_closed(tmp_path: Path, monkeypatch, capsys) -> None:
    """Direct regression proof for EVERY Astra Round 6 blocker: R6-C01 (canonical 7-field timeline schema + inverted trim + no sha256 alias),
    R6-C02 (nonexistent master MP4 / missing filename / empty {} lock + orphan MP4), R6-C03 (OFF missing per_shot_qc / missing SHA under render_fp +
    conflicting qc_verdict vs original_qc_verdict), R6-C04 (possessive third-party recipients vs spatial destinations), and R6-H01 (assembler failure exit code)."""
    from muse_studio.core.autoprod_orchestrator import current_render_fingerprints

    # --- R6-C01: Canonical 7-field schema enforced even when EDL has NO target trim (no sha256 alias, no missing/inverted trims) ---
    p1 = tmp_path / "r6_c01_c02"
    p1.mkdir()
    clip = p1 / "S1.mp4"
    clip.write_bytes(b"clip-r6-bytes" * 2000)
    shot = {"shot_id": "S1", "scene_id": "SC1", "location": "LOC1"}
    edl = EDL.compute_edl([shot], {"S1": str(clip)})
    h = edl["entries"][0]["clip_sha256"]
    base_row = {"shot_id": "S1", "start_s": 0.0, "end_s": 3.0, "duration_s": 3.0, "speed_factor": 1.0, "clip_sha256": h}
    bad_r6_rows = [
        dict(base_row),  # missing trim_in_s & trim_out_s when EDL has no target
        {**base_row, "trim_in_s": 8.0, "trim_out_s": 1.0},  # inverted trim [8, 1]
        {**base_row, "trim_in_s": 3.0, "trim_out_s": 3.0},  # zero-length trim [3, 3]
        {"shot_id": "S1", "start_s": 0.0, "end_s": 3.0, "duration_s": 3.0, "trim_in_s": 0.0, "trim_out_s": 3.0, "speed_factor": 1.0, "sha256": h},  # sha256 alias
    ]
    for bad_row in bad_r6_rows:
        chk = EDL.verify_master_timeline(edl, {"sha256": "a" * 64, "shot_timeline": [bad_row]})
        assert chk["ok"] is False, (bad_row, chk)

    # --- R6-C02 + R6-C03: Effective profile NEVER passes nonexistent master MP4, empty {} lock, or missing/unhashed QC under render_fp ---
    fp = next(iter(current_render_fingerprints(shot, film=p1, simulate=False)))
    good_row = {**base_row, "trim_in_s": 0.0, "trim_out_s": 3.0}
    (p1 / "MASTER_OUTPUT").mkdir()
    (p1 / "shots_manifest.json").write_text(json.dumps({"shots": [shot]}), encoding="utf-8")
    (p1 / "story_bible.json").write_text(json.dumps({"world_rules": {}}), encoding="utf-8")
    audit_no_rec = {"passed_clips": {"S1": str(clip)}, "render_fingerprints": {"S1": fp}}
    (p1 / "qc_audit_report.json").write_text(json.dumps(audit_no_rec), encoding="utf-8")
    # Missing master_mp4 filename + zero MP4 files on disk -> master_lock FAIL, edl_lock FAIL, qc_audit FAIL!
    (p1 / "MASTER_OUTPUT" / "master_lock.json").write_text(json.dumps({"sha256": "a" * 64, "shot_timeline": [good_row]}), encoding="utf-8")
    (p1 / "MASTER_OUTPUT" / "edl_lock.json").write_text(json.dumps(edl), encoding="utf-8")
    g_nomp4 = EP.build_effective_profile(p1)["gates"]
    assert [g_nomp4[k]["status"] for k in ("qc_audit", "master_lock", "edl_lock")] == ["FAIL", "FAIL", "FAIL"], g_nomp4

    # Empty {} master_lock + orphan MP4 + existing edl_lock -> master_lock FAIL, edl_lock FAIL!
    (p1 / "MASTER_OUTPUT" / "master_lock.json").write_text("{}", encoding="utf-8")
    (p1 / "MASTER_OUTPUT" / "orphan.mp4").write_bytes(b"orphan")
    g_empty = EP.build_effective_profile(p1)["gates"]
    assert g_empty["master_lock"]["status"] == "FAIL" and g_empty["edl_lock"]["status"] == "FAIL", g_empty

    # Path-traversal master_mp4 filename -> master_lock FAIL, edl_lock FAIL!
    (p1 / "MASTER_OUTPUT" / "master_lock.json").write_text(json.dumps({
        "master_mp4": "../S1.mp4", "sha256": h, "shot_timeline": [good_row],
    }), encoding="utf-8")
    g_trav = EP.build_effective_profile(p1)["gates"]
    assert g_trav["master_lock"]["status"] == "FAIL" and g_trav["edl_lock"]["status"] == "FAIL", g_trav

    # R6-C03 via BOTH CLI._assemble() and EP.build_effective_profile():
    called = []
    monkeypatch.setattr(CLI.MasterAssembler, "assemble_project", staticmethod(lambda **kw: called.append(kw) or {"success": True}))
    # 1. OFF mode: render_fingerprints present, per_shot_qc record completely absent -> FAIL!
    rc_nr = CLI._assemble(_asm_args(p1, allow_unproven_audit=False))
    out_nr = json.loads(capsys.readouterr().out)
    assert rc_nr == 1 and out_nr["error"] == "QC_VERDICT_CONTRADICTION" and called == [], out_nr
    assert EP.build_effective_profile(p1)["gates"]["qc_audit"]["status"] == "FAIL"
    # 2. Explicit empty/invalid sha256 in OFF mode AND omitted sha256 in model_first ON mode -> BOTH FAIL!
    (p1 / "qc_audit_report.json").write_text(json.dumps({
        "passed_clips": {"S1": str(clip)}, "render_fingerprints": {"S1": fp},
        "per_shot_qc": {"S1": {"verdict": "PASS", "sha256": ""}},
    }), encoding="utf-8")
    rc_ns_off = CLI._assemble(_asm_args(p1, allow_unproven_audit=False))
    out_ns_off = json.loads(capsys.readouterr().out)
    assert rc_ns_off == 1 and out_ns_off["error"] == "CLIP_SHA256_MISMATCH" and called == [], out_ns_off
    assert EP.build_effective_profile(p1)["gates"]["qc_audit"]["status"] == "FAIL"
    (p1 / "story_bible.json").write_text(json.dumps({"world_rules": {"model_first_preprod_v1": True}}), encoding="utf-8")
    (p1 / "qc_audit_report.json").write_text(json.dumps({
        "passed_clips": {"S1": str(clip)}, "render_fingerprints": {"S1": fp},
        "per_shot_qc": {"S1": {"verdict": "PASS"}},
    }), encoding="utf-8")
    rc_ns = CLI._assemble(_asm_args(p1, allow_unproven_audit=False))
    out_ns = json.loads(capsys.readouterr().out)
    assert rc_ns == 1 and out_ns["error"] == "CLIP_SHA256_MISMATCH" and called == [], out_ns
    assert EP.build_effective_profile(p1)["gates"]["qc_audit"]["status"] == "FAIL"
    # 3. ON mode: conflicting qc_verdict=PASS vs original_qc_verdict=REJECT with empty pin -> FAIL!
    (p1 / "story_bible.json").write_text(json.dumps({"world_rules": {"model_first_preprod_v1": True}}), encoding="utf-8")
    (p1 / "qc_audit_report.json").write_text(json.dumps({
        "passed_clips": {"S1": str(clip)}, "render_fingerprints": {"S1": fp},
        "per_shot_qc": {"S1": {
            "verdict": "PASS", "qc_verdict": "PASS", "original_qc_verdict": "REJECT",
            "sha256": h, "copy_sha256": h, "selected_by": "promote-take", "pin": {},
        }},
    }), encoding="utf-8")
    rc_cv = CLI._assemble(_asm_args(p1, allow_unproven_audit=False))
    out_cv = json.loads(capsys.readouterr().out)
    assert rc_cv == 1 and out_cv["error"] == "QC_VERDICT_CONTRADICTION" and called == [], out_cv
    assert EP.build_effective_profile(p1)["gates"]["qc_audit"]["status"] == "FAIL"

    # --- R6-H01: Assembler failure ({"success": False}) returns exit 1 in BOTH ON and OFF modes; missing MP4 under ON returns exit 1 ---
    (p1 / "qc_audit_report.json").write_text(json.dumps({
        "passed_clips": {"S1": str(clip)}, "render_fingerprints": {"S1": fp},
        "per_shot_qc": {"S1": {"verdict": "PASS", "sha256": h}},
    }), encoding="utf-8")
    monkeypatch.setattr(CLI.MasterAssembler, "assemble_project", staticmethod(lambda **kw: {"success": False, "error": "FFMPEG_ERR"}))
    for mf_val in (True, False):
        (p1 / "story_bible.json").write_text(json.dumps({"world_rules": {"model_first_preprod_v1": mf_val}}), encoding="utf-8")
        rc_f = CLI._assemble(_asm_args(p1, allow_unproven_audit=False))
        capsys.readouterr()
        assert rc_f == 1, mf_val
    # Missing MP4 under model_first_preprod_v1=True when assembler claims success -> FAIL (MASTER_OUTPUT_MISSING)!
    (p1 / "story_bible.json").write_text(json.dumps({"world_rules": {"model_first_preprod_v1": True}}), encoding="utf-8")
    monkeypatch.setattr(CLI.MasterAssembler, "assemble_project", staticmethod(lambda **kw: {"success": True}))
    rc_m = CLI._assemble(_asm_args(p1, allow_unproven_audit=False))
    out_m = json.loads(capsys.readouterr().out)
    assert rc_m == 1 and out_m["error"] == "MASTER_OUTPUT_MISSING", out_m

    # --- R6-C04: Possessive third-party human recipients MUST FAIL while spatial destinations ("Mara's side", "Mara's open palm") PASS ---
    req_k = "Elias hands the brass key to Mara."
    for bad_poss in (
        "Elias hands the brass key to Mara's brother. Mara watches.",
        "Elias hands Mara's brother the brass key.",
        "Elias hands the brass key to Mara's brother's hand. Mara watches.",
        "Elias hands the brass key to Mara's clerk while Mara watches.",
    ):
        mm = RV._must_show_semantic_mismatch(req_k, bad_poss)
        assert mm is not None and mm[0] == "MUST_SHOW_RECIPIENT_MISMATCH", (bad_poss, mm)
        cov = RV._must_show_cover([{"beat_id": "B1", "action_summary": bad_poss, "opening_state": ""}], {"must_show": [req_k]})
        assert cov[0]["covers"] == [], (bad_poss, cov)
    assert RV._must_show_semantic_mismatch(req_k, "Elias slips the brass key into Mara's open palm.") is None
    req_b42 = "Elias entrusts his mother's brass key to Mara at the gate after she refuses it; it is no longer evidence, only a key."
    good_b42 = "Elias gently nudges the tarnished brass key past the gate line onto Mara's side of the wet concrete ledge."
    bad_b42 = good_b42.replace("onto Mara's side", "to Mara's brother")
    assert RV._must_show_semantic_mismatch(req_b42, good_b42) is None
    assert RV._must_show_semantic_mismatch(req_b42, bad_b42)[0] == "MUST_SHOW_RECIPIENT_MISMATCH"


def test_astra_r7_all_blockers_closed(tmp_path: Path, monkeypatch, capsys) -> None:
    """Direct regression proof for EVERY Astra Round 7 finding: R7-C01 (JSON impersonating master_mp4 & EDL without master_lock),
    R7-C02 (independent validation of sha256 & copy_sha256 without masking + canonical sha256 in ON mode),
    R7-C03 (master-level ASR bound to locked master_lock trim_in_s/trim_out_s + trim/speed/duration consistency),
    R7-H01 (highest-relevance beat attribution on B042 mutation), and cli.py empty master_lock={} OFF edge case."""
    from muse_studio.core.autoprod_orchestrator import current_render_fingerprints

    p = tmp_path / "r7_closure"
    m = p / "MASTER_OUTPUT"
    m.mkdir(parents=True)
    clip = p / "S1.mp4"
    mp = m / "master.mp4"
    edl_p = m / EDL.EDL_LOCK_NAME
    clip.write_bytes(b"clip-r7-bytes" * 2000)
    mp.write_bytes(b"master-r7-bytes")
    h = _sha(clip)

    src = p / "source_original.fountain"
    src.write_text("INT. ROOM - NIGHT\n\nELIAS\nPay $24,800.\n", encoding="utf-8")
    (p / "story_bible.json").write_text(json.dumps({
        "source_script_path": str(src),
        "world_rules": {"model_first_preprod_v1": True},
    }), encoding="utf-8")
    shots = [{"shot_id": "S1", "audio_mode": "NATIVE_DIALOGUE", "dialogue": "Pay $24,800."}]
    (p / "shots_manifest.json").write_text(json.dumps({"shots": shots}), encoding="utf-8")
    paths = {"S1": str(clip)}
    edl = EDL.compute_edl(shots, paths)
    edl_p.write_text(json.dumps(edl), encoding="utf-8")
    words = [{"word": "Pay", "start": 0.1, "end": 0.3}, {"word": "$24,800", "start": 0.5, "end": 1.2}]
    fp = next(iter(current_render_fingerprints(shots[0], film=p, simulate=False)))
    audit = {
        "passed_clips": paths,
        "render_fingerprints": {"S1": fp},
        "per_shot_qc": {"S1": {"verdict": "PASS", "sha256": h, "metrics": {"dialogue_qc": {"words": words}}}},
    }
    (p / "qc_audit_report.json").write_text(json.dumps(audit), encoding="utf-8")

    # R7-C03 Half A: Master timeline locks source trim [5, 8] while ASR words are at [0.1, 1.2] -> MUST FAIL!
    row_shift = {"shot_id": "S1", "start_s": 0.0, "end_s": 3.0, "duration_s": 3.0, "trim_in_s": 5.0, "trim_out_s": 8.0, "speed_factor": 1.0, "clip_sha256": h}
    (m / "master_lock.json").write_text(json.dumps({
        "master_mp4": mp.name, "sha256": _sha(mp), "size_bytes": mp.stat().st_size, "super_log": [], "shot_timeline": [row_shift],
    }), encoding="utf-8")
    sfa_shift = SFA.audit_project(p, master_path=mp)
    assert sfa_shift["verification_status"] == "FAIL" and sfa_shift["missing_high"] == 1, sfa_shift

    # R7-C03 Half B: Source windows [0, 0.01] and [0, 30] vs duration_s=3.0 at speed=1.0 -> MUST FAIL TRIM_SPEED_DURATION_CONFLICT!
    for tw_in, tw_out in ((0.0, 0.01), (0.0, 30.0)):
        r_bad = {**row_shift, "trim_in_s": tw_in, "trim_out_s": tw_out}
        chk = EDL.verify_master_timeline(edl, {"sha256": _sha(mp), "shot_timeline": [r_bad]})
        assert chk["ok"] is False and any(x.get("reason") == "TRIM_SPEED_DURATION_CONFLICT" for x in chk.get("mismatches", [])), chk

    # R7-C01: JSON file (edl_lock.json) impersonating master_mp4 with matching SHA & zero MP4s -> FAIL / FAIL!
    row_ok = {**row_shift, "trim_in_s": 0.0, "trim_out_s": 3.0}
    mp.unlink()
    (m / "master_lock.json").write_text(json.dumps({
        "master_mp4": edl_p.name, "sha256": _sha(edl_p), "size_bytes": edl_p.stat().st_size, "super_log": [], "shot_timeline": [row_ok],
    }), encoding="utf-8")
    g_json = EP.build_effective_profile(p)["gates"]
    assert g_json["master_lock"]["status"] == "FAIL" and g_json["edl_lock"]["status"] == "FAIL", g_json

    # R7-C01: Existing edl_lock.json without master_lock.json -> FAIL / FAIL both WITH and WITHOUT manifest/QC!
    (m / "master_lock.json").unlink()
    g_noml_qc = EP.build_effective_profile(p)["gates"]
    assert g_noml_qc["master_lock"]["status"] == "FAIL" and g_noml_qc["edl_lock"]["status"] == "FAIL", g_noml_qc
    (p / "qc_audit_report.json").unlink()
    g_noml_noqc = EP.build_effective_profile(p)["gates"]
    assert g_noml_noqc["master_lock"]["status"] == "FAIL" and g_noml_noqc["edl_lock"]["status"] == "FAIL", g_noml_noqc

    # R7-C02: Mixed invalid/conflicting hashes NEVER mask each other in ON or OFF mode (CLI + effective_profile parity)!
    called = []
    monkeypatch.setattr(CLI.MasterAssembler, "assemble_project", staticmethod(lambda **kw: called.append(kw) or {"success": True}))
    for bad_rec in (
        {"verdict": "PASS", "sha256": "", "copy_sha256": h},
        {"verdict": "PASS", "sha256": "bad", "copy_sha256": h},
        {"verdict": "PASS", "sha256": h, "copy_sha256": ""},
        {"verdict": "PASS", "sha256": h, "copy_sha256": "bad"},
        {"verdict": "PASS", "sha256": h, "copy_sha256": "b" * 64},
    ):
        for mf in (False, True):
            (p / "story_bible.json").write_text(json.dumps({"world_rules": {"model_first_preprod_v1": mf}}), encoding="utf-8")
            (p / "qc_audit_report.json").write_text(json.dumps({
                "passed_clips": paths, "render_fingerprints": {"S1": fp}, "per_shot_qc": {"S1": bad_rec},
            }), encoding="utf-8")
            rc = CLI._assemble(_asm_args(p, allow_unproven_audit=False))
            out = json.loads(capsys.readouterr().out)
            assert rc == 1 and out["error"] == "CLIP_SHA256_MISMATCH" and called == [], (bad_rec, mf, out)
            assert EP.build_effective_profile(p)["gates"]["qc_audit"]["status"] == "FAIL", (bad_rec, mf)
    # R7-C02: Omitted canonical sha256 with copy_sha256=h MUST FAIL in strict ON mode!
    (p / "story_bible.json").write_text(json.dumps({"world_rules": {"model_first_preprod_v1": True}}), encoding="utf-8")
    (p / "qc_audit_report.json").write_text(json.dumps({
        "passed_clips": paths, "render_fingerprints": {"S1": fp}, "per_shot_qc": {"S1": {"verdict": "PASS", "copy_sha256": h}},
    }), encoding="utf-8")
    rc_om = CLI._assemble(_asm_args(p, allow_unproven_audit=False))
    out_om = json.loads(capsys.readouterr().out)
    assert rc_om == 1 and out_om["error"] == "CLIP_SHA256_MISMATCH" and called == [], out_om
    assert EP.build_effective_profile(p)["gates"]["qc_audit"]["status"] == "FAIL"

    # R6-H01 OFF edge: explicit {"success": True, "master_lock": {}} without MP4 -> exit 1 (MASTER_OUTPUT_MISSING)!
    (p / "story_bible.json").write_text(json.dumps({"world_rules": {}}), encoding="utf-8")
    (p / "qc_audit_report.json").write_text(json.dumps({
        "passed_clips": paths, "render_fingerprints": {"S1": fp}, "per_shot_qc": {"S1": {"verdict": "PASS", "sha256": h}},
    }), encoding="utf-8")
    monkeypatch.setattr(CLI.MasterAssembler, "assemble_project", staticmethod(lambda **kw: {"success": True, "master_lock": {}}))
    rc_emp_ml = CLI._assemble(_asm_args(p, allow_unproven_audit=False))
    out_emp_ml = json.loads(capsys.readouterr().out)
    assert rc_emp_ml == 1 and out_emp_ml["error"] == "MASTER_OUTPUT_MISSING", out_emp_ml

    # R7-H01: Highest-relevance semantic contradiction wins over earlier generic MUST_SHOW_ACTION_MISSING!
    bible_attr = {
        "world_rules": {"model_first_preprod_v1": True},
        "must_show": ["Elias entrusts his mother's brass key to Mara at the gate after she refuses it; it is no longer evidence, only a key."],
        "characters": [
            {"id": "CHAR_E", "name": "Elias Rowe", "look_verbatim": "Man in jacket.", "axis_gaze": "screen-left"},
            {"id": "CHAR_M", "name": "Mara Venn", "look_verbatim": "Woman in coat.", "axis_gaze": "screen-right"},
        ],
        "locations": [{"id": "LOC_W", "name": "Gate", "look_verbatim": "Wet gatepost ledge."}],
    }
    beats_attr = [
        {
            "beat_id": "B040", "chapter_id": "CH01", "scene_id": "SC02", "location": "LOC_W",
            "characters_present": ["CHAR_E", "CHAR_M"], "framing": "Medium Two-Shot",
            "opening_state": "Elias and Mara stand beside his mother's brass key at the gate.",
            "action_summary": "Elias steps back from his mother's brass key at the gate while Mara refuses it.",
        },
        {
            "beat_id": "B042", "chapter_id": "CH01", "scene_id": "SC02", "location": "LOC_W",
            "characters_present": ["CHAR_E", "CHAR_M"], "framing": "Medium Two-Shot",
            "opening_state": "Elias and Mara at the wet gatepost ledge.",
            "action_summary": "Elias nudges his mother's tarnished brass key past the gate line to Mara's brother after her refusal.",
        },
    ]
    cc_attr = RV.code_checks(beats_attr, bible_attr)
    ms_hards = [f for f in cc_attr if f.get("severity") == "HARD" and "entrusts" in str(f.get("finding"))]
    assert len(ms_hards) == 1 and ms_hards[0]["beat_id"] == "B042" and ms_hards[0]["class"] == "MUST_SHOW_RECIPIENT_MISMATCH", ms_hards


def test_astra_r8_all_blockers_closed(tmp_path: Path, monkeypatch, capsys) -> None:
    """Direct regression proof for Astra Round 8: R8-C01 (zero-byte master MP4 rejected in BOTH ON and OFF modes with genuine write_master_lock,
    no edl_lock written, effective_profile FAIL/FAIL, story_fact_audit FAIL), R8-H01 (uppercase & whitespace-padded copy_sha256 parity),
    non-finite locked trim (1e309/inf) rejected in standalone story_fact_audit, and 0.35s tolerance parity in validate_master_timeline_schema."""
    from muse_studio.core.autoprod_orchestrator import current_render_fingerprints

    p = tmp_path / "r8_closure"
    p.mkdir()
    clip = p / "S1.mp4"
    clip.write_bytes(b"clip-r8-bytes" * 2000)
    h = _sha(clip)
    src = p / "source_original.fountain"
    src.write_text("INT. ROOM - NIGHT\n\nELIAS\nPay $24,800.\n", encoding="utf-8")
    shots = [{"shot_id": "S1", "audio_mode": "NATIVE_DIALOGUE", "dialogue": "Pay $24,800.", "target_trim_duration_s": 3.0}]
    (p / "shots_manifest.json").write_text(json.dumps({"shots": shots}), encoding="utf-8")
    paths = {"S1": str(clip)}
    words = [{"word": "Pay", "start": 0.1, "end": 0.3}, {"word": "$24,800", "start": 0.5, "end": 1.2}]
    fp = next(iter(current_render_fingerprints(shots[0], film=p, simulate=False)))
    (p / "qc_audit_report.json").write_text(json.dumps({
        "passed_clips": paths,
        "render_fingerprints": {"S1": fp},
        "per_shot_qc": {"S1": {"verdict": "PASS", "sha256": h, "metrics": {"dialogue_qc": {"words": words}}}},
    }), encoding="utf-8")

    # R8-C01: Zero-byte master MP4 with genuine MasterAssembler.write_master_lock() -> MUST FAIL (exit 1, MASTER_OUTPUT_EMPTY,
    # NO edl_lock.json written, effective_profile FAIL/FAIL, story_fact_audit FAIL) in BOTH ON and OFF modes!
    def _empty_master_render(output_mp4, clip_paths_by_shot, **kw):
        mp = Path(output_mp4)
        mp.parent.mkdir(parents=True, exist_ok=True)
        edl_p = mp.parent / EDL.EDL_LOCK_NAME
        if edl_p.exists():
            edl_p.unlink()
        mp.write_bytes(b"")
        rows = [{
            "shot_id": "S1", "start_s": 0.0, "end_s": 3.0, "duration_s": 3.0,
            "trim_in_s": 0.0, "trim_out_s": 3.0, "speed_factor": 1.0, "clip_sha256": h,
        }]
        lock = CLI.MasterAssembler.write_master_lock(mp, rows, 3.0, p)
        return {"success": True, "master_lock": str(lock)}

    monkeypatch.setattr(CLI.MasterAssembler, "assemble_project", staticmethod(_empty_master_render))
    for mf in (False, True):
        (p / "story_bible.json").write_text(json.dumps({
            "source_script_path": str(src), "world_rules": {"model_first_preprod_v1": mf},
        }), encoding="utf-8")
        rc = CLI._assemble(_asm_args(p, allow_unproven_audit=False))
        out = json.loads(capsys.readouterr().out)
        assert rc == 1 and out["error"] == "MASTER_OUTPUT_EMPTY", (mf, out)
        assert not (p / "MASTER_OUTPUT" / EDL.EDL_LOCK_NAME).exists(), mf
        g = EP.build_effective_profile(p)["gates"]
        assert g["master_lock"]["status"] == "FAIL" and g["edl_lock"]["status"] == "FAIL", (mf, g)
    sfa_empty = SFA.audit_project(p, master_path=p / "MASTER_OUTPUT" / "final_master_1080p.mp4")
    assert sfa_empty.get("lock_error") and "empty" in sfa_empty["lock_error"].lower(), sfa_empty

    # Standalone story_fact_audit non-finite locked trim (1e309 / inf) MUST FAIL (missing_high=1 / verification_status=FAIL)!
    mp_nonempty = p / "MASTER_OUTPUT" / "final_master_1080p.mp4"
    mp_nonempty.write_bytes(b"real-master-bytes")
    (p / "MASTER_OUTPUT" / "master_lock.json").write_text(
        json.dumps({
            "master_mp4": mp_nonempty.name, "sha256": _sha(mp_nonempty), "size_bytes": mp_nonempty.stat().st_size,
            "super_log": [], "shot_timeline": [{
                "shot_id": "S1", "start_s": 0.0, "end_s": 3.0, "duration_s": 3.0,
                "trim_in_s": 0.0, "trim_out_s": 999.0, "speed_factor": 1.0, "clip_sha256": h,
            }],
        }).replace("999.0", "1e309"),
        encoding="utf-8",
    )
    sfa_inf = SFA.audit_project(p, master_path=mp_nonempty)
    assert sfa_inf["verification_status"] == "FAIL" and "S1" in (sfa_inf.get("asr_unverified_shots") or []), sfa_inf

    # R8-H01: Uppercase & whitespace-padded copy_sha256 MUST fail identically in BOTH CLI._assemble() and effective_profile!
    called = []
    monkeypatch.setattr(CLI.MasterAssembler, "assemble_project", staticmethod(lambda **kw: called.append(kw) or {"success": True}))
    for bad_copy in (h.upper(), f" {h} "):
        for mf in (False, True):
            (p / "story_bible.json").write_text(json.dumps({"world_rules": {"model_first_preprod_v1": mf}}), encoding="utf-8")
            (p / "qc_audit_report.json").write_text(json.dumps({
                "passed_clips": paths, "render_fingerprints": {"S1": fp},
                "per_shot_qc": {"S1": {"verdict": "PASS", "sha256": h, "copy_sha256": bad_copy}},
            }), encoding="utf-8")
            rc_c = CLI._assemble(_asm_args(p, allow_unproven_audit=False))
            out_c = json.loads(capsys.readouterr().out)
            assert rc_c == 1 and out_c["error"] == "CLIP_SHA256_MISMATCH" and called == [], (bad_copy, mf, out_c)
            assert EP.build_effective_profile(p)["gates"]["qc_audit"]["status"] == "FAIL", (bad_copy, mf)

    # Tolerance parity: validate_master_timeline_schema() matches verify_master_timeline() at 0.35s default!
    row_30 = {
        "shot_id": "S1", "start_s": 0.30, "end_s": 3.30, "duration_s": 3.0,
        "trim_in_s": 0.0, "trim_out_s": 3.0, "speed_factor": 1.0, "clip_sha256": h,
    }
    row_351 = {**row_30, "start_s": 0.351, "end_s": 3.351}
    edl = EDL.compute_edl(shots, paths)
    assert EDL.verify_master_timeline(edl, {"shot_timeline": [row_30]})["ok"] is True
    assert EDL.validate_master_timeline_schema({"shot_timeline": [row_30]})["ok"] is True
    assert EDL.verify_master_timeline(edl, {"shot_timeline": [row_351]})["ok"] is False
    assert EDL.validate_master_timeline_schema({"shot_timeline": [row_351]})["ok"] is False
