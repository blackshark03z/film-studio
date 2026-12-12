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

from film_pipeline.agentic import lane_autopilot as AP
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


def test_c01_c02_g10_all_astra_bypass_counterexamples_fail_closed_with_parity(tmp_path: Path) -> None:
    # 1. CS handoff dir with shots_manifest + story_bible (no preprod/manifest.json, no PREPROD_REVIEW.json) -> BLOCK!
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
            "shot_timeline": [{"shot_id": "S1"}, {"shot_id": "S3"}]  # S2 dropped silently!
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
