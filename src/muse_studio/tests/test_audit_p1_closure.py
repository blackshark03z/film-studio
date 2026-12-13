"""Adversarial regression suite for P1 audit closure on DEV (`$0`):
G01 (route-init & canonical playbooks), G02 (manual & auto provenance ledger),
G04 (per-scene runtime breakdown & pre-keyframe drift decision gate),
G05 (cross-route scene drama contract & cold-reader brief),
G07-P1 (cross-scene jump tightening & causal preconditions),
G18 (delivery release manifest, rights/disclosure/safe-zone, deliver != upload != Owner acceptance),
plus opening-title slate bounds in `edl_lock.verify_master_timeline`.
"""
from __future__ import annotations

import copy
import hashlib
import json
import shutil
from pathlib import Path
from unittest.mock import patch

import pytest

from muse_studio import cli
from muse_studio.core import (
    cs_handoff_importer as CS,
    director_pass as DP,
    edl_lock as EDL,
    effective_profile as EP,
    preprod as P,
    preprod_director as PD,
    preprod_review as RV,
    sequence_continuity as SEQ,
)
from muse_studio.core.delivery_packager import DeliveryPackager
from muse_studio.core.master_assembler import MasterAssembler
from muse_studio.core.screenplay_compiler import ScreenplayCompiler


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    return _sha256_bytes(path.read_bytes())


def _minimal_bible(extra_rules: dict | None = None, scene_drama: dict | None = None) -> dict:
    wr = {
        "visual_style": "35mm grounded courtroom drama",
        "audio_policy": "native dialogue and room tone, no score",
        "model_first_preprod_v1": True,
        "sequence_continuity_v1": True,
    }
    if extra_rules:
        wr.update(extra_rules)
    doc = {
        "project_title": "The Ledger Test",
        "world_rules": wr,
        "characters": [
            {
                "id": "CHAR_MARA",
                "name": "Mara Vance",
                "age": "42",
                "gender": "female",
                "role": "clerk",
                "look_verbatim": "42yo white woman in navy wool blazer",
                "voice_profile": "measured alto",
                "axis_gaze": "looking screen-right",
                "wardrobe_by_chapter": {"CH01": "navy wool blazer"},
                "anchor_image": "mara.png",
            },
            {
                "id": "CHAR_OWEN",
                "name": "Owen Hale",
                "age": "55",
                "gender": "male",
                "role": "lawyer",
                "look_verbatim": "55yo man in charcoal coat",
                "voice_profile": "dry baritone",
                "axis_gaze": "looking screen-left",
                "wardrobe_by_chapter": {"CH01": "charcoal coat"},
                "anchor_image": "owen.png",
            },
        ],
        "locations": [
            {
                "id": "LOC_OFFICE",
                "name": "Records Office",
                "look_verbatim": "oak-paneled clerk office with brass desk lamp",
                "set_facts": ["wooden door on left", "records desk at center"],
            },
            {
                "id": "LOC_HALL",
                "name": "Marble Corridor",
                "look_verbatim": "long stone courthouse hallway with tall windows",
                "set_facts": ["oak office door on right", "bench along left wall"],
            },
        ],
        "props": [
            {
                "id": "PROP_LEDGER",
                "name": "Red Ledger",
                "description": "worn cloth-bound red property ledger",
                "keywords": ["red ledger", "ledger"],
            }
        ],
        "must_show": [],
        "treatment": {
            "theme": "Truth over convenience",
            "value_at_stake": "Justice",
            "emotional_curve": [{"chapter_id": "CH01", "note": "quiet tension to firm refusal"}],
            "motifs": [{"motif": "red ledger", "plant": "desk", "payoff": "locked drawer"}],
        },
    }
    if scene_drama is not None:
        doc["scene_drama"] = scene_drama
    return doc


def _minimal_srt(path: Path) -> Path:
    path.write_text(
        "1\n00:00:00,000 --> 00:00:04,000\nMARA: The ledger stays in this room.\n\n"
        "2\n00:00:04,500 --> 00:00:08,500\nOWEN: Then sign the transfer slip today.\n\n"
        "3\n00:00:09,000 --> 00:00:13,000\nMARA: I am keeping the original stamp.\n",
        encoding="utf-8",
    )
    return path


def _bible_answer(extra_rules: dict | None = None) -> dict:
    b = _minimal_bible(extra_rules=extra_rules)
    return {
        "project_title": b["project_title"],
        "world_rules": b["world_rules"],
        "characters": [
            {k: v for k, v in c.items() if k != "anchor_image"}
            for c in b["characters"]
        ],
        "locations": b["locations"],
        "props": b["props"],
        "must_show": [{"what": "Mara holds the red ledger on the desk", "chapter_id": "CH01"}],
        "treatment": b["treatment"],
    }


def _chunk_answer(chunk_id: str, seg_ids: list[str]) -> dict:
    beats = []
    for idx, sid in enumerate(seg_ids):
        is_mara = idx % 2 == 0
        beats.append({
            "scene_id": "SC01",
            "location": "LOC_OFFICE",
            "characters_present": ["CHAR_MARA", "CHAR_OWEN"],
            "speaker": "CHAR_MARA" if is_mara else "CHAR_OWEN",
            "addressee": "CHAR_OWEN" if is_mara else "CHAR_MARA",
            "framing": "Medium Shot" if is_mara else "Medium Close-Up",
            "action_summary": (
                "Mara rests her hand on the red ledger on the records desk."
                if is_mara
                else "Owen leans forward beside the oak desk."
            ),
            "opening_state": "Mara and Owen face each other across the records desk.",
            "dialogue": [sid],
            "narration": [],
            "sound": [],
        })
    return {"chunk_id": chunk_id, "beats": beats}


# ==============================================================================
# G01 — Route selection, effective profile, canonical vs historical playbooks
# ==============================================================================


def test_g01_route_init_cli_and_playbooks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    ptr = tmp_path / "stable_runtime.json"
    ptr.write_text(json.dumps({"tag": "studio-rt-20261210-195", "commit": "1fc46946e660"}), encoding="utf-8")
    monkeypatch.setenv("STUDIO_STABLE_RUNTIME_PTR", str(ptr))

    proj = tmp_path / "proj_native"
    rc = cli.main(["route-init", str(proj), "--target-minutes", "5", "--write"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["route"] == "muse_native"
    assert out["authority"]["live_sends_require_runtime_tag"] is True
    assert "publish_and_upload" in out["authority"]["owner_reserved"]
    assert "owner_master_acceptance" in out["authority"]["owner_reserved"]
    assert out["runtime"]["execution_lane"] == "dev_worktree_no_live_send"
    assert out["runtime"]["pinned_stable_tag"] == "studio-rt-20261210-195"
    assert out["target"]["target_minutes"] == 5.0
    assert out["target"]["target_s"] == 300.0
    assert out["next_step"]["stage"] == "preprod_prepare"

    # Canonical playbooks exist and RUNBOOK.md is explicitly historical legacy AFP/Flow
    canon = {row["path"]: row["exists"] for row in out["playbooks"]["canonical"]}
    assert canon["docs/production/OWNER_POLICY.md"] is True
    assert canon["docs/muse/PIPELINE_SOT_NATIVE_FILM.md"] is True
    assert canon["docs/production/MODEL_FIRST_STUDIO_WORKFLOW.md"] is True
    assert canon["docs/director/DIRECTOR_PLAYBOOK.md"] is True
    assert canon["docs/director/POST_PLAYBOOK.md"] is True
    hist = {row["path"]: row for row in out["playbooks"]["historical"]}
    assert hist["docs/production/RUNBOOK.md"]["status"] == "HISTORICAL_LEGACY_AFP_FLOW"
    assert hist["docs/production/RUNBOOK.md"]["exists"] is True
    assert (proj / "route_init.json").is_file()

    # Auto-detect cs_handoff and afp_legacy
    proj_cs = tmp_path / "proj_cs"
    proj_cs.mkdir()
    (proj_cs / "cs_handoff_meta.json").write_text("{}", encoding="utf-8")
    plan_cs = EP.build_route_plan(proj_cs)
    assert plan_cs["route"] == "cs_handoff"

    proj_afp = tmp_path / "proj_afp"
    proj_afp.mkdir()
    (proj_afp / "01_story.json").write_text("{}", encoding="utf-8")
    plan_afp = EP.build_route_plan(proj_afp)
    assert plan_afp["route"] == "afp_legacy"
    assert plan_afp["next_step"]["stage"] == "legacy_notice"

    with pytest.raises(ValueError, match="unsupported route"):
        EP.build_route_plan(proj, route="bogus_route")


# ==============================================================================
# G02 — Script-to-manifest decision provenance ledger (manual & auto modes)
# ==============================================================================


def test_g02_provenance_ledger_manual_and_auto_modes(tmp_path: Path):
    # 1. Manual route: prepare -> rejected finish -> fix -> resumed finish
    proj_m = tmp_path / "proj_manual"
    srt = _minimal_srt(tmp_path / "src.srt")
    prep = P.prepare(proj_m, srt, chunk_segments=10, title="Ledger Manual")
    man = json.loads((proj_m / "preprod" / "manifest.json").read_text(encoding="utf-8"))
    ch0 = man["chunks"][0]

    # Write intentionally invalid bible (missing required fields) to force validation_reject
    (proj_m / "preprod" / "answers" / "bible.json").write_text(json.dumps({"project_title": "Bad"}), encoding="utf-8")
    (proj_m / "preprod" / "answers" / f"{ch0['chunk_id']}.json").write_text(
        json.dumps(_chunk_answer(ch0["chunk_id"], ch0["segment_ids"])), encoding="utf-8"
    )
    code_bad, _ = P.finish(proj_m)
    assert code_bad == 3

    ledger_mid = P.read_provenance_ledger(proj_m)
    assert ledger_mid["summary"]["event_count"] >= 2
    assert any(
        d.get("kind") == "validation_reject"
        for ev in ledger_mid["events"]
        for d in (ev.get("decisions") or [])
    )

    # Fix bible answer and resume finish
    (proj_m / "preprod" / "answers" / "bible.json").write_text(
        json.dumps(_bible_answer({"model_first_preprod_v1": False})), encoding="utf-8"
    )
    code_ok, _ = P.finish(proj_m)
    assert code_ok == 0

    ledger_done = P.read_provenance_ledger(proj_m)
    st = P.status(proj_m)
    assert st["provenance"]["event_count"] == ledger_done["summary"]["event_count"]
    assert ledger_done["summary"]["raw_source_sha256"] == prep["source_sha256"]
    assert ledger_done["summary"]["latest_manifest_sha256"] == _sha256_file(proj_m / "shots_manifest.json")
    assert ledger_done["summary"]["resumed_count"] >= 1
    assert "manual" in ledger_done["summary"]["modes_seen"]
    last_ev = ledger_done["events"][-1]
    assert last_ev["stage"] == "finish"
    assert last_ev["input_hashes"]["bible.json"] != last_ev["output_hashes"]["story_bible.json"]
    assert last_ev["output_hashes"]["shots_manifest.json"] == _sha256_file(proj_m / "shots_manifest.json")

    # 2. Auto callable route with usage-limit stop -> resume
    proj_a = tmp_path / "proj_auto_callable"
    P.prepare(proj_a, srt, chunk_segments=1, title="Ledger Auto")
    man_a = json.loads((proj_a / "preprod" / "manifest.json").read_text(encoding="utf-8"))
    assert len(man_a["chunks"]) >= 2
    calls = {"n": 0}

    def flaky_llm(prompt: str) -> dict:
        calls["n"] += 1
        if "preprod bible" in prompt.lower() or "bible.json" in prompt.lower() and "chunk_" not in prompt.lower():
            return _bible_answer({"model_first_preprod_v1": False})
        for c in man_a["chunks"]:
            if c["chunk_id"] in prompt:
                if c["chunk_id"] == man_a["chunks"][1]["chunk_id"] and calls["n"] <= 3:
                    raise RuntimeError("429 usage limit exceeded")
                return _chunk_answer(c["chunk_id"], c["segment_ids"])
        return _bible_answer({"model_first_preprod_v1": False})

    res1 = P.run_with_callable(proj_a, flaky_llm, max_workers=1, wave_size=1)
    assert res1.get("stopped") == "usage_limit"
    led_a1 = P.read_provenance_ledger(proj_a)
    assert "auto" in led_a1["summary"]["modes_seen"]
    assert any(
        d.get("kind") == "usage_limit_stop"
        for ev in led_a1["events"]
        for d in (ev.get("decisions") or [])
    )

    res2 = P.run_with_callable(proj_a, flaky_llm, max_workers=1, wave_size=1)
    assert not res2.get("stopped")
    led_a2 = P.read_provenance_ledger(proj_a)
    assert led_a2["summary"]["resumed_count"] >= 1
    assert led_a2["events"][-1]["mode"] == "auto"
    assert led_a2["events"][-1]["pending_tasks"] == []

    # 3. Auto director route (`preprod_director.auto_step`) WAIT event logged with mode="auto"
    proj_d = tmp_path / "proj_auto_director"
    code_w, info_w = PD.auto_step(proj_d, srt=srt, director=True)
    assert code_w == PD.EXIT_WAIT
    assert "project_dir" not in info_w  # keep returned info shape clean
    led_d = P.read_provenance_ledger(proj_d)
    assert any(
        ev["mode"] == "auto" and ev["stage"].startswith("auto_wait:") and ev["author"] == "auto:preprod_director"
        for ev in led_d["events"]
    )


# ==============================================================================
# G04 — Per-scene runtime breakdown + pre-keyframe drift decision gate
# ==============================================================================


def test_g04_per_scene_runtime_breakdown_and_drift_gate(lane_autopilot, tmp_path: Path):
    AP = lane_autopilot
    proj = tmp_path / "proj_rt"
    proj.mkdir()
    (proj / "preprod").mkdir()
    (proj / "preprod" / "manifest.json").write_text(
        json.dumps({"target_minutes": 5.0}), encoding="utf-8"
    )
    bible = _minimal_bible()
    (proj / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")

    shots = [
        {
            "shot_id": "SHOT_001_CH01",
            "beat_id": "B001",
            "chapter_id": "CH01",
            "scene_id": "SC01",
            "location": "LOC_OFFICE",
            "duration_s": 10.0,
            "target_trim_duration_s": 8.0,
            "dialogue": "The ledger stays locked inside this office tonight.",
            "action_summary": "Mara sets her palm on the ledger.",
        },
        {
            "shot_id": "SHOT_002_CH01",
            "beat_id": "B002",
            "chapter_id": "CH01",
            "scene_id": "SC01",
            "location": "LOC_OFFICE",
            "duration_s": 5.0,
            "target_trim_duration_s": 4.0,
            "dialogue": None,
            "action_summary": "Owen holds still in silence beside the window.",
        },
        {
            "shot_id": "SHOT_003_CH01",
            "beat_id": "B003",
            "chapter_id": "CH01",
            "scene_id": "SC02",
            "location": "LOC_HALL",
            "duration_s": 10.0,
            "target_trim_duration_s": 6.0,
            "dialogue": None,
            "action_summary": "Mara walks down the marble corridor carrying the sealed folder.",
        },
    ]
    # Deliberately plant raw clip sum trap in shots_manifest.target_duration_s (25.0 != authored 300.0!)
    manifest = {"target_duration_s": 25.0, "shots": shots}
    man_path = proj / "shots_manifest.json"
    man_path.write_text(json.dumps(manifest), encoding="utf-8")
    man_sha = _sha256_file(man_path)

    # Authored target ignores shots_manifest.target_duration_s trap
    assert P._resolve_authored_target_s(proj, bible) == 300.0

    # Per-scene breakdown sums cleanly to kept_s for each real scene_id and overall
    est = P.kept_runtime_estimate(shots, target_s=300.0, animatic_s=18.5)
    assert est["animatic_s"] == 18.5
    assert est["animatic_delta_pct"] is not None and est["animatic_delta_pct"] < -10.0
    sc_rows = {r["scene_id"]: r for r in est["per_scene_breakdown"]}
    assert set(sc_rows.keys()) == {"SC01", "SC02"}
    for r in est["per_scene_breakdown"]:
        assert round(r["dialogue_s"] + r["action_s"] + r["silence_s"], 1) == pytest.approx(r["kept_s"], abs=0.11)
    assert sc_rows["SC01"]["dialogue_s"] > 0.0
    assert sc_rows["SC01"]["silence_s"] > 0.0
    assert sc_rows["SC02"]["action_s"] > 0.0

    # 1. Missing runtime_decision.json -> FAIL + HARD block in preprod_review and effective_profile
    ev_missing = P.evaluate_runtime_drift_decision(proj, shots, bible)
    assert ev_missing["ok"] is False
    assert ev_missing["status"] == "UNDECIDED"
    rt_rows = RV._runtime_rows(proj, bible, manifest)
    assert any(r["class"] == "RUNTIME_DRIFT_UNDECIDED" and r["severity"] == "HARD" for r in rt_rows)
    assert EP.build_effective_profile(proj)["gates"]["runtime_budget"]["status"] == "FAIL"

    # 2. Stale manifest_sha256 -> FAIL
    dec_path = proj / P.RUNTIME_DECISION_NAME
    dec_path.write_text(json.dumps({
        "manifest_sha256": "0" * 64,
        "decision": "accept_shortfall",
        "decided_by": "owner",
        "reason": "Short test cut intentionally approved for pilot.",
    }), encoding="utf-8")
    assert P.evaluate_runtime_drift_decision(proj, shots, bible)["status"] == "DECISION_STALE"

    # 3. Wrong direction (accept_overrun on a shortfall) -> FAIL
    dec_path.write_text(json.dumps({
        "manifest_sha256": man_sha,
        "target_s": 300.0,
        "decision": "accept_overrun",
        "decided_by": "owner",
        "reason": "Wrong direction should never pass.",
    }), encoding="utf-8")
    assert P.evaluate_runtime_drift_decision(proj, shots, bible)["status"] == "DECISION_DIRECTION_MISMATCH"

    # 4. Short/empty reason -> FAIL
    dec_path.write_text(json.dumps({
        "manifest_sha256": man_sha,
        "target_s": 300.0,
        "decision": "accept_shortfall",
        "decided_by": "owner",
        "reason": "ok",
    }), encoding="utf-8")
    assert P.evaluate_runtime_drift_decision(proj, shots, bible)["status"] == "INVALID_DECISION"

    # 5. restage_script keeps keyframes blocked until script is re-staged!
    dec_path.write_text(json.dumps({
        "manifest_sha256": man_sha,
        "target_s": 300.0,
        "decision": "restage_script",
        "decided_by": "director",
        "reason": "Adding missing investigation beat before keyframes.",
    }), encoding="utf-8")
    ev_restage = P.evaluate_runtime_drift_decision(proj, shots, bible)
    assert ev_restage["ok"] is False
    assert ev_restage["status"] == "RESTAGE_REQUIRED"

    # 6. Animatic drift & SHA binding
    (proj / "ANIMATIC").mkdir()
    anim_rp = proj / "ANIMATIC" / "animatic_report.json"
    anim_rp.write_text(json.dumps({"duration_s": 120.0}), encoding="utf-8")
    anim_sha = _sha256_file(anim_rp)

    # Missing animatic_report_sha256 -> DECISION_STALE (H02)
    dec_path.write_text(json.dumps({
        "manifest_sha256": man_sha,
        "target_s": 300.0,
        "decision": "accept_shortfall",
        "decided_by": "owner",
        "reason": "Missing animatic sha must be rejected.",
    }), encoding="utf-8")
    assert P.evaluate_runtime_drift_decision(proj, shots, bible)["status"] == "DECISION_STALE"

    # 7. Valid hash- & target-bound accept_shortfall decision -> PASS
    dec_path.write_text(json.dumps({
        "manifest_sha256": man_sha,
        "target_s": 300.0,
        "animatic_report_sha256": anim_sha,
        "decision": "accept_shortfall",
        "decided_by": "owner",
        "reason": "Owner accepted condensed 18s vertical proof cut.",
    }), encoding="utf-8")
    ev_ok = P.evaluate_runtime_drift_decision(proj, shots, bible)
    assert ev_ok["ok"] is True
    assert ev_ok["status"] == "DECIDED"
    assert RV._runtime_rows(proj, bible, manifest) == []
    assert EP.build_effective_profile(proj)["gates"]["runtime_budget"]["status"] == "PASS"

    # 8. Valid adjust_target bringing drift within 10% -> PASS (animatic also matches adjusted target)
    kept_est_s = float(est["estimate_s"])
    anim_rp.write_text(json.dumps({"duration_s": kept_est_s}), encoding="utf-8")
    anim_sha2 = _sha256_file(anim_rp)
    dec_path.write_text(json.dumps({
        "manifest_sha256": man_sha,
        "target_s": 300.0,
        "animatic_report_sha256": anim_sha2,
        "decision": "adjust_target",
        "new_target_s": kept_est_s,
        "decided_by": "owner",
        "reason": "Target adjusted to match measured kept runtime.",
    }), encoding="utf-8")
    assert P.evaluate_runtime_drift_decision(proj, shots, bible)["ok"] is True

    # Out-of-range adjust_target (still >10% off) -> FAIL
    dec_path.write_text(json.dumps({
        "manifest_sha256": man_sha,
        "target_s": 300.0,
        "animatic_report_sha256": anim_sha2,
        "decision": "adjust_target",
        "new_target_s": round(kept_est_s * 3.0, 1),
        "decided_by": "owner",
        "reason": "Adjusted target still far from measured kept runtime.",
    }), encoding="utf-8")
    assert P.evaluate_runtime_drift_decision(proj, shots, bible)["status"] == "INVALID_DECISION"

    # 9. Animatic drift alone blocks even when kept_s equals authored target!
    tgt_min_eq = round(kept_est_s / 60.0, 4)
    tgt_s_eq = tgt_min_eq * 60.0
    (proj / "preprod" / "manifest.json").write_text(
        json.dumps({"target_minutes": tgt_min_eq}), encoding="utf-8"
    )
    dec_path.unlink()
    anim_rp.write_text(json.dumps({"duration_s": round(kept_est_s * 1.5, 1)}), encoding="utf-8")
    anim_sha3 = _sha256_file(anim_rp)
    ev_anim_only = P.evaluate_runtime_drift_decision(proj, shots, bible)
    assert ev_anim_only["ok"] is False
    assert ev_anim_only["status"] == "UNDECIDED"

    # 10. Parity: BOTH RV.keyframes_block() and lane_autopilot.keyframes_block() catch post-review animatic drift live!
    (proj / "beats.json").write_text(json.dumps([]), encoding="utf-8")
    rdir = proj / "preprod" / "review"
    adir = proj / "preprod" / "answers"
    rdir.mkdir(parents=True, exist_ok=True)
    adir.mkdir(parents=True, exist_ok=True)
    lens_tasks = []
    ans_hashes = {}
    for lens in ("continuity", "story_flow", "generability"):
        ap = adir / f"review_{lens}_CH01.json"
        ap.write_text(json.dumps({"lens": lens, "chapter_id": "CH01", "findings": []}), encoding="utf-8")
        lens_tasks.append({"lens": lens, "chapter_id": "CH01", "answer": str(ap)})
        ans_hashes[ap.name] = _sha256_file(ap)
    st_p = rdir / "review_state.json"
    st_p.write_text(json.dumps({"chapters": ["CH01"], "lens_tasks": lens_tasks}), encoding="utf-8")
    (proj / RV.REPORT_FILE).write_text(json.dumps({
        "schema_version": "preprod/1",
        "checks_version": RV._checks_version(bible),
        "exit_code": 0,
        "keyframes_blocked": False,
        "lenses_verified": True,
        "summary": {"hard_open": 0, "warn": 0},
        "findings": [],
        "reviewed_hashes": {
            "beats_sha256": _sha256_file(proj / "beats.json"),
            "bible_sha256": _sha256_file(proj / "story_bible.json"),
            "manifest_sha256": man_sha,
            "review_state_sha256": _sha256_file(st_p),
            "answers_sha256": ans_hashes,
        },
    }), encoding="utf-8")
    rv_blk = RV.keyframes_block(proj)
    ap_blk = AP.keyframes_block(proj)
    assert "runtime drift undecided" in rv_blk
    assert "runtime drift undecided" in ap_blk
    # Recording fresh valid overrun decision bound to manifest + target_s + animatic_report_sha256 unblocks BOTH!
    dec_path.write_text(json.dumps({
        "manifest_sha256": man_sha,
        "target_s": round(tgt_s_eq, 2),
        "animatic_report_sha256": anim_sha3,
        "decision": "accept_overrun",
        "decided_by": "owner",
        "reason": "Owner accepted longer placeholder animatic timing.",
    }), encoding="utf-8")
    assert RV.keyframes_block(proj) == ""
    assert AP.keyframes_block(proj) == ""


# ==============================================================================
# G05 — Cross-route scene drama contract + cold-reader brief
# ==============================================================================


def test_g05_scene_drama_contract_across_routes_and_cold_brief(tmp_path: Path):
    # Negative control: missing objective/obstacle/turn, invisible internal prose, flat audience_before == audience_after
    bible_bad = _minimal_bible(
        extra_rules={"scene_drama_contract_v1": True},
        scene_drama={
            "SC01": {
                "objective": "",
                "obstacle": "",
                "perceptible_action": "Mara feels guilty and silently realizes the ledger is compromised.",
                "audience_before": "Mara guards the ledger.",
                "audience_after": "Mara guards the ledger.",
            }
        },
    )
    beats_bad = [
        {
            "beat_id": "B001",
            "chapter_id": "CH01",
            "scene_id": "SC01",
            "location": "LOC_OFFICE",
            "characters_present": ["CHAR_MARA"],
            "framing": "Medium Shot",
            "action_summary": "Mara feels uneasy in her mind.",
            "opening_state": "Mara stands by the desk.",
            "subtext": "SECRET_SUBTEXT_MUST_NEVER_LEAK",
            "director_notes": "SECRET_DIRECTOR_NOTE_DO_NOT_SHOW",
            "truth_graph": {"killer": "OWEN"},
        }
    ]
    issues = DP.validate_scene_drama_contract(beats_bad, bible_bad, severity="HARD")
    codes = {i["code"] for i in issues}
    assert codes == {
        "SCENE_OBJECTIVE_MISSING",
        "SCENE_OBSTACLE_MISSING",
        "SCENE_TURN_MISSING",
        "SCENE_PERCEPTIBLE_ACTION_INVISIBLE",
        "SCENE_AUDIENCE_KNOWLEDGE_FLAT",
    }
    assert all(i["severity"] == "HARD" for i in issues)

    # Wired into preprod_review.code_checks() as HARD and effective_profile as FAIL
    cc = RV.code_checks(beats_bad, bible_bad, None)
    cc_codes = {r["class"] for r in cc if r["severity"] == "HARD"}
    assert "SCENE_OBJECTIVE_MISSING" in cc_codes
    assert "SCENE_PERCEPTIBLE_ACTION_INVISIBLE" in cc_codes

    proj_bad = tmp_path / "proj_drama_bad"
    proj_bad.mkdir()
    (proj_bad / "story_bible.json").write_text(json.dumps(bible_bad), encoding="utf-8")
    (proj_bad / "beats.json").write_text(json.dumps(beats_bad), encoding="utf-8")
    assert EP.build_effective_profile(proj_bad)["gates"]["scene_drama_contract"]["status"] == "FAIL"

    # Cold-reader brief strips subtext, director_notes, truth_graph
    brief = DP.build_cold_scene_brief(beats_bad, bible_bad)
    brief_blob = json.dumps(brief)
    scenes_blob = json.dumps(brief["scenes"])
    assert "SECRET_SUBTEXT_MUST_NEVER_LEAK" not in brief_blob
    assert "SECRET_DIRECTOR_NOTE_DO_NOT_SHOW" not in brief_blob
    assert "killer" not in brief_blob
    assert "OWEN" not in brief_blob
    assert "truth_graph" not in scenes_blob

    # Positive control across CS handoff route
    utts = [
        {
            "utt_id": "U001",
            "beat_id": "B001",
            "scene_id": "S01",
            "role": "dialogue",
            "speaker_id": "CHAR_MARA",
            "speaker_name": "Mara Vance",
            "addressee": "CHAR_OWEN",
            "listener_anchor": "Owen watches from the doorway.",
            "text": "Put the red ledger back on the desk.",
            "emotion": "firm",
            "pause_after_ms": 200,
            "track_owner": "video_native",
            "estimated_start_s": 0.2,
            "estimated_end_s": 4.0,
        }
    ]
    payload = {
        "handoff_schema": CS.HANDOFF_SCHEMA_ID,
        "story_id": "st_g05_ok",
        "channel_id": "ch_test",
        "rev_no": 1,
        "source_ir_schema_version": "1.1",
        "title": "The Ledger Transfer",
        "cs_audio_mode": "native_drama",
        "fs_audio_mode": "native_drama",
        "locale_context": {"locale": "en-US", "jurisdiction": "US"},
        "packaging_directives": {"include_narration_in_srt": False},
        "needs_backfill": False,
        "backfill_reasons": [],
        "ownership_policy": {"dialogue_lock_mode": "strict_hash_lock"},
        "prop_id_map": {},
        "treatment": {"theme": "Integrity"},
        "cast": [
            {
                "id": "CHAR_MARA",
                "name": "Mara Vance",
                "age": 42,
                "gender": "female",
                "role_archetype": "Clerk",
                "profession": "Clerk",
                "look_verbatim": "42yo woman in navy wool blazer.",
                "wardrobe_by_chapter": {"CH01": "Navy wool blazer."},
                "voice_profile": "steady alto",
            },
            {
                "id": "CHAR_OWEN",
                "name": "Owen Hale",
                "age": 55,
                "gender": "male",
                "role_archetype": "Lawyer",
                "profession": "Lawyer",
                "look_verbatim": "55yo man in charcoal coat.",
                "wardrobe_by_chapter": {"CH01": "Charcoal coat."},
                "voice_profile": "dry baritone",
            },
        ],
        "locations": [
            {
                "id": "LOC_OFFICE",
                "name": "Records Office",
                "look_verbatim": "Oak-paneled clerk office with brass desk lamp.",
                "ambient_sound": "quiet room tone",
                "lighting_mood": "warm_tungsten",
            }
        ],
        "props": [],
        "story_calendar": [{"story_day": 1, "scene_ids": ["S01"]}],
        "scene_weather": {"S01": "clear"},
        "knowledge_facts": [],
        "motifs": [],
        "must_show_evidence": [],
        "utterances": utts,
        "scenes": [
            {
                "scene_id": "S01",
                "chapter_id": "CH01",
                "heading": "INT. RECORDS OFFICE - NIGHT",
                "story_day": 1,
                "time_of_day": "NIGHT",
                "weather": "clear",
                "objective": "Mara seeks to keep the original ledger sealed overnight.",
                "obstacle": "Owen insists on taking the ledger before the morning audit.",
                "perceptible_action": "Mara locks the brass desk drawer and slides the key across her palm.",
                "audience_before": "Audience thinks Owen has routine authority to remove the file.",
                "audience_after": "Audience sees Mara lock the ledger against Owen's demand.",
                "value_shift": {"from": "compliance", "to": "defiance"},
                "causal_link": "therefore",
                "beat_ids": ["B001"],
            }
        ],
        "beats": [
            {
                "beat_id": "B001",
                "scene_id": "S01",
                "chapter_id": "CH01",
                "story_day": 1,
                "time_of_day": "NIGHT",
                "location_id": "LOC_OFFICE",
                "characters_present": ["CHAR_MARA", "CHAR_OWEN"],
                "speaker_id": "CHAR_MARA",
                "speaker_name": "Mara Vance",
                "addressee": "CHAR_OWEN",
                "listener_anchor": "Owen watches from the doorway.",
                "action_summary": "Mara shuts the drawer and stares steadily at Owen.",
                "pre_action": "",
                "pre_action_s": 0.0,
                "duration_s": 10,
                "target_trim_duration_s": 6.0,
                "estimated_screen_s": 6.0,
                "utterance_ids": ["U001"],
                "is_scene_turn": True,
                "prop_states": {},
                "prop_holders": {},
                "fs_holder_tracking": {},
                "prop_placements": {},
            }
        ],
    }
    payload["story_truth_sha256"] = CS.compute_story_truth_sha256(payload)
    payload["dialogue_lock_sha256"] = CS.compute_dialogue_lock_sha256(utts)
    proj_cs = tmp_path / "proj_cs_drama"
    CS.import_fs_handoff_project(payload, proj_cs, extra_world_rules={"scene_drama_contract_v1": True})
    ep_cs = EP.build_effective_profile(proj_cs)
    assert ep_cs["gates"]["scene_drama_contract"]["status"] == "PASS"


# ==============================================================================
# G07-P1 — Cross-scene jump tightening & causal preconditions across cut paths
# ==============================================================================


def test_g07_p1_cross_scene_tightening_and_causal_preconditions(tmp_path: Path, capsys):
    prev_office = {
        "shot_id": "SHOT_001",
        "beat_id": "B001",
        "scene_id": "SC01",
        "location": "LOC_OFFICE",
        "characters_present": ["CHAR_MARA"],
        "framing": "Medium Shot",
        "action_summary": "Mara sets the ledger on the desk.",
    }
    # 1. Bare Medium Wide Shot shared-char teleport MUST FAIL now (G07-P1)
    bad_mw = {
        "shot_id": "SHOT_002",
        "beat_id": "B002",
        "scene_id": "SC02",
        "location": "LOC_HALL",
        "characters_present": ["CHAR_MARA"],
        "framing": "Medium Wide Shot",
        "action_summary": "Mara speaks near the tall windows.",
    }
    iss_mw = SEQ.detect_pair_transition_issues(prev_office, bad_mw)
    assert any(x.startswith("SEQ_CROSS_SCENE_UNMOTIVATED_JUMP:") for x in iss_mw)

    # 2. Bare Insert Shot unmotivated location jump MUST FAIL
    bad_ins = {
        "shot_id": "SHOT_002",
        "beat_id": "B002",
        "scene_id": "SC02",
        "location": "LOC_HALL",
        "characters_present": ["CHAR_MARA"],
        "framing": "Insert Shot",
        "action_summary": "Close view of Mara's coat sleeve.",
    }
    iss_ins = SEQ.detect_pair_transition_issues(prev_office, bad_ins)
    assert any(x.startswith("SEQ_CROSS_SCENE_UNMOTIVATED_JUMP:") for x in iss_ins)

    # 3. No-shared-character unmotivated location cut MUST FAIL (SEQ_CROSS_SCENE_UNMOTIVATED_CUT)
    bad_noshare = {
        "shot_id": "SHOT_002",
        "beat_id": "B002",
        "scene_id": "SC02",
        "location": "LOC_HALL",
        "characters_present": ["CHAR_OWEN"],
        "framing": "Medium Close-Up",
        "action_summary": "Owen adjusts his collar.",
    }
    iss_ns = SEQ.detect_pair_transition_issues(prev_office, bad_noshare)
    assert any(x.startswith("SEQ_CROSS_SCENE_UNMOTIVATED_CUT:") for x in iss_ns)

    # 4. Positive controls: Wide Establishing Shot, departure, explicit transition_motivation -> 0 issues
    ok_est = {**bad_noshare, "framing": "Wide Establishing Shot"}
    assert SEQ.detect_pair_transition_issues(prev_office, ok_est) == []
    ok_mot = {**bad_mw, "transition_motivation": "Sound bridge of hallway footsteps into next morning"}
    assert SEQ.detect_pair_transition_issues(prev_office, ok_mot) == []
    ok_dep = {**prev_office, "continuity_role": "character_exit"}
    assert SEQ.detect_pair_transition_issues(ok_dep, bad_mw) == []

    # 5. ScreenplayCompiler propagates causal preconditions & transition_motivation from beats to shots
    bible = _minimal_bible()
    beats = [
        {
            "beat_id": "B001",
            "chapter_id": "CH01",
            "scene_id": "SC01",
            "location": "LOC_OFFICE",
            "characters_present": ["CHAR_MARA", "CHAR_OWEN"],
            "framing": "Medium Shot",
            "action_summary": "Owen offers the sealed transfer envelope across the desk.",
            "opening_state": "Owen and Mara stand across the desk.",
            "dialogue": "Sign this and walk away clean.",
            "speaker": "Owen Hale",
        },
        {
            "beat_id": "B002",
            "chapter_id": "CH01",
            "scene_id": "SC01",
            "location": "LOC_OFFICE",
            "characters_present": ["CHAR_MARA", "CHAR_OWEN"],
            "framing": "Medium Close-Up",
            "action_summary": "Mara pushes the envelope back untouched.",
            "opening_state": "The envelope rests between them.",
            "dialogue": "No.",
            "speaker": "Mara Vance",
            "requires_beat_id": "B001",
            "transition_motivation": "Direct reaction cut to the offer",
        },
    ]
    compiled = ScreenplayCompiler.compile_shots(bible, beats, audio_mode="native_drama", strict_bible=True)
    assert compiled["shots"][1]["requires_beat_id"] == "B001"
    assert compiled["shots"][1]["transition_motivation"] == "Direct reaction cut to the offer"

    # 6. Causal precondition dropped / reordered / bridge dropped
    offer_dropped = [compiled["shots"][1]]
    br_drop = SEQ.detect_causal_precondition_breaks(offer_dropped, compiled["shots"])
    assert any("CAUSAL_PRECONDITION_DROPPED" in x["issue"] for x in br_drop)

    reordered = [compiled["shots"][1], compiled["shots"][0]]
    br_reord = SEQ.detect_causal_precondition_breaks(reordered, compiled["shots"])
    assert any("CAUSAL_PRECONDITION_REORDERED" in x["issue"] for x in br_reord)

    bridge_shot = {"shot_id": "SHOT_BR", "beat_id": "B_BR", "transition_bridge_for": "SHOT_002_CH01"}
    br_bridge = SEQ.detect_causal_precondition_breaks(
        [compiled["shots"][0], compiled["shots"][1]],
        [compiled["shots"][0], bridge_shot, compiled["shots"][1]],
    )
    assert any("CAUSAL_BRIDGE_DROPPED" in x["issue"] for x in br_bridge)

    # 7. preprod_review.code_checks raises CAUSAL_PRECONDITION_BROKEN (HARD)
    cc_breaks = RV.code_checks([beats[1]], bible, {"shots": offer_dropped})
    assert any(r["class"] == "CAUSAL_PRECONDITION_BROKEN" and r["severity"] == "HARD" for r in cc_breaks)

    # 8. cli._assemble --allow-missing refuses specifically on POST_CUT_CONTINUITY_BROKEN / CAUSAL_PRECONDITION_DROPPED!
    proj = tmp_path / "proj_cut_caus"
    proj.mkdir()
    (proj / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    (proj / "beats.json").write_text(json.dumps(beats), encoding="utf-8")
    (proj / "shots_manifest.json").write_text(json.dumps(compiled), encoding="utf-8")
    vdir = proj / "verified_clips"
    vdir.mkdir()
    s2_id = compiled["shots"][1]["shot_id"]
    clip2 = vdir / f"{s2_id}.mp4"
    clip2.write_bytes(b"0" * 4096)
    clip2_sha = _sha256_file(clip2)
    fp2 = cli._render_fingerprint(cli.resolve_eval_shot(compiled["shots"][1], proj), False)
    (proj / "qc_audit_report.json").write_text(json.dumps({
        "passed_clips": {s2_id: str(clip2)},
        "render_fingerprints": {s2_id: fp2},
        "per_shot_qc": {
            s2_id: {
                "verdict": "PASS",
                "sha256": clip2_sha,
                "fingerprint": fp2,
            }
        },
    }), encoding="utf-8")
    capsys.readouterr()
    rc_asm = cli.main(["assemble", str(proj), "--allow-missing"])
    asm_out = capsys.readouterr().out
    assert rc_asm == 1
    assert "POST_CUT_CONTINUITY_BROKEN" in asm_out, asm_out
    assert "CAUSAL_PRECONDITION_DROPPED" in asm_out, asm_out


# ==============================================================================
# G18 — Delivery release manifest, rights, AI disclosure, safe-zone, separation
# ==============================================================================


def _setup_deliver_project(
    tmp_path: Path,
    *,
    model_first: bool = True,
    write_edl: bool = True,
    write_qc: bool = True,
) -> tuple[Path, Path, str]:
    proj = tmp_path / "proj_deliver"
    proj.mkdir(parents=True, exist_ok=True)
    mdir = proj / "MASTER_OUTPUT"
    mdir.mkdir()
    bible = _minimal_bible(extra_rules={"model_first_preprod_v1": model_first})
    (proj / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    shot_row = {
        "shot_id": "SHOT_001_CH01",
        "beat_id": "B001",
        "chapter_id": "CH01",
        "scene_id": "SC01",
        "location": "LOC_OFFICE",
        "duration_s": 5.0,
        "target_trim_duration_s": 5.0,
    }
    (proj / "beats.json").write_text(json.dumps([{
        "beat_id": "B001", "chapter_id": "CH01", "scene_id": "SC01", "location": "LOC_OFFICE",
        "characters_present": ["CHAR_MARA"], "action_summary": "Mara reads the ledger at the desk.",
        "opening_state": "Mara stands at the desk.",
    }]), encoding="utf-8")
    (proj / "shots_manifest.json").write_text(json.dumps({"shots": [shot_row]}), encoding="utf-8")
    master_mp4 = mdir / "final_master_1080p.mp4"
    master_mp4.write_bytes(b"locked-master-bytes-1080p")
    m_sha = _sha256_file(master_mp4)
    vdir = proj / "verified_clips"
    vdir.mkdir(exist_ok=True)
    clip_p = vdir / "SHOT_001_CH01.mp4"
    clip_p.write_bytes(b"clip-001")
    clip_sha = _sha256_file(clip_p)
    if write_qc:
        fp_c = cli._render_fingerprint(cli.resolve_eval_shot(shot_row, proj), False)
        (proj / "qc_audit_report.json").write_text(json.dumps({
            "passed_clips": {"SHOT_001_CH01": str(clip_p)},
            "render_fingerprints": {"SHOT_001_CH01": fp_c},
            "per_shot_qc": {"SHOT_001_CH01": {"verdict": "PASS", "sha256": clip_sha, "fingerprint": fp_c}},
        }), encoding="utf-8")
    lock_doc = {
        "schema": 1,
        "master_mp4": master_mp4.name,
        "master_abs": str(master_mp4.resolve()),
        "size_bytes": master_mp4.stat().st_size,
        "sha256": m_sha,
        "loudness_ok": True,
        "loudness": {"integrated_lufs": -16.0, "true_peak_dbfs": -2.0},
        "loudness_target": {"integrated_lufs": -16.0, "true_peak_dbfs": -1.5},
        "stem_ok": True,
        "duration_s": 5.0,
        "title": "The Ledger Test",
        "shot_timeline": [
            {
                "shot_id": "SHOT_001_CH01",
                "start_s": 0.0,
                "end_s": 5.0,
                "duration_s": 5.0,
                "trim_in_s": 0.0,
                "trim_out_s": 5.0,
                "speed_factor": 1.0,
                "clip_sha256": clip_sha,
            }
        ],
    }
    (mdir / "master_lock.json").write_text(json.dumps(lock_doc), encoding="utf-8")
    if write_edl:
        edl_entries = [{
            "order": 1,
            "shot_id": "SHOT_001_CH01",
            "scene_id": "SC01",
            "location": "LOC_OFFICE",
            "clip_name": "SHOT_001_CH01.mp4",
            "clip_sha256": clip_sha,
            "trim_in_s": 0.0,
            "trim_out_s": 5.0,
            "target_trim_duration_s": 5.0,
            "speed_factor": 1.0,
        }]
        edl_canon = json.dumps(edl_entries, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        edl_doc = {
            "schema_version": EDL.EDL_SCHEMA_VERSION,
            "shot_count": 1,
            "edl_sha256": hashlib.sha256(edl_canon.encode("utf-8")).hexdigest(),
            "entries": edl_entries,
        }
        (mdir / EDL.EDL_LOCK_NAME).write_text(json.dumps(edl_doc, indent=2), encoding="utf-8")
    return proj, master_mp4, m_sha


def _valid_attestation(m_sha: str, srt_rel: str, srt_sha: str) -> tuple[dict, dict]:
    rights = {
        "assets": [
            {"asset_id": "voice_mara", "kind": "voice", "source": "muse_native", "license_status": "cleared", "commercial_ok": True},
            {"asset_id": "amb_office", "kind": "ambience", "source": "cc0_library", "license_status": "cc0", "commercial_ok": True},
        ]
    }
    att = {
        "ai_disclosure": {"synthetic_media": True, "disclosure_label": "Altered or synthetic content (YouTube disclosure)"},
        "creative_approval": {"approved": True, "approved_by": "director_lead", "master_sha256": m_sha},
        "poster_approval": {"approved": True, "approved_by": "director_lead", "master_sha256": m_sha},
        "subtitles": {
            "forbidden_burned_in_languages": ["vi"],
            "burned_in_languages": [],
            "srt_path": srt_rel,
            "srt_sha256": srt_sha,
        },
        "vertical_safe_zone": {
            "width": 1080,
            "height": 1920,
            "boxes": [{"label": "title", "x1": 120, "y1": 340, "x2": 960, "y2": 520}],
        },
    }
    return rights, att


def _materialize_fake_kit(kit_dir: Path) -> dict:
    kit_dir.mkdir(parents=True, exist_ok=True)
    tr = kit_dir / "trailer.mp4"
    sh = kit_dir / "shorts.mp4"
    po = kit_dir / "poster.png"
    tr.write_bytes(b"trailer-mp4-bytes")
    sh.write_bytes(b"shorts-mp4-bytes")
    po.write_bytes(b"poster-png-bytes")
    return {
        "kit_dir": str(kit_dir),
        "trailer_mp4": str(tr),
        "shorts_mp4": str(sh),
        "poster_png": str(po),
        "audio_source": "locked_master",
    }


def test_g18_delivery_attestation_rights_safe_zone_and_separation(tmp_path: Path, capsys):
    proj, master_mp4, m_sha = _setup_deliver_project(tmp_path, model_first=True)
    srt_p = proj / "MASTER_OUTPUT" / "final_master_1080p.srt"
    srt_p.write_text("1\n00:00:00,000 --> 00:00:04,000\nThe ledger stays here.\n", encoding="utf-8")
    srt_sha = _sha256_file(srt_p)
    sfa_p = proj / "MASTER_OUTPUT" / "story_fact_audit.json"
    ml_sha_file = _sha256_file(proj / "MASTER_OUTPUT" / "master_lock.json")
    valid_sfa = {
        "verification_status": "PASS",
        "missing_high": 0,
        "asr_unverified_shots": [],
        "unreadable": [],
        "unreadable_high": 0,
        "gate_errors": {},
        "gate_ok": True,
        "plan_only": False,
        "master_mp4": master_mp4.name,
        "master_sha256": m_sha,
        "master_lock_sha256": ml_sha_file,
    }
    sfa_p.write_text(json.dumps(valid_sfa), encoding="utf-8")
    fake_kit = _materialize_fake_kit(proj / "MASTER_OUTPUT" / "DELIVERY_KIT")

    with (
        patch.object(MasterAssembler, "_probe_duration", return_value=5.0),
        patch.object(DeliveryPackager, "build_delivery_kit", return_value=dict(fake_kit)),
    ):
        # 1. Missing attestation under model_first_preprod_v1 / --strict-release -> REFUSED (exit 2)
        assert cli.main(["deliver", str(proj), "--strict-release"]) == 2
        capsys.readouterr()

        rights, att = _valid_attestation(m_sha, "MASTER_OUTPUT/final_master_1080p.srt", srt_sha)

        # 2. Uncleared rights -> REFUSED
        bad_rights = {"assets": [{**rights["assets"][0], "license_status": "unknown", "commercial_ok": False}]}
        (proj / DeliveryPackager.RIGHTS_LEDGER_NAME).write_text(json.dumps(bad_rights), encoding="utf-8")
        (proj / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps(att), encoding="utf-8")
        assert cli.main(["deliver", str(proj), "--strict-release"]) == 2
        assert "rights_ledger" in capsys.readouterr().out

        # Restore valid rights; test stale creative_approval & wrong poster_approval master_sha256 (H06) -> REFUSED
        (proj / DeliveryPackager.RIGHTS_LEDGER_NAME).write_text(json.dumps(rights), encoding="utf-8")
        stale_att = {**att, "creative_approval": {**att["creative_approval"], "master_sha256": "a" * 64}}
        (proj / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps(stale_att), encoding="utf-8")
        assert cli.main(["deliver", str(proj), "--strict-release"]) == 2
        assert "creative_approval" in capsys.readouterr().out

        bad_poster_att = {**att, "poster_approval": {**att["poster_approval"], "master_sha256": "c" * 64}}
        (proj / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps(bad_poster_att), encoding="utf-8")
        assert cli.main(["deliver", str(proj), "--strict-release"]) == 2
        assert "poster_approval" in capsys.readouterr().out

        # Missing subtitles declaration in strict mode (H06) -> REFUSED
        no_sub_att = {k: v for k, v in att.items() if k != "subtitles"}
        (proj / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps(no_sub_att), encoding="utf-8")
        assert cli.main(["deliver", str(proj), "--strict-release"]) == 2
        assert "subtitles" in capsys.readouterr().out

        # Empty vertical_safe_zone={} or boxes=[] without no_overlays=true (H06) -> REFUSED
        for bad_vsz in ({}, {"width": 1080, "height": 1920, "boxes": []}):
            (proj / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(
                json.dumps({**att, "vertical_safe_zone": bad_vsz}), encoding="utf-8"
            )
            assert cli.main(["deliver", str(proj), "--strict-release"]) == 2
            capsys.readouterr()

        # Explicit no_overlays=true with 1080x1920 passes safe-zone validation cleanly
        assert DeliveryPackager.validate_vertical_safe_zone({"width": 1080, "height": 1920, "no_overlays": True})["ok"] is True

        # Failed story_fact_audit.json (H06) -> REFUSED
        sfa_p.write_text(json.dumps({**valid_sfa, "verification_status": "FAIL", "missing_high": 1, "gate_ok": False}), encoding="utf-8")
        (proj / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps(att), encoding="utf-8")
        assert cli.main(["deliver", str(proj), "--strict-release"]) == 2
        assert "story_fact_audit" in capsys.readouterr().out
        sfa_p.write_text(json.dumps(valid_sfa), encoding="utf-8")

        # Forbidden burned-in subtitle language ("vi") -> REFUSED
        bad_sub_att = {**att, "subtitles": {**att["subtitles"], "burned_in_languages": ["vi"]}}
        (proj / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps(bad_sub_att), encoding="utf-8")
        assert cli.main(["deliver", str(proj), "--strict-release"]) == 2
        assert "forbidden burned-in" in capsys.readouterr().out

        # Out-of-bounds 9:16 vertical safe-zone box -> REFUSED
        bad_vsz_att = {
            **att,
            "vertical_safe_zone": {
                "width": 1080,
                "height": 1920,
                "boxes": [{"label": "clipped_caption", "x1": 10, "y1": 1600, "x2": 1060, "y2": 1850}],
            },
        }
        (proj / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps(bad_vsz_att), encoding="utf-8")
        assert cli.main(["deliver", str(proj), "--strict-release"]) == 2
        assert "safe zone" in capsys.readouterr().out

        # Smuggling upload_status=UPLOADED or publish_acceptance_status=APPROVED -> REFUSED
        smug_att = {**att, "upload_status": "UPLOADED", "publish_acceptance_status": "APPROVED"}
        (proj / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps(smug_att), encoding="utf-8")
        assert cli.main(["deliver", str(proj), "--strict-release"]) == 2
        out_smug = capsys.readouterr().out
        assert "upload_status=UPLOADED" in out_smug
        assert "publish_acceptance_status" in out_smug

        # Positive control: valid attestation -> DELIVERED, NOT_UPLOADED, PENDING_OWNER_ACCEPTANCE, release_ready=True
        (proj / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps(att), encoding="utf-8")
        assert cli.main(["deliver", str(proj), "--strict-release"]) == 0
        out_ok = json.loads(capsys.readouterr().out)
        assert out_ok["delivery_status"] == "DELIVERED"
        assert out_ok["upload_status"] == "NOT_UPLOADED"
        assert out_ok["publish_acceptance_status"] == "PENDING_OWNER_ACCEPTANCE"
        assert out_ok["release_ready"] is True
        man_p = Path(out_ok["delivery_manifest"])
        assert man_p.is_file()
        man_doc = json.loads(man_p.read_text(encoding="utf-8"))
        assert man_doc["master_sha256"] == m_sha
        assert man_doc["attestation"]["vertical_safe_zone_checked"] is True
        assert man_doc["attestation"]["vertical_safe_zone_ok"] is True

        # effective_profile delivery_release gate: PASS on valid manifest + real artifacts on disk
        assert EP.build_effective_profile(proj)["gates"]["delivery_release"]["status"] == "PASS"

        # H05: mutating rights_ledger.json to commercial_ok=False AFTER deliver -> FAIL in effective_profile!
        (proj / DeliveryPackager.RIGHTS_LEDGER_NAME).write_text(json.dumps(bad_rights), encoding="utf-8")
        assert EP.build_effective_profile(proj)["gates"]["delivery_release"]["status"] == "FAIL"
        (proj / DeliveryPackager.RIGHTS_LEDGER_NAME).write_text(json.dumps(rights), encoding="utf-8")
        assert EP.build_effective_profile(proj)["gates"]["delivery_release"]["status"] == "PASS"

        # H05: flipping loudness_ok=False / stem_ok=False in master_lock.json -> FAIL in effective_profile!
        ml_p = proj / "MASTER_OUTPUT" / "master_lock.json"
        ml_orig = json.loads(ml_p.read_text(encoding="utf-8"))
        ml_p.write_text(json.dumps({**ml_orig, "loudness_ok": False, "stem_ok": False}), encoding="utf-8")
        assert EP.build_effective_profile(proj)["gates"]["delivery_release"]["status"] == "FAIL"
        ml_p.write_text(json.dumps(ml_orig), encoding="utf-8")

        # H05: deleting a delivered artifact file on disk -> FAIL in effective_profile!
        Path(fake_kit["poster_png"]).unlink()
        assert EP.build_effective_profile(proj)["gates"]["delivery_release"]["status"] == "FAIL"
        Path(fake_kit["poster_png"]).write_bytes(b"poster-png-bytes")
        assert EP.build_effective_profile(proj)["gates"]["delivery_release"]["status"] == "PASS"

        # Tampering publish_acceptance_status in delivery_manifest.json -> FAIL in effective_profile
        man_doc["publish_acceptance_status"] = "APPROVED"
        man_p.write_text(json.dumps(man_doc), encoding="utf-8")
        assert EP.build_effective_profile(proj)["gates"]["delivery_release"]["status"] == "FAIL"

        # Stale master_sha256 after master re-render -> FAIL in effective_profile
        man_doc["publish_acceptance_status"] = "PENDING_OWNER_ACCEPTANCE"
        man_doc["master_sha256"] = "b" * 64
        man_p.write_text(json.dumps(man_doc), encoding="utf-8")
        assert EP.build_effective_profile(proj)["gates"]["delivery_release"]["status"] == "FAIL"

    # Non-strict mode (`model_first_preprod_v1=False`): omitted attestation -> DELIVERED locally with release_ready=False & PARTIAL gate,
    # whereas an explicitly provided uncleared rights_ledger STILL refuses!
    proj_ns, _, _ = _setup_deliver_project(tmp_path / "ns", model_first=False)
    fake_kit_ns = _materialize_fake_kit(proj_ns / "MASTER_OUTPUT" / "DELIVERY_KIT")
    with (
        patch.object(MasterAssembler, "_probe_duration", return_value=5.0),
        patch.object(DeliveryPackager, "build_delivery_kit", return_value=dict(fake_kit_ns)),
    ):
        assert cli.main(["deliver", str(proj_ns)]) == 0
        out_ns = json.loads(capsys.readouterr().out)
        assert out_ns["release_ready"] is False
        assert out_ns["upload_status"] == "NOT_UPLOADED"
        assert EP.build_effective_profile(proj_ns)["gates"]["delivery_release"]["status"] == "PARTIAL"

        # Explicit uncleared rights still refused even in non-strict mode
        (proj_ns / DeliveryPackager.RIGHTS_LEDGER_NAME).write_text(
            json.dumps({"assets": [{"asset_id": "m1", "kind": "music", "source": "web", "license_status": "unknown", "commercial_ok": False}]}),
            encoding="utf-8",
        )
        assert cli.main(["deliver", str(proj_ns)]) == 2
        capsys.readouterr()


# ==============================================================================
# Opening-title slate bounds & authenticity in edl_lock (H07)
# ==============================================================================


def test_edl_lock_opening_title_slate_bounds(tmp_path: Path):
    c_sha = _sha256_bytes(b"clip-title-test")
    edl = {
        "entries": [
            {
                "shot_id": "SHOT_001_CH01",
                "trim_in_s": 0.0,
                "trim_out_s": 2.5,
                "speed_factor": 1.0,
                "clip_sha256": c_sha,
            }
        ]
    }
    row = {
        "shot_id": "SHOT_001_CH01",
        "start_s": 2.5,
        "end_s": 5.0,
        "duration_s": 2.5,
        "trim_in_s": 0.0,
        "trim_out_s": 2.5,
        "speed_factor": 1.0,
        "clip_sha256": c_sha,
    }
    # 1. Without opening_title_s, start_s=2.5 MUST STILL FAIL as NONZERO_INITIAL_START
    res_no_title = EDL.verify_master_timeline(edl, {"duration_s": 5.0, "shot_timeline": [row]})
    assert res_no_title["ok"] is False
    assert any(m.get("reason") == "NONZERO_INITIAL_START" for m in res_no_title["mismatches"])

    # 2. Bare opening_title_s without verified opening_title_slate FAILS (H07)
    res_bare = EDL.verify_master_timeline(edl, {"duration_s": 5.0, "opening_title_s": 2.5, "shot_timeline": [row]})
    assert res_bare["ok"] is False
    assert any(m.get("reason") == "OPENING_TITLE_UNVERIFIED" for m in res_bare["mismatches"])

    # 3. Impossible 5-second master lock with shot 10s..15s & opening_title_s=10 FAILS (H07!)
    row_imp = {**row, "start_s": 10.0, "end_s": 15.0, "duration_s": 5.0, "trim_out_s": 5.0}
    edl_imp = {"entries": [{**edl["entries"][0], "trim_out_s": 5.0}]}
    res_imp = EDL.verify_master_timeline(edl_imp, {
        "duration_s": 5.0,
        "opening_title_s": 10.0,
        "opening_title_slate": {"filename": "00_opening_title.mp4", "duration_s": 10.0, "sha256": "a" * 64},
        "shot_timeline": [row_imp],
    })
    assert res_imp["ok"] is False
    assert any(m.get("reason") == "TIMELINE_EXCEEDS_MASTER_DURATION" for m in res_imp["mismatches"])

    # 4. Real verified opening_title_slate on disk + matching master duration_s=5.0 -> PASSES!
    ncd = tmp_path / "normalized_clips"
    ncd.mkdir()
    slate_mp4 = ncd / "00_opening_title.mp4"
    slate_mp4.write_bytes(b"real-opening-title-slate-bytes")
    slate_sha = _sha256_file(slate_mp4)
    lock_ok = {
        "master_abs": str((tmp_path / "final_master_1080p.mp4").resolve()),
        "duration_s": 5.0,
        "normalized_clips_dir": str(ncd),
        "opening_title_s": 2.5,
        "opening_title_slate": {"filename": "00_opening_title.mp4", "duration_s": 2.5, "sha256": slate_sha},
        "shot_timeline": [row],
    }
    assert EDL.verify_master_timeline(edl, lock_ok)["ok"] is True

    # 5. Tampering 00_opening_title.mp4 bytes on disk -> FAILS (OPENING_TITLE_SLATE_SHA_MISMATCH)
    slate_mp4.write_bytes(b"tampered-slate-bytes")
    res_tamp = EDL.verify_master_timeline(edl, lock_ok)
    assert res_tamp["ok"] is False
    assert any(m.get("reason") == "OPENING_TITLE_SLATE_SHA_MISMATCH" for m in res_tamp["mismatches"])


# ==============================================================================
# Astra P1 R1 Counterexample Regression Suite (H01-H04, M01-M03)
# ==============================================================================


def test_astra_r1_h01_h02_g04_parity_and_directional_counterexamples(lane_autopilot, tmp_path: Path):
    AP = lane_autopilot
    def _build_verified_proj(name: str, target_s: float, shots: list[dict]) -> tuple[Path, str]:
        p = tmp_path / name
        p.mkdir()
        (p / "preprod" / "review").mkdir(parents=True)
        (p / "preprod" / "answers").mkdir(parents=True)
        bible = _minimal_bible(extra_rules={"target_runtime_s": target_s})
        (p / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
        (p / "beats.json").write_text(json.dumps([]), encoding="utf-8")
        man_p = p / "shots_manifest.json"
        man_p.write_text(json.dumps({"shots": shots}), encoding="utf-8")
        msha = _sha256_file(man_p)
        lt, ah = [], {}
        for lens in ("continuity", "story_flow", "generability"):
            ap = p / "preprod" / "answers" / f"review_{lens}_CH01.json"
            ap.write_text(json.dumps({"lens": lens, "chapter_id": "CH01", "findings": []}), encoding="utf-8")
            lt.append({"lens": lens, "chapter_id": "CH01", "answer": str(ap)})
            ah[ap.name] = _sha256_file(ap)
        stp = p / "preprod" / "review" / "review_state.json"
        stp.write_text(json.dumps({"chapters": ["CH01"], "lens_tasks": lt}), encoding="utf-8")
        (p / RV.REPORT_FILE).write_text(json.dumps({
            "schema_version": "preprod/1",
            "checks_version": RV._checks_version(bible),
            "exit_code": 0,
            "keyframes_blocked": False,
            "lenses_verified": True,
            "summary": {"hard_open": 0, "warn": 0},
            "findings": [],
            "reviewed_hashes": {
                "beats_sha256": _sha256_file(p / "beats.json"),
                "bible_sha256": _sha256_file(p / "story_bible.json"),
                "manifest_sha256": msha,
                "review_state_sha256": _sha256_file(stp),
                "answers_sha256": ah,
            },
        }), encoding="utf-8")
        return p, msha

    # H01.1: UTF-8 BOM runtime_decision.json -> BOTH allow identically
    sh_short = [{"shot_id": "S1", "chapter_id": "CH01", "duration_s": 10.0, "target_trim_duration_s": 7.0}]
    p1, msha1 = _build_verified_proj("bom_dec", 10.0, sh_short)
    (p1 / P.RUNTIME_DECISION_NAME).write_bytes(
        b"\xef\xbb\xbf" + json.dumps({
            "manifest_sha256": msha1, "target_s": 10.0, "decision": "accept_shortfall",
            "decided_by": "owner", "reason": "BOM-encoded approved shortfall cut.",
        }).encode("utf-8")
    )
    assert RV.keyframes_block(p1) == ""
    assert AP.keyframes_block(p1) == ""

    # H01.2: UTF-8 BOM animatic with 40% overrun -> BOTH block identically
    sh_ok = [{"shot_id": "S1", "chapter_id": "CH01", "duration_s": 10.0, "target_trim_duration_s": 10.0}]
    p2, _ = _build_verified_proj("bom_anim", 10.0, sh_ok)
    (p2 / "ANIMATIC").mkdir()
    (p2 / "ANIMATIC" / "animatic_report.json").write_bytes(b"\xef\xbb\xbf" + json.dumps({"duration_s": 14.0}).encode("utf-8"))
    assert bool(RV.keyframes_block(p2)) is True
    assert bool(AP.keyframes_block(p2)) is True

    # H01.3 / R3-H01: Four chapters x 2.24s = 8.96s vs target 10.0s (10.4% exact drift BEFORE rounding!) -> BOTH block identically;
    # while 4 x 2.25s = 9.00s vs target 10.0s (exact 10.0% boundary) -> BOTH allow identically!
    sh_4ch = [{"shot_id": f"S{i}", "chapter_id": f"CH0{i}", "duration_s": 10.0, "target_trim_duration_s": 2.24} for i in range(1, 5)]
    p3, _ = _build_verified_proj("four_ch", 10.0, sh_4ch)
    assert "UNDECIDED" in RV.keyframes_block(p3)
    assert "UNDECIDED" in AP.keyframes_block(p3)
    sh_4ch_ok = [{"shot_id": f"S{i}", "chapter_id": f"CH0{i}", "duration_s": 10.0, "target_trim_duration_s": 2.25} for i in range(1, 5)]
    p3_ok, _ = _build_verified_proj("four_ch_ok", 10.0, sh_4ch_ok)
    assert RV.keyframes_block(p3_ok) == ""
    assert AP.keyframes_block(p3_ok) == ""

    # H02.1: Contradictory drift (kept=7s < 10s AND animatic=14s > 10s) with accept_shortfall -> BOTH BLOCK!
    p4, msha4 = _build_verified_proj("opposing", 10.0, sh_short)
    (p4 / "ANIMATIC").mkdir()
    ap4 = p4 / "ANIMATIC" / "animatic_report.json"
    ap4.write_text(json.dumps({"duration_s": 14.0}), encoding="utf-8")
    (p4 / P.RUNTIME_DECISION_NAME).write_text(json.dumps({
        "manifest_sha256": msha4, "target_s": 10.0, "animatic_report_sha256": _sha256_file(ap4),
        "decision": "accept_shortfall", "decided_by": "owner", "reason": "Trying to waive 14s overrun as shortfall.",
    }), encoding="utf-8")
    assert "DECISION_DIRECTION_MISMATCH" in RV.keyframes_block(p4)
    assert "DECISION_DIRECTION_MISMATCH" in AP.keyframes_block(p4)

    # H02.2: Malformed animatic_report.json with matching kept runtime -> BOTH BLOCK!
    p5, _ = _build_verified_proj("corrupt_anim", 10.0, sh_ok)
    (p5 / "ANIMATIC").mkdir()
    (p5 / "ANIMATIC" / "animatic_report.json").write_text("{bad json", encoding="utf-8")
    assert "ANIMATIC_REPORT_UNREADABLE" in RV.keyframes_block(p5)
    assert "ANIMATIC_REPORT_UNREADABLE" in AP.keyframes_block(p5)

    # H02.3: build_route_plan(target_minutes=5.0) connects initialized target to runtime_budget gate!
    p6 = tmp_path / "route_tgt"
    p6.mkdir()
    (p6 / "story_bible.json").write_text(json.dumps(_minimal_bible()), encoding="utf-8")
    (p6 / "shots_manifest.json").write_text(json.dumps({"shots": sh_short}), encoding="utf-8")
    rp6 = EP.build_route_plan(p6, target_minutes=5.0)
    assert rp6["profile"]["gates"]["runtime_budget"]["status"] == "FAIL"


def test_astra_r1_h03_h04_m01_m02_m03_counterexamples(lane_autopilot, tmp_path: Path):
    # H03: P0 checks_version ("preprod-review/4+gap-g7/1") on a P1 model_first / scene_drama film MUST BLOCK on BOTH gates!
    AP = lane_autopilot
    p_obs = tmp_path / "obs_p0"
    (p_obs / "preprod" / "review").mkdir(parents=True)
    (p_obs / "preprod" / "answers").mkdir(parents=True)
    bible_p1 = _minimal_bible(extra_rules={"review_s1_v1": True, "gap_g7_v1": True, "scene_drama_contract_v1": True})
    (p_obs / "story_bible.json").write_text(json.dumps(bible_p1), encoding="utf-8")
    (p_obs / "beats.json").write_text(json.dumps([]), encoding="utf-8")
    (p_obs / "shots_manifest.json").write_text(json.dumps({"shots": []}), encoding="utf-8")
    lt, ah = [], {}
    for lens in ("continuity", "story_flow", "generability"):
        ap = p_obs / "preprod" / "answers" / f"review_{lens}_CH01.json"
        ap.write_text(json.dumps({"lens": lens, "chapter_id": "CH01", "findings": []}), encoding="utf-8")
        lt.append({"lens": lens, "chapter_id": "CH01", "answer": str(ap)})
        ah[ap.name] = _sha256_file(ap)
    stp = p_obs / "preprod" / "review" / "review_state.json"
    stp.write_text(json.dumps({"chapters": ["CH01"], "lens_tasks": lt}), encoding="utf-8")
    (p_obs / RV.REPORT_FILE).write_text(json.dumps({
        "schema_version": "preprod/1",
        "checks_version": "preprod-review/4+gap-g7/1",
        "exit_code": 0,
        "keyframes_blocked": False,
        "lenses_verified": True,
        "summary": {"hard_open": 0, "warn": 0},
        "findings": [],
        "reviewed_hashes": {
            "beats_sha256": _sha256_file(p_obs / "beats.json"),
            "bible_sha256": _sha256_file(p_obs / "story_bible.json"),
            "manifest_sha256": _sha256_file(p_obs / "shots_manifest.json"),
            "review_state_sha256": _sha256_file(stp),
            "answers_sha256": ah,
        },
    }), encoding="utf-8")
    assert RV.keyframes_block(p_obs) != ""
    assert AP.keyframes_block(p_obs) == RV.keyframes_block(p_obs)

    # H04: trivial transition_motivation ("xxxxxx", "hard cut"), reordered bridge, malformed dep, valid requires_shot_id
    prev_s = {"shot_id": "S1", "scene_id": "SC01", "location": "LOC_OFFICE", "characters_present": ["CHAR_MARA"], "framing": "Medium Shot"}
    for bogus in ("xxxxxx", "hard cut", "jump cut"):
        curr_s = {"shot_id": "S2", "scene_id": "SC02", "location": "LOC_HALL", "characters_present": ["CHAR_MARA"], "framing": "Medium Shot", "transition_motivation": bogus}
        assert any("SEQ_CROSS_SCENE_UNMOTIVATED_JUMP" in x for x in SEQ.detect_pair_transition_issues(prev_s, curr_s)), bogus
    # Surviving bridge placed AFTER its target -> CAUSAL_BRIDGE_REORDERED
    br_after = SEQ.detect_causal_precondition_breaks([
        {"shot_id": "S_TGT", "beat_id": "B2"},
        {"shot_id": "S_BR", "beat_id": "B_BR", "transition_bridge_for": "S_TGT"},
    ])
    assert any("CAUSAL_BRIDGE_REORDERED" in x["issue"] for x in br_after)
    # Malformed dependency object -> CAUSAL_PRECONDITION_MALFORMED
    br_malf = SEQ.detect_causal_precondition_breaks([
        {"shot_id": "S1", "beat_id": "B1", "requires_beat_id": {"id": "B0"}},
    ])
    assert any("CAUSAL_PRECONDITION_MALFORMED" in x["issue"] for x in br_malf)
    # Valid requires_shot_id on beat 2 resolves cleanly via manifest alias_map in code_checks (0 false HARD!)
    bible_ok = _minimal_bible()
    beats_sid = [
        {"beat_id": "B1", "chapter_id": "CH01", "scene_id": "SC01", "location": "LOC_OFFICE", "characters_present": ["CHAR_MARA"], "framing": "Medium Shot", "action_summary": "Mara opens the ledger.", "opening_state": "Mara at desk."},
        {"beat_id": "B2", "chapter_id": "CH01", "scene_id": "SC01", "location": "LOC_OFFICE", "characters_present": ["CHAR_MARA"], "framing": "Medium Close-Up", "action_summary": "Mara closes the ledger.", "opening_state": "Ledger open.", "requires_shot_id": "SHOT_001_CH01"},
    ]
    comp_sid = ScreenplayCompiler.compile_shots(bible_ok, beats_sid, audio_mode="native_drama", strict_bible=True)
    assert comp_sid["shots"][0]["scene_id"] == "SC01"  # M03: scene_id preserved unconditionally!
    cc_sid = RV.code_checks(beats_sid, bible_ok, comp_sid)
    assert not any(r["class"] == "CAUSAL_PRECONDITION_BROKEN" for r in cc_sid)
    # H04: CS handoff importer preserves requires_shot_id and transition_bridge_for onto compiled shots
    utts_h4 = [{
        "utt_id": "U1", "beat_id": "B002", "scene_id": "S01", "role": "dialogue",
        "speaker_id": "CHAR_MARA", "speaker_name": "Mara Vance", "addressee": "CHAR_OWEN",
        "listener_anchor": "Owen listens.", "text": "Keep the seal closed.", "emotion": "firm",
        "pause_after_ms": 200, "track_owner": "video_native", "estimated_start_s": 0.2, "estimated_end_s": 3.0,
    }]
    cs_h4 = {
        "handoff_schema": CS.HANDOFF_SCHEMA_ID, "story_id": "st_h4", "channel_id": "ch_h4", "rev_no": 1,
        "source_ir_schema_version": "1.1", "title": "Bridge Test", "cs_audio_mode": "native_drama",
        "fs_audio_mode": "native_drama", "locale_context": {"locale": "en-US", "jurisdiction": "US"},
        "packaging_directives": {"include_narration_in_srt": False}, "needs_backfill": False,
        "backfill_reasons": [], "ownership_policy": {"dialogue_lock_mode": "strict_hash_lock"},
        "prop_id_map": {}, "treatment": {"theme": "Integrity"},
        "cast": [
            {"id": "CHAR_MARA", "name": "Mara Vance", "age": 42, "gender": "female", "role_archetype": "Clerk",
             "profession": "Clerk", "look_verbatim": "42yo woman in navy blazer.", "wardrobe_by_chapter": {"CH01": "Navy blazer."}, "voice_profile": "alto"},
            {"id": "CHAR_OWEN", "name": "Owen Hale", "age": 55, "gender": "male", "role_archetype": "Lawyer",
             "profession": "Lawyer", "look_verbatim": "55yo man in charcoal coat.", "wardrobe_by_chapter": {"CH01": "Charcoal coat."}, "voice_profile": "baritone"},
        ],
        "locations": [{"id": "LOC_OFFICE", "name": "Office", "look_verbatim": "Oak clerk office.", "ambient_sound": "quiet", "lighting_mood": "warm"}],
        "props": [], "story_calendar": [{"story_day": 1, "scene_ids": ["S01"]}], "scene_weather": {"S01": "clear"},
        "knowledge_facts": [], "motifs": [], "must_show_evidence": [], "utterances": utts_h4,
        "scenes": [{"scene_id": "S01", "chapter_id": "CH01", "heading": "INT. OFFICE - NIGHT", "story_day": 1,
                    "time_of_day": "NIGHT", "weather": "clear", "value_shift": {"from": "calm", "to": "tense"},
                    "causal_link": "therefore", "beat_ids": ["B001", "B002"]}],
        "beats": [
            {"beat_id": "B001", "scene_id": "S01", "chapter_id": "CH01", "story_day": 1, "time_of_day": "NIGHT",
             "location_id": "LOC_OFFICE", "characters_present": ["CHAR_MARA"], "speaker_id": None, "speaker_name": None,
             "addressee": None, "listener_anchor": "", "action_summary": "Mara steps through the oak doorway.",
             "pre_action": "", "pre_action_s": 0.0, "duration_s": 10, "target_trim_duration_s": 5.0,
             "estimated_screen_s": 5.0, "utterance_ids": [], "transition_bridge_for": "SHOT_002_CH01",
             "prop_states": {}, "prop_holders": {}, "fs_holder_tracking": {}, "prop_placements": {}},
            {"beat_id": "B002", "scene_id": "S01", "chapter_id": "CH01", "story_day": 1, "time_of_day": "NIGHT",
             "location_id": "LOC_OFFICE", "characters_present": ["CHAR_MARA", "CHAR_OWEN"], "speaker_id": "CHAR_MARA",
             "speaker_name": "Mara Vance", "addressee": "CHAR_OWEN", "listener_anchor": "Owen listens.",
             "action_summary": "Mara sets the ledger on the desk.", "pre_action": "", "pre_action_s": 0.0,
             "duration_s": 10, "target_trim_duration_s": 5.0, "estimated_screen_s": 5.0, "utterance_ids": ["U1"],
             "requires_shot_id": "SHOT_001_CH01", "prop_states": {}, "prop_holders": {},
             "fs_holder_tracking": {}, "prop_placements": {}},
        ],
    }
    cs_h4["story_truth_sha256"] = CS.compute_story_truth_sha256(cs_h4)
    cs_h4["dialogue_lock_sha256"] = CS.compute_dialogue_lock_sha256(utts_h4)
    p_cs_h4 = tmp_path / "cs_h4_proj"
    CS.import_fs_handoff_project(cs_h4, p_cs_h4)
    cs_man = json.loads((p_cs_h4 / "shots_manifest.json").read_text(encoding="utf-8"))
    assert cs_man["shots"][0]["transition_bridge_for"] == "SHOT_002_CH01"
    assert cs_man["shots"][1]["requires_shot_id"] == "SHOT_001_CH01"

    # M01: route-init prepare command has --srt and --target-minutes, detects handoff_lock.json, strict runtime-tag name
    p_m1 = tmp_path / "m1_empty"
    plan_m1 = EP.build_route_plan(p_m1, target_minutes=5, repo_root=tmp_path / "fake-studio-rt-copy")
    assert "--srt" in plan_m1["next_step"]["command"]
    assert "--target-minutes 5" in plan_m1["next_step"]["command"]
    assert plan_m1["runtime"]["execution_lane"] == "dev_worktree_no_live_send"
    plan_rt = EP.build_route_plan(p_m1, repo_root=tmp_path / "studio-rt-20261210-195")
    assert plan_rt["runtime"]["execution_lane"] == "runtime_tag_lane"
    p_hl = tmp_path / "m1_handoff"
    p_hl.mkdir()
    (p_hl / "handoff_lock.json").write_text("{}", encoding="utf-8")
    assert EP.build_route_plan(p_hl)["route"] == "cs_handoff"

    # M02: corrupted/forged provenance ledger flagged & refuses append; auto_step prepare attributed to mode="auto"
    p_m2 = tmp_path / "m2_prov"
    (p_m2 / "preprod").mkdir(parents=True)
    lp = p_m2 / "preprod" / P.PROVENANCE_LEDGER_NAME
    lp.write_text("{corrupt", encoding="utf-8")
    rd_bad = P.read_provenance_ledger(p_m2)
    assert rd_bad["ok"] is False and rd_bad["corrupted"] is True
    with pytest.raises(ValueError, match="corrupted provenance ledger"):
        P.record_provenance_event(p_m2, stage="x")
    lp.write_text(json.dumps({
        "schema_version": P.SCHEMA_VERSION,
        "events": [{"event_id": 99, "stage": "forged", "mode": "cli", "author": "owner"}],
        "summary": {"event_count": 1},
    }), encoding="utf-8")
    rd_ev99 = P.read_provenance_ledger(p_m2)
    assert rd_ev99["corrupted"] is True and "non-contiguous event_id" in str(rd_ev99.get("error") or "")
    p_auto = tmp_path / "m2_auto"
    srt = _minimal_srt(tmp_path / "m2.srt")
    PD.auto_step(p_auto, srt=srt, director=True)
    led_auto = P.read_provenance_ledger(p_auto)
    assert led_auto["ok"] is True
    assert all(ev["mode"] == "auto" for ev in led_auto["events"])

    # M03: duplicate scene_turn, nominal "hands" internal prose rejected, visible "tears the receipt" accepted
    bible_dr = _minimal_bible(extra_rules={"scene_drama_contract_v1": True}, scene_drama={
        "SC01": {
            "objective": "Hold the receipt", "obstacle": "Owen demands it",
            "audience_before": "Audience thinks Mara will comply.", "audience_after": "Audience sees Mara refuse.",
        }
    })
    beats_dup_and_hands = [
        {"beat_id": "B1", "scene_id": "SC01", "scene_turn": True, "action_summary": "Mara feels guilty, her hands heavy in her lap."},
        {"beat_id": "B2", "scene_id": "SC01", "scene_turn": True, "action_summary": "Mara silently realizes she cannot win."},
    ]
    dr_codes = {f["code"] for f in DP.validate_scene_drama_contract(beats_dup_and_hands, bible_dr)}
    assert "SCENE_TURN_DUPLICATE" in dr_codes
    assert "SCENE_PERCEPTIBLE_ACTION_INVISIBLE" in dr_codes

    beats_tear = [
        {"beat_id": "B1", "scene_id": "SC01", "scene_turn": True, "action_summary": "Mara tears the receipt in half."},
    ]
    assert DP.validate_scene_drama_contract(beats_tear, bible_dr) == []


# ==============================================================================
# Astra P1 R2 Counterexample Regression Suite (R2-H01..H07, R2-M01..M03)
# ==============================================================================


def test_astra_r2_h01_to_h04_and_m01_to_m03_counterexamples(lane_autopilot, tmp_path: Path, capsys):
    AP = lane_autopilot
    def _mk_verified(name: str, bible: dict, shots: list[dict], *, beats: list[dict] | None = None, checks_ver: str | None = None) -> tuple[Path, str]:
        p = tmp_path / name
        (p / "preprod" / "review").mkdir(parents=True)
        (p / "preprod" / "answers").mkdir(parents=True)
        (p / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
        (p / "beats.json").write_text(json.dumps(beats if beats is not None else []), encoding="utf-8")
        mp = p / "shots_manifest.json"
        mp.write_text(json.dumps({"shots": shots}), encoding="utf-8")
        msha = _sha256_file(mp)
        lt, ah = [], {}
        for lens in ("continuity", "story_flow", "generability"):
            ap = p / "preprod" / "answers" / f"review_{lens}_CH01.json"
            ap.write_text(json.dumps({"lens": lens, "chapter_id": "CH01", "findings": []}), encoding="utf-8")
            lt.append({"lens": lens, "chapter_id": "CH01", "answer": str(ap)})
            ah[ap.name] = _sha256_file(ap)
        stp = p / "preprod" / "review" / "review_state.json"
        stp.write_text(json.dumps({"chapters": ["CH01"], "lens_tasks": lt}), encoding="utf-8")
        (p / RV.REPORT_FILE).write_text(json.dumps({
            "schema_version": "preprod/1",
            "checks_version": checks_ver if checks_ver is not None else RV._checks_version(bible),
            "exit_code": 0,
            "keyframes_blocked": False,
            "lenses_verified": True,
            "summary": {"hard_open": 0, "warn": 0},
            "findings": [],
            "reviewed_hashes": {
                "beats_sha256": _sha256_file(p / "beats.json"),
                "bible_sha256": _sha256_file(p / "story_bible.json"),
                "manifest_sha256": msha,
                "review_state_sha256": _sha256_file(stp),
                "answers_sha256": ah,
            },
        }), encoding="utf-8")
        return p, msha

    sh_7s = [{"shot_id": "S1", "chapter_id": "CH01", "duration_s": 10.0, "target_trim_duration_s": 7.0}]

    # R2-H01.1: UTF-8 BOM preprod/manifest.json with target_minutes=5 -> BOTH RV and AP BLOCK!
    p_bom, _ = _mk_verified("r2_h01_bom", _minimal_bible(), sh_7s)
    (p_bom / "preprod" / "manifest.json").write_bytes(b"\xef\xbb\xbf" + json.dumps({"target_minutes": 5.0}).encode("utf-8"))
    assert bool(RV.keyframes_block(p_bom)) is True
    assert bool(AP.keyframes_block(p_bom)) is True

    # R2-H01.2: NO authored target + malformed ANIMATIC/animatic_report.json -> BOTH RV and AP BLOCK!
    p_notgt, _ = _mk_verified("r2_h01_notgt", _minimal_bible(), sh_7s)
    (p_notgt / "ANIMATIC").mkdir()
    (p_notgt / "ANIMATIC" / "animatic_report.json").write_text("{corrupt", encoding="utf-8")
    assert "ANIMATIC_REPORT_UNREADABLE" in RV.keyframes_block(p_notgt)
    assert "ANIMATIC_REPORT_UNREADABLE" in AP.keyframes_block(p_notgt)

    # R2-H02.1: route-init --target-minutes 5 --write persists target across subsequent reads & BOTH gates!
    p_ri, _ = _mk_verified("r2_h02_ri", _minimal_bible(), sh_7s)
    assert RV.keyframes_block(p_ri) == "" and AP.keyframes_block(p_ri) == ""
    assert cli.main(["route-init", str(p_ri), "--target-minutes", "5", "--write"]) == 0
    capsys.readouterr()
    re_plan = EP.build_route_plan(p_ri)
    assert re_plan["target"]["target_s"] == 300.0
    assert re_plan["profile"]["gates"]["runtime_budget"]["status"] == "FAIL"
    assert re_plan["next_step"]["stage"] == "runtime_decision"
    assert EP.build_effective_profile(p_ri)["gates"]["runtime_budget"]["status"] == "FAIL"
    assert bool(RV.keyframes_block(p_ri)) is True
    assert bool(AP.keyframes_block(p_ri)) is True

    # R2-H02.2: Deleting ANIMATIC/animatic_report.json while runtime_decision.json still references animatic_report_sha256 -> DECISION_STALE on BOTH gates!
    p_drop, msha_drop = _mk_verified("r2_h02_drop_anim", _minimal_bible(extra_rules={"target_runtime_s": 10.0}), sh_7s)
    (p_drop / "ANIMATIC").mkdir()
    ap_drop = p_drop / "ANIMATIC" / "animatic_report.json"
    ap_drop.write_text(json.dumps({"duration_s": 14.0}), encoding="utf-8")
    anim_sha_drop = _sha256_file(ap_drop)
    (p_drop / P.RUNTIME_DECISION_NAME).write_text(json.dumps({
        "manifest_sha256": msha_drop,
        "target_s": 10.0,
        "animatic_report_sha256": anim_sha_drop,
        "decision": "accept_shortfall",
        "decided_by": "owner",
        "reason": "Previously recorded against 14s animatic report.",
    }), encoding="utf-8")
    ap_drop.unlink()
    assert "DECISION_STALE" in RV.keyframes_block(p_drop)
    assert "DECISION_STALE" in AP.keyframes_block(p_drop)

    # R2-H03: review_s1_v1+gap_g7_v1 legacy bible (no P1 flags) preserves exact P0 behavior (0 unexpected P1 HARD),
    # while enabling model_first_preprod_v1/sequence_continuity_v1/cinema_staging_v2 raises HARD AND invalidates P0 checks_version!
    bible_s1_only = {
        "project_title": "S1 Legacy",
        "film_title": "S1 Legacy",
        "world_rules": {"review_s1_v1": True, "gap_g7_v1": True},
        "characters": [{"id": "CHAR_MARA", "name": "Mara Vance", "look_verbatim": "42yo woman.", "anchor_image": "m.png"}],
        "locations": [
            {"id": "LOC_OFFICE", "name": "Office", "look_verbatim": "Desk office."},
            {"id": "LOC_HALL", "name": "Hall", "look_verbatim": "Marble hall."},
        ],
    }
    jump_beats = [
        {"beat_id": "B1", "chapter_id": "CH01", "scene_id": "SC01", "location": "LOC_OFFICE", "characters_present": ["CHAR_MARA"], "framing": "Medium Shot", "action_summary": "Mara sets the ledger down.", "opening_state": "Mara at desk."},
        {"beat_id": "B2", "chapter_id": "CH01", "scene_id": "SC02", "location": "LOC_HALL", "characters_present": ["CHAR_MARA"], "framing": "Medium Wide Shot", "action_summary": "Mara stands by the tall windows.", "opening_state": "Mara in hall."},
    ]
    comp_s1 = ScreenplayCompiler.compile_shots(bible_s1_only, jump_beats, audio_mode="native_drama", strict_bible=True)
    cc_s1 = RV.code_checks(jump_beats, bible_s1_only, comp_s1)
    assert not any(r["class"] == "CROSS_SCENE_LOCATION_JUMP" for r in cc_s1)
    assert RV._checks_version(bible_s1_only) == "preprod-review/4+gap-g7/1"
    for p1_flag in ("model_first_preprod_v1", "sequence_continuity_v1", "cinema_staging_v2"):
        bible_p1f = {**bible_s1_only, "world_rules": {**bible_s1_only["world_rules"], p1_flag: True}}
        assert "+p1-causality/1" in RV._checks_version(bible_p1f)
        cc_p1f = RV.code_checks(jump_beats, bible_p1f, comp_s1)
        assert any(r["class"] == "CROSS_SCENE_LOCATION_JUMP" and r["severity"] == "HARD" for r in cc_p1f), p1_flag
        p_ver, _ = _mk_verified(f"r2_h03_{p1_flag}", bible_p1f, comp_s1["shots"], beats=jump_beats, checks_ver="preprod-review/4+gap-g7/1")
        assert RV.keyframes_block(p_ver) != "" and AP.keyframes_block(p_ver) == RV.keyframes_block(p_ver)

    # R2-H04.1: Compiled shots reordered B2 -> B1 while beats.json stays B1 -> B2 -> code_checks() fires CAUSAL_PRECONDITION_BROKEN (HARD)!
    bible_h4 = _minimal_bible()
    beats_h4 = [
        {"beat_id": "B1", "chapter_id": "CH01", "scene_id": "SC01", "location": "LOC_OFFICE", "characters_present": ["CHAR_MARA"], "framing": "Medium Shot", "action_summary": "Mara opens the ledger.", "opening_state": "Mara at desk."},
        {"beat_id": "B2", "chapter_id": "CH01", "scene_id": "SC01", "location": "LOC_OFFICE", "characters_present": ["CHAR_MARA"], "framing": "Medium Close-Up", "action_summary": "Mara signs the receipt.", "opening_state": "Ledger open.", "requires_beat_id": "B1"},
    ]
    comp_h4 = ScreenplayCompiler.compile_shots(bible_h4, beats_h4, audio_mode="native_drama", strict_bible=True)
    reord_man = {"shots": [comp_h4["shots"][1], comp_h4["shots"][0]]}
    cc_reord = RV.code_checks(beats_h4, bible_h4, reord_man)
    assert any(r["class"] == "CAUSAL_PRECONDITION_BROKEN" and r["severity"] == "HARD" for r in cc_reord)

    # R2-H04.2: Namespace separation: requires_shot_id="S2" MUST NOT be satisfied by a different shot whose beat_id=="S2"!
    ns_breaks = SEQ.detect_causal_precondition_breaks([
        {"shot_id": "S_OTHER", "beat_id": "S2"},
        {"shot_id": "S3", "beat_id": "B3", "requires_shot_id": "S2"},
    ])
    assert any("CAUSAL_PRECONDITION_DROPPED" in x["issue"] for x in ns_breaks), ns_breaks

    # R2-M01: Punctuation/filler transition motivations MUST STILL FAIL!
    prev_m1 = {"shot_id": "S1", "scene_id": "SC01", "location": "LOC_OFFICE", "characters_present": ["CHAR_MARA"], "framing": "Medium Shot"}
    for bogus_m1 in ("hard cut!", "hard-cut", "no reason", "blah blah", "hard cut to"):
        curr_m1 = {"shot_id": "S2", "scene_id": "SC02", "location": "LOC_HALL", "characters_present": ["CHAR_MARA"], "framing": "Medium Shot", "transition_motivation": bogus_m1}
        assert any("SEQ_CROSS_SCENE_UNMOTIVATED_JUMP" in x for x in SEQ.detect_pair_transition_issues(prev_m1, curr_m1)), bogus_m1

    # R2-M02: Tampering ANY provenance ledger summary field flags corrupted=True and refuses append!
    p_m2 = tmp_path / "r2_m02_prov"
    P.record_provenance_event(p_m2, stage="prepare", mode="cli", author="owner")
    lp2 = p_m2 / "preprod" / P.PROVENANCE_LEDGER_NAME
    orig_led = json.loads(lp2.read_text(encoding="utf-8"))
    for field, bad_val in (
        ("authors_seen", ["spoofed"]),
        ("latest_manifest_sha256", "a" * 64),
        ("decision_count", 12345),
        ("resumed_count", -1),
        ("last_event", {**orig_led["summary"]["last_event"], "event_id": 99}),
    ):
        tamp = copy.deepcopy(orig_led)
        tamp["summary"][field] = bad_val
        lp2.write_text(json.dumps(tamp), encoding="utf-8")
        assert P.read_provenance_ledger(p_m2)["corrupted"] is True, field
        with pytest.raises(ValueError, match="corrupted provenance ledger"):
            P.record_provenance_event(p_m2, stage="append_attempt")
    lp2.write_text(json.dumps(orig_led), encoding="utf-8")
    assert P.read_provenance_ledger(p_m2)["ok"] is True

    # R2-M03: Nominal noun scrubbing ("the tears", "the locks", "her hand") & trivial turn="x" rejected!
    bible_m3 = _minimal_bible(extra_rules={"scene_drama_contract_v1": True}, scene_drama={
        "SC01": {
            "objective": "Hold the receipt", "obstacle": "Owen demands it", "turn": "x",
            "audience_before": "Audience thinks Mara will comply.", "audience_after": "Audience sees Mara refuse.",
        }
    })
    for bad_action in (
        "Mara silently remembers the tears of her mother.",
        "Mara thinks of the locks on the door.",
        "Mara feels guilty, her hand heavy in her lap.",
    ):
        iss_m3 = DP.validate_scene_drama_contract([{"beat_id": "B1", "scene_id": "SC01", "action_summary": bad_action}], bible_m3)
        codes_m3 = {f["code"] for f in iss_m3}
        assert "SCENE_PERCEPTIBLE_ACTION_INVISIBLE" in codes_m3, bad_action
        assert "SCENE_TURN_MISSING" in codes_m3


def test_astra_r2_h05_to_h07_delivery_story_fact_and_edl_counterexamples(tmp_path: Path, capsys):
    # R2-H05: Omitting poster_png from delivery_manifest.json (with or without its digest) MUST FAIL delivery_release!
    proj, master_mp4, m_sha = _setup_deliver_project(tmp_path / "h05", model_first=True)
    srt_p = proj / "MASTER_OUTPUT" / "final_master_1080p.srt"
    srt_p.write_text("1\n00:00:00,000 --> 00:00:04,000\nThe deadline is midnight.\n", encoding="utf-8")
    srt_sha = _sha256_file(srt_p)
    rights, att = _valid_attestation(m_sha, "MASTER_OUTPUT/final_master_1080p.srt", srt_sha)
    (proj / DeliveryPackager.RIGHTS_LEDGER_NAME).write_text(json.dumps(rights), encoding="utf-8")
    (proj / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps(att), encoding="utf-8")
    sfa_p = proj / "MASTER_OUTPUT" / "story_fact_audit.json"
    ml_sha_file2 = _sha256_file(proj / "MASTER_OUTPUT" / "master_lock.json")
    valid_sfa = {
        "verification_status": "PASS", "missing_high": 0, "asr_unverified_shots": [],
        "unreadable": [], "unreadable_high": 0, "gate_errors": {}, "gate_ok": True,
        "plan_only": False, "master_mp4": master_mp4.name, "master_sha256": m_sha,
        "master_lock_sha256": ml_sha_file2,
    }
    sfa_p.write_text(json.dumps(valid_sfa), encoding="utf-8")
    fake_kit = _materialize_fake_kit(proj / "MASTER_OUTPUT" / "DELIVERY_KIT")
    with (
        patch.object(MasterAssembler, "_probe_duration", return_value=5.0),
        patch.object(DeliveryPackager, "build_delivery_kit", return_value=dict(fake_kit)),
    ):
        assert cli.main(["deliver", str(proj), "--strict-release"]) == 0
        out_d = json.loads(capsys.readouterr().out)
        man_p = Path(out_d["delivery_manifest"])
        man_orig = json.loads(man_p.read_text(encoding="utf-8"))
        assert EP.build_effective_profile(proj)["gates"]["delivery_release"]["status"] == "PASS"

        # Strip artifacts.poster_png while keeping digest -> FAIL
        m_strip1 = copy.deepcopy(man_orig)
        m_strip1["artifacts"].pop("poster_png", None)
        man_p.write_text(json.dumps(m_strip1), encoding="utf-8")
        assert EP.build_effective_profile(proj)["gates"]["delivery_release"]["status"] == "FAIL"

        # Strip BOTH path and digest for poster_png -> FAIL
        m_strip2 = copy.deepcopy(m_strip1)
        m_strip2["artifacts_sha256"].pop("poster_png", None)
        man_p.write_text(json.dumps(m_strip2), encoding="utf-8")
        assert EP.build_effective_profile(proj)["gates"]["delivery_release"]["status"] == "FAIL"
        man_p.write_text(json.dumps(man_orig), encoding="utf-8")

        # R2-H06.1: Real _master_story_fact_gate() with 0.1s unreadable card persists FAIL -> deliver --strict-release REFUSES!
        p_card = tmp_path / "h06_card"
        p_card.mkdir()
        (p_card / "MASTER_OUTPUT").mkdir()
        c_mp4 = p_card / "MASTER_OUTPUT" / "final_master_1080p.mp4"
        c_mp4.write_bytes(b"card-master-bytes")
        c_sha = _sha256_file(c_mp4)
        src_f = p_card / "source_original.fountain"
        src_f.write_text("INT. OFFICE - NIGHT\n\nMARA\nThe deadline is midnight.\n", encoding="utf-8")
        c_bible = _minimal_bible(extra_rules={"model_first_preprod_v1": True})
        c_bible["source_script_path"] = str(src_f)
        (p_card / "story_bible.json").write_text(json.dumps(c_bible), encoding="utf-8")
        c_shot = {"shot_id": "SHOT_001_CH01", "beat_id": "B1", "scene_id": "SC01", "duration_s": 5.0, "target_trim_duration_s": 5.0, "audio_mode": "SILENT"}
        (p_card / "shots_manifest.json").write_text(json.dumps({"shots": [c_shot]}), encoding="utf-8")
        (p_card / "verified_clips").mkdir()
        c_clip = p_card / "verified_clips" / "SHOT_001_CH01.mp4"
        c_clip.write_bytes(b"c1")
        c_clip_sha = _sha256_file(c_clip)
        c_fp = cli._render_fingerprint(cli.resolve_eval_shot(c_shot, p_card), False)
        (p_card / "qc_audit_report.json").write_text(json.dumps({
            "passed_clips": {"SHOT_001_CH01": str(c_clip)},
            "render_fingerprints": {"SHOT_001_CH01": c_fp},
            "per_shot_qc": {"SHOT_001_CH01": {"verdict": "PASS", "sha256": c_clip_sha, "fingerprint": c_fp}},
        }), encoding="utf-8")
        c_lock = {
            "schema": 1, "master_mp4": c_mp4.name, "master_abs": str(c_mp4.resolve()),
            "size_bytes": c_mp4.stat().st_size, "sha256": c_sha, "loudness_ok": True, "stem_ok": True, "duration_s": 5.0,
            "super_log": [{"shot_id": "SHOT_001_CH01", "kind": "card", "text": "The deadline is midnight.", "t0_s": 0.0, "t1_s": 0.1}],
            "shot_timeline": [{
                "shot_id": "SHOT_001_CH01", "start_s": 0.0, "end_s": 5.0, "duration_s": 5.0,
                "trim_in_s": 0.0, "trim_out_s": 5.0, "speed_factor": 1.0, "clip_sha256": c_clip_sha,
            }],
        }
        (p_card / "MASTER_OUTPUT" / "master_lock.json").write_text(json.dumps(c_lock), encoding="utf-8")
        c_edl_entries = [{
            "order": 1, "shot_id": "SHOT_001_CH01", "scene_id": "SC01", "location": "",
            "clip_name": "SHOT_001_CH01.mp4", "clip_sha256": c_clip_sha,
            "trim_in_s": 0.0, "trim_out_s": 5.0, "target_trim_duration_s": 5.0, "speed_factor": 1.0,
        }]
        c_edl_canon = json.dumps(c_edl_entries, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        (p_card / "MASTER_OUTPUT" / EDL.EDL_LOCK_NAME).write_text(json.dumps({
            "schema_version": EDL.EDL_SCHEMA_VERSION, "shot_count": 1,
            "edl_sha256": hashlib.sha256(c_edl_canon.encode("utf-8")).hexdigest(), "entries": c_edl_entries,
        }), encoding="utf-8")
        g_card = cli._master_story_fact_gate(p_card, c_bible, c_mp4)
        assert g_card["ok"] is False and len(g_card.get("unreadable") or []) >= 1
        sfa_written = json.loads((p_card / "MASTER_OUTPUT" / "story_fact_audit.json").read_text(encoding="utf-8"))
        assert sfa_written["gate_ok"] is False and sfa_written["verification_status"] == "FAIL"
        assert sfa_written["master_sha256"] == c_sha and len(sfa_written["unreadable"]) >= 1
        c_rights, c_att = _valid_attestation(c_sha, "MASTER_OUTPUT/final_master_1080p.srt", srt_sha)
        (p_card / "MASTER_OUTPUT" / "final_master_1080p.srt").write_text(srt_p.read_text(encoding="utf-8"), encoding="utf-8")
        (p_card / DeliveryPackager.RIGHTS_LEDGER_NAME).write_text(json.dumps(c_rights), encoding="utf-8")
        (p_card / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps(c_att), encoding="utf-8")
        assert cli.main(["deliver", str(p_card), "--strict-release"]) == 2
        out_card = capsys.readouterr().out
        assert "story_fact_audit" in out_card and "unreadable" in out_card, out_card

        # R2-H06.2: Missing missing_high, missing_high=-1, plan-only/other-film report, and no_subtitles_reason=True ALL REFUSED!
        for bad_sfa in (
            {k: v for k, v in valid_sfa.items() if k != "missing_high"},
            {**valid_sfa, "missing_high": -1},
            {"advisory": True, "verification_status": "PASS", "missing_high": 0, "facts_total": 13},
            {**valid_sfa, "master_sha256": "d" * 64},
        ):
            sfa_p.write_text(json.dumps(bad_sfa), encoding="utf-8")
            assert cli.main(["deliver", str(proj), "--strict-release"]) == 2, bad_sfa
            assert "story_fact_audit" in capsys.readouterr().out, bad_sfa
        sfa_p.write_text(json.dumps(valid_sfa), encoding="utf-8")

        bad_nsr_att = {**att, "subtitles": {"burned_in_languages": [], "no_subtitles_reason": True}}
        (proj / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps(bad_nsr_att), encoding="utf-8")
        assert cli.main(["deliver", str(proj), "--strict-release"]) == 2
        assert "no_subtitles_reason" in capsys.readouterr().out
        (proj / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps(att), encoding="utf-8")

        # R2-H07.1: Missing or nonexistent normalized_clips_dir with fake opening_title_slate FAILS edl_lock AND effective_profile!
        ml_p = proj / "MASTER_OUTPUT" / "master_lock.json"
        ml_base = json.loads(ml_p.read_text(encoding="utf-8"))
        row_ot = {**ml_base["shot_timeline"][0], "start_s": 2.5, "end_s": 5.0, "duration_s": 2.5, "trim_out_s": 2.5}
        for bad_ncd, exp_reason in (
            (None, "OPENING_TITLE_SLATE_UNVERIFIED"),
            (str(proj / "MASTER_OUTPUT" / "_build_missing" / "normalized_clips"), "OPENING_TITLE_SLATE_UNVERIFIED"),
            (str(tmp_path / "does_not_exist_ncd"), "OPENING_TITLE_SLATE_UNTRUSTED_DIR"),
        ):
            lock_ot = {
                **ml_base,
                "opening_title_s": 2.5,
                "opening_title_slate": {"filename": "00_opening_title.mp4", "duration_s": 2.5, "sha256": "a" * 64},
                "shot_timeline": [row_ot],
            }
            if bad_ncd is not None:
                lock_ot["normalized_clips_dir"] = bad_ncd
            else:
                lock_ot.pop("normalized_clips_dir", None)
            res_ot = EDL.validate_master_timeline_schema(lock_ot)
            assert res_ot["ok"] is False
            assert any(m.get("reason") == exp_reason for m in res_ot.get("mismatches") or []), (bad_ncd, res_ot)
            ml_p.write_text(json.dumps(lock_ot), encoding="utf-8")
            assert EP.build_effective_profile(proj)["gates"]["master_lock"]["status"] == "FAIL"
            assert cli.main(["deliver", str(proj), "--strict-release"]) == 2
            capsys.readouterr()

        # R2-H07.2: Impossible 5s master with shot at 10..15s -> deliver --strict-release REFUSES (exit 2)!
        lock_impossible = {
            **ml_base,
            "duration_s": 5.0,
            "shot_timeline": [{**ml_base["shot_timeline"][0], "start_s": 10.0, "end_s": 15.0, "duration_s": 5.0, "trim_out_s": 5.0}],
        }
        ml_p.write_text(json.dumps(lock_impossible), encoding="utf-8")
        assert cli.main(["deliver", str(proj), "--strict-release"]) == 2
        capsys.readouterr()


# ==============================================================================
# Astra P1 R3 Probe Counterexample Regression Suite (R3-01..R3-09)
# ==============================================================================


def test_astra_r3_probe_counterexamples(lane_autopilot, tmp_path: Path, capsys):
    AP = lane_autopilot
    def _mk_ver(name: str, bible: dict, shots: list, *, beats: list | None = None, checks_ver: str | None = None, bible_bom: bool = False) -> Path:
        p = tmp_path / name
        (p / "preprod" / "review").mkdir(parents=True)
        (p / "preprod" / "answers").mkdir(parents=True)
        bp = p / "story_bible.json"
        bp.write_text(json.dumps(bible), encoding="utf-8-sig" if bible_bom else "utf-8")
        (p / "beats.json").write_text(json.dumps(beats if beats is not None else []), encoding="utf-8")
        mp = p / "shots_manifest.json"
        mp.write_text(json.dumps({"shots": shots}), encoding="utf-8")
        lt, ah = [], {}
        for lens in ("continuity", "story_flow", "generability"):
            ap = p / "preprod" / "answers" / f"review_{lens}_CH01.json"
            ap.write_text(json.dumps({"lens": lens, "chapter_id": "CH01", "findings": []}), encoding="utf-8")
            lt.append({"lens": lens, "chapter_id": "CH01", "answer": str(ap)})
            ah[ap.name] = _sha256_file(ap)
        stp = p / "preprod" / "review" / "review_state.json"
        stp.write_text(json.dumps({"chapters": ["CH01"], "lens_tasks": lt}), encoding="utf-8")
        (p / RV.REPORT_FILE).write_text(json.dumps({
            "schema_version": "preprod/1",
            "checks_version": checks_ver if checks_ver is not None else RV._checks_version(bible),
            "exit_code": 0, "keyframes_blocked": False, "lenses_verified": True,
            "summary": {"hard_open": 0, "warn": 0}, "findings": [],
            "reviewed_hashes": {
                "beats_sha256": _sha256_file(p / "beats.json"),
                "bible_sha256": _sha256_file(bp),
                "manifest_sha256": _sha256_file(mp),
                "review_state_sha256": _sha256_file(stp),
                "answers_sha256": ah,
            },
        }), encoding="utf-8")
        return p

    sh_7s = [{"shot_id": "S1", "chapter_id": "CH01", "duration_s": 10.0, "target_trim_duration_s": 7.0}]

    # R3-01: UTF-8 BOM story_bible.json MUST NOT bypass P0 checks_version rejection on RV or AP!
    bb_p1 = _minimal_bible(extra_rules={"review_s1_v1": True, "gap_g7_v1": True, "scene_drama_contract_v1": True})
    p_bom_bb = _mk_ver("r3_01_bom", bb_p1, sh_7s, checks_ver="preprod-review/4+gap-g7/1", bible_bom=True)
    assert "mismatched checks_version" in RV.keyframes_block(p_bom_bb)
    assert AP.keyframes_block(p_bom_bb) == RV.keyframes_block(p_bom_bb)

    # R3-02: Legacy review_s1_v1+gap_g7_v1 with shot_role='establishing' / 'v3_arrival_tilt_feet_to_hand' stays 0 P1 HARD!
    bb_s1 = {
        "project_title": "S1", "film_title": "S1",
        "world_rules": {"review_s1_v1": True, "gap_g7_v1": True},
        "characters": [{"id": "CHAR_MARA", "name": "Mara Vance", "look_verbatim": "42yo woman.", "anchor_image": "m.png"}],
        "locations": [{"id": "LOC_OFFICE", "name": "Office", "look_verbatim": "Office."}, {"id": "LOC_HALL", "name": "Hall", "look_verbatim": "Hall."}],
    }
    for delta in ({"framing": "Medium Shot", "shot_role": "establishing"}, {"framing": "Medium Shot", "continuity_role": "v3_arrival_tilt_feet_to_hand"}):
        b_leg = [
            {"beat_id": "B1", "chapter_id": "CH01", "scene_id": "SC01", "location": "LOC_OFFICE", "characters_present": ["CHAR_MARA"], "framing": "Medium Shot", "action_summary": "Mara sets ledger down.", "opening_state": "At desk."},
            {"beat_id": "B2", "chapter_id": "CH01", "scene_id": "SC02", "location": "LOC_HALL", "characters_present": ["CHAR_MARA"], "action_summary": "Mara stands by the tall windows.", "opening_state": "In hall.", **delta},
        ]
        m_leg = ScreenplayCompiler.compile_shots(bb_s1, b_leg, audio_mode="native_drama", strict_bible=True)
        assert not any(r["class"] == "CROSS_SCENE_LOCATION_JUMP" for r in RV.code_checks(b_leg, bb_s1, m_leg)), delta

    # R3-03: Reordering manifest shots AND stripping causal keys from manifest MUST STILL fire CAUSAL_PRECONDITION_BROKEN!
    bb_c = _minimal_bible()
    b_c = [
        {"beat_id": "B1", "chapter_id": "CH01", "scene_id": "SC01", "location": "LOC_OFFICE", "characters_present": ["CHAR_MARA"], "framing": "Medium Shot", "action_summary": "Mara opens ledger.", "opening_state": "At desk."},
        {"beat_id": "B2", "chapter_id": "CH01", "scene_id": "SC01", "location": "LOC_OFFICE", "characters_present": ["CHAR_MARA"], "framing": "Medium Close-Up", "action_summary": "Mara signs ledger.", "opening_state": "Open.", "requires_beat_id": "B1"},
    ]
    m_c = ScreenplayCompiler.compile_shots(bb_c, b_c, audio_mode="native_drama", strict_bible=True)
    m_c["shots"].reverse()
    for s in m_c["shots"]:
        s.pop("requires_beat_id", None)
    assert any(r["class"] == "CAUSAL_PRECONDITION_BROKEN" and r["severity"] == "HARD" for r in RV.code_checks(b_c, bb_c, m_c))

    # R3-04: Exact centisecond summation parity on [1.26, 1.81, 1.69, 4.19] (895cs -> 8.9s on BOTH RV & AP!) + None-shot safety!
    sh_fp = [{"shot_id": f"S{i}", "chapter_id": "CH01", "duration_s": 10.0, "target_trim_duration_s": v} for i, v in enumerate((1.26, 1.81, 1.69, 4.19))]
    p_fp = _mk_ver("r3_04_fp", _minimal_bible(extra_rules={"target_runtime_s": 10.0}), sh_fp)
    rv_fp, ap_fp = RV.keyframes_block(p_fp), AP.keyframes_block(p_fp)
    assert "kept=8.9s" in rv_fp and "kept=8.9s" in ap_fp
    p_none = _mk_ver("r3_04_none", _minimal_bible(extra_rules={"target_runtime_s": 300.0}), [None])
    assert "MANIFEST_SHOTS_INVALID" in RV.keyframes_block(p_none)
    assert "MANIFEST_SHOTS_INVALID" in AP.keyframes_block(p_none)

    # R3-05: route-init priority over preprod/manifest.json, corrupt route_init fail-closed, non-str decided_by/reason,
    # and restage_script / orphaned animatic_report_sha256 when kept==target!
    p_pri = _mk_ver("r3_05_pri", _minimal_bible(), sh_7s)
    (p_pri / "preprod" / "manifest.json").write_text(json.dumps({"target_minutes": 7.0 / 60.0}), encoding="utf-8")
    assert cli.main(["route-init", str(p_pri), "--target-minutes", "5", "--write"]) == 0
    capsys.readouterr()
    assert EP.build_route_plan(p_pri)["target"]["target_s"] == 300.0
    assert bool(RV.keyframes_block(p_pri)) and bool(AP.keyframes_block(p_pri))
    (p_pri / "route_init.json").write_text("{", encoding="utf-8")
    assert "ROUTE_INIT_UNREADABLE" in RV.keyframes_block(p_pri)
    assert "ROUTE_INIT_UNREADABLE" in AP.keyframes_block(p_pri)

    p_nt = _mk_ver("r3_05_nt", _minimal_bible(extra_rules={"target_runtime_s": 10.0}), sh_7s)
    (p_nt / P.RUNTIME_DECISION_NAME).write_text(json.dumps({
        "manifest_sha256": _sha256_file(p_nt / "shots_manifest.json"), "target_s": 10.0,
        "decision": "accept_shortfall", "decided_by": True, "reason": 1234567890,
    }), encoding="utf-8")
    assert "INVALID_DECISION" in RV.keyframes_block(p_nt)
    assert "INVALID_DECISION" in AP.keyframes_block(p_nt)

    # R3-M05: split restage_script (with no animatic digest) vs orphaned animatic_report_sha256!
    p_rs_only = _mk_ver("r3_05_rs_only", _minimal_bible(extra_rules={"target_runtime_s": 7.0}), sh_7s)
    (p_rs_only / P.RUNTIME_DECISION_NAME).write_text(json.dumps({
        "manifest_sha256": _sha256_file(p_rs_only / "shots_manifest.json"), "target_s": 7.0,
        "decision": "restage_script", "decided_by": "director", "reason": "Must restage script pacing.",
    }), encoding="utf-8")
    assert "RESTAGE_REQUIRED" in RV.keyframes_block(p_rs_only)
    assert "RESTAGE_REQUIRED" in AP.keyframes_block(p_rs_only)

    p_rs = _mk_ver("r3_05_rs_orphan", _minimal_bible(extra_rules={"target_runtime_s": 7.0}), sh_7s)
    (p_rs / "ANIMATIC").mkdir()
    a_rs = p_rs / "ANIMATIC" / "animatic_report.json"
    a_rs.write_text(json.dumps({"duration_s": 14.0}), encoding="utf-8")
    (p_rs / P.RUNTIME_DECISION_NAME).write_text(json.dumps({
        "manifest_sha256": _sha256_file(p_rs / "shots_manifest.json"), "target_s": 7.0,
        "animatic_report_sha256": _sha256_file(a_rs), "decision": "accept_shortfall",
        "decided_by": "director", "reason": "Previously approved against 14s animatic.",
    }), encoding="utf-8")
    a_rs.unlink()
    assert "DECISION_STALE" in RV.keyframes_block(p_rs)
    assert "DECISION_STALE" in AP.keyframes_block(p_rs)

    # R3-06: Artifact aliasing, blank/empty SRT, contradicting facts, NaN/out-of-bounds card, stale master_lock_sha256, corrupt/forged edl_lock!
    proj, master_mp4, m_sha = _setup_deliver_project(tmp_path / "r3_06", model_first=True)
    ml_p = proj / "MASTER_OUTPUT" / "master_lock.json"
    srt_p = proj / "MASTER_OUTPUT" / "final_master_1080p.srt"
    srt_p.write_text("1\n00:00:00,000 --> 00:00:04,000\nThe deadline is midnight.\n", encoding="utf-8")
    srt_sha = _sha256_file(srt_p)
    rights, att = _valid_attestation(m_sha, "MASTER_OUTPUT/final_master_1080p.srt", srt_sha)
    (proj / DeliveryPackager.RIGHTS_LEDGER_NAME).write_text(json.dumps(rights), encoding="utf-8")
    (proj / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps(att), encoding="utf-8")
    sfa_p = proj / "MASTER_OUTPUT" / "story_fact_audit.json"
    valid_sfa = {
        "verification_status": "PASS", "missing_high": 0, "asr_unverified_shots": [],
        "unreadable": [], "unreadable_high": 0, "gate_errors": {}, "gate_ok": True,
        "plan_only": False, "master_mp4": master_mp4.name, "master_sha256": m_sha,
        "master_lock_sha256": _sha256_file(ml_p),
    }
    sfa_p.write_text(json.dumps(valid_sfa), encoding="utf-8")
    fake_kit = _materialize_fake_kit(proj / "MASTER_OUTPUT" / "DELIVERY_KIT")

    with patch.object(MasterAssembler, "_probe_duration", return_value=5.0):
        # Aliasing shorts_mp4 -> trailer_mp4 refused by cmd_deliver AND live manifest validator
        with patch.object(DeliveryPackager, "build_delivery_kit", return_value={**fake_kit, "shorts_mp4": fake_kit["trailer_mp4"]}):
            assert cli.main(["deliver", str(proj), "--strict-release"]) == 2
            capsys.readouterr()
        with patch.object(DeliveryPackager, "build_delivery_kit", return_value=dict(fake_kit)):
            assert cli.main(["deliver", str(proj), "--strict-release"]) == 0
            out_ok = json.loads(capsys.readouterr().out)
            man_p = Path(out_ok["delivery_manifest"])
            man_orig = json.loads(man_p.read_text(encoding="utf-8"))
            m_alias = copy.deepcopy(man_orig)
            m_alias["artifacts"]["shorts_mp4"] = m_alias["artifacts"]["trailer_mp4"]
            m_alias["artifacts_sha256"]["shorts_mp4"] = m_alias["artifacts_sha256"]["trailer_mp4"]
            man_p.write_text(json.dumps(m_alias), encoding="utf-8")
            assert EP.build_effective_profile(proj)["gates"]["delivery_release"]["status"] == "FAIL"
            man_p.write_text(json.dumps(man_orig), encoding="utf-8")

            # Blank srt_path & 0-byte SRT -> REFUSED
            (proj / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps({**att, "subtitles": {"burned_in_languages": [], "srt_path": "  "}}), encoding="utf-8")
            assert cli.main(["deliver", str(proj), "--strict-release"]) == 2
            capsys.readouterr()
            srt_p.write_bytes(b"")
            (proj / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps({**att, "subtitles": {**att["subtitles"], "srt_sha256": _sha256_file(srt_p)}}), encoding="utf-8")
            assert cli.main(["deliver", str(proj), "--strict-release"]) == 2
            capsys.readouterr()
            srt_p.write_text("1\n00:00:00,000 --> 00:00:04,000\nThe deadline is midnight.\n", encoding="utf-8")
            (proj / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps(att), encoding="utf-8")

            # Contradicting facts list -> REFUSED
            sfa_p.write_text(json.dumps({**valid_sfa, "facts": [{"status": "MISSING_CARRIER", "severity": "HIGH", "shot_id": "SHOT_001_CH01"}]}), encoding="utf-8")
            assert cli.main(["deliver", str(proj), "--strict-release"]) == 2
            capsys.readouterr()
            sfa_p.write_text(json.dumps(valid_sfa), encoding="utf-8")

            # Forged edl_lock.json self-hash -> FAIL edl_lock, FAIL delivery_release, REFUSED by deliver
            edl_p = proj / "MASTER_OUTPUT" / "edl_lock.json"
            edl_orig_txt = edl_p.read_text(encoding="utf-8")
            edl_p.write_text(json.dumps({"edl_sha256": "bogus", "entries": [{"shot_id": "SHOT_001_CH01"}]}), encoding="utf-8")
            g_edl = EP.build_effective_profile(proj)["gates"]
            assert g_edl["edl_lock"]["status"] in ("FAIL", "STALE") and g_edl["delivery_release"]["status"] == "FAIL"
            assert cli.main(["deliver", str(proj), "--strict-release"]) == 2
            capsys.readouterr()
            edl_p.write_text(edl_orig_txt, encoding="utf-8")

            # Mutating master_lock.json (super_log) invalidates stale story_fact_audit.json via master_lock_sha256
            ml_doc = json.loads(ml_p.read_text(encoding="utf-8"))
            ml_p.write_text(json.dumps({**ml_doc, "super_log": [{"shot_id": "SHOT_001_CH01", "kind": "card", "text": "x", "t0_s": 0, "t1_s": 0.1}]}), encoding="utf-8")
            assert cli.main(["deliver", str(proj), "--strict-release"]) == 2
            assert "story_fact_audit" in capsys.readouterr().out

    # Card NaN / out-of-master-bounds (10..14s, 4.9..9.9s on 5s master) ALL fail _master_story_fact_gate!
    p_c = tmp_path / "r3_06_card"
    (p_c / "MASTER_OUTPUT").mkdir(parents=True)
    cm = p_c / "MASTER_OUTPUT" / "final_master_1080p.mp4"
    cm.write_bytes(b"card-bytes")
    sf_c = p_c / "source_original.fountain"
    sf_c.write_text("INT. OFFICE - NIGHT\n\nMARA\nThe deadline is midnight.\n", encoding="utf-8")
    cb = _minimal_bible(extra_rules={"model_first_preprod_v1": True})
    cb["source_script_path"] = str(sf_c)
    (p_c / "story_bible.json").write_text(json.dumps(cb), encoding="utf-8")
    (p_c / "shots_manifest.json").write_text(json.dumps({"shots": [{"shot_id": "SHOT_001_CH01", "beat_id": "B1", "scene_id": "SC01", "duration_s": 5.0, "target_trim_duration_s": 5.0, "audio_mode": "SILENT"}]}), encoding="utf-8")
    for t0, t1 in ((0, "NaN"), (10.0, 14.0), (4.9, 9.9)):
        (p_c / "MASTER_OUTPUT" / "master_lock.json").write_text(json.dumps({
            "schema": 1, "master_mp4": cm.name, "sha256": _sha256_file(cm), "size_bytes": cm.stat().st_size,
            "loudness_ok": True, "stem_ok": True, "duration_s": 5.0,
            "super_log": [{"shot_id": "SHOT_001_CH01", "kind": "card", "text": "The deadline is midnight.", "t0_s": t0, "t1_s": t1}],
            "shot_timeline": [{"shot_id": "SHOT_001_CH01", "start_s": 0.0, "end_s": 5.0, "duration_s": 5.0, "trim_in_s": 0.0, "trim_out_s": 5.0, "speed_factor": 1.0, "clip_sha256": _sha256_bytes(b"x")}],
        }), encoding="utf-8")
        assert cli._master_story_fact_gate(p_c, cb, cm)["ok"] is False, (t0, t1)

    # R3-07: Provenance ledger rejects bool/schema/missing-null/empty-tampered & decisions=True without TypeError!
    p_l = tmp_path / "r3_07_led"
    P.record_provenance_event(p_l, stage="prepare", mode="cli", author="owner")
    lp = p_l / "preprod" / P.PROVENANCE_LEDGER_NAME
    base_l = json.loads(lp.read_text(encoding="utf-8"))
    for bad_led in (
        {**base_l, "schema_version": "forged/99"},
        {**base_l, "summary": {**base_l["summary"], "event_count": True}},
        {**base_l, "summary": {k: v for k, v in base_l["summary"].items() if k != "raw_source_sha256"}},
        {**base_l, "events": [{**base_l["events"][0], "decisions": True}]},
        {"schema_version": P.SCHEMA_VERSION, "events": [], "summary": {"authors_seen": ["spoof"]}},
    ):
        lp.write_text(json.dumps(bad_led), encoding="utf-8")
        assert P.read_provenance_ledger(p_l)["corrupted"] is True, bad_led

    # R3-08: Negated transition motivations rejected!
    prev_n = {"shot_id": "S1", "scene_id": "SC01", "location": "LOC_OFFICE", "characters_present": ["CHAR_MARA"], "framing": "Medium Shot"}
    for neg_m in ("There is no sound bridge", "There is no time jump", "Nobody enters the hallway", "nothing happens at night"):
        curr_n = {"shot_id": "S2", "scene_id": "SC02", "location": "LOC_HALL", "characters_present": ["CHAR_MARA"], "framing": "Medium Shot", "transition_motivation": neg_m}
        assert any("SEQ_CROSS_SCENE_UNMOTIVATED_JUMP" in x for x in SEQ.detect_pair_transition_issues(prev_n, curr_n)), neg_m

    # R3-09: Adjective-before-noun & negated/imagined actions rejected, concrete "tears the receipt" accepted!
    bb_dr = _minimal_bible(extra_rules={"scene_drama_contract_v1": True}, scene_drama={
        "SC01": {"objective": "Hold receipt", "obstacle": "Owen demands it", "audience_before": "Before.", "audience_after": "After."}
    })
    for inv in (
        "Mara remembers her cold hands.",
        "Mara remembers the rusty locks.",
        "Mara silently imagines she opens the door.",
        "Mara never opens the door.",
    ):
        codes = {f["code"] for f in DP.validate_scene_drama_contract([{"beat_id": "B1", "scene_id": "SC01", "scene_turn": True, "action_summary": inv}], bb_dr)}
        assert "SCENE_PERCEPTIBLE_ACTION_INVISIBLE" in codes, inv
    assert DP.validate_scene_drama_contract([{"beat_id": "B1", "scene_id": "SC01", "scene_turn": True, "action_summary": "Mara tears the receipt in half."}], bb_dr) == []


# ==============================================================================
# Astra P1 R3 Finding Closure Suite (R3-H01..H07, R3-M01..M04)
# ==============================================================================


def test_astra_r3_h01_to_h07_and_m01_to_m04_counterexamples(lane_autopilot, tmp_path: Path, capsys):
    AP = lane_autopilot
    def _mk_ver(
        name: str,
        bible: dict,
        shots: list,
        *,
        beats: list | None = None,
        chapters: tuple[str, ...] = ("CH01",),
        answer_bom: bool = False,
    ) -> Path:
        p = tmp_path / name
        (p / "preprod" / "review").mkdir(parents=True)
        (p / "preprod" / "answers").mkdir(parents=True)
        bp = p / "story_bible.json"
        bp.write_text(json.dumps(bible), encoding="utf-8")
        beats_list = beats if beats is not None else [{"beat_id": f"B_{c}", "chapter_id": c, "scene_id": "SC01"} for c in chapters]
        (p / "beats.json").write_text(json.dumps(beats_list), encoding="utf-8")
        mp = p / "shots_manifest.json"
        mp.write_text(json.dumps({"shots": shots}), encoding="utf-8")
        lt, ah = [], {}
        enc = "utf-8-sig" if answer_bom else "utf-8"
        for ch in chapters:
            for lens in ("continuity", "story_flow", "generability"):
                ap = p / "preprod" / "answers" / f"review_{lens}_{ch}.json"
                ap.write_text(json.dumps({"lens": lens, "chapter_id": ch, "findings": []}), encoding=enc)
                lt.append({"lens": lens, "chapter_id": ch, "answer": str(ap)})
                ah[ap.name] = _sha256_file(ap)
        stp = p / "preprod" / "review" / "review_state.json"
        stp.write_text(json.dumps({"chapters": list(chapters), "lens_tasks": lt}), encoding="utf-8")
        (p / RV.REPORT_FILE).write_text(json.dumps({
            "schema_version": "preprod/1",
            "checks_version": RV._checks_version(bible),
            "exit_code": 0, "keyframes_blocked": False, "lenses_verified": True,
            "summary": {"hard_open": 0, "warn": 0}, "findings": [],
            "reviewed_hashes": {
                "beats_sha256": _sha256_file(p / "beats.json"),
                "bible_sha256": _sha256_file(bp),
                "manifest_sha256": _sha256_file(mp),
                "review_state_sha256": _sha256_file(stp),
                "answers_sha256": ah,
            },
        }), encoding="utf-8")
        return p

    # R3-H01: Non-finite/negative/None shots fail closed identically across RV, AP & EP + pre-rounding drift check (269.96s / 300s)
    for tag, tgt_s, bad_shots in (
        ("nan_dur", 300.0, [{"shot_id": "S1", "chapter_id": "CH01", "duration_s": "NaN"}]),
        ("neg_dur", 7.0, [{"shot_id": "S1", "chapter_id": "CH01", "duration_s": -3}]),
        ("inf_trim", 10.0, [{"shot_id": "S1", "chapter_id": "CH01", "duration_s": 10.0, "target_trim_duration_s": "Infinity"}]),
        ("inf_pre", 10.0, [{"shot_id": "S1", "chapter_id": "CH01", "duration_s": 10.0, "pre_action_s": float("inf")}]),
        ("null_shot", 300.0, [None]),
    ):
        p_inv = _mk_ver(f"r3_h01_{tag}", _minimal_bible(extra_rules={"target_runtime_s": tgt_s}), bad_shots)
        assert "MANIFEST_SHOTS_INVALID" in RV.keyframes_block(p_inv), tag
        assert "MANIFEST_SHOTS_INVALID" in AP.keyframes_block(p_inv), tag
        assert EP.build_effective_profile(p_inv)["gates"]["runtime_budget"]["status"] == "FAIL", tag

    # 269.96s / 300s drifts >10% BEFORE display rounding (26 * 10.0 + 9.96 = 269.96)
    sh_26996 = [{"shot_id": f"S{i}", "chapter_id": "CH01", "duration_s": 10.0, "target_trim_duration_s": 10.0} for i in range(26)]
    sh_26996.append({"shot_id": "S26", "chapter_id": "CH01", "duration_s": 10.0, "target_trim_duration_s": 9.96})
    p_rnd = _mk_ver("r3_h01_26996", _minimal_bible(extra_rules={"target_runtime_s": 300.0}), sh_26996)
    assert "UNDECIDED" in RV.keyframes_block(p_rnd)
    assert "UNDECIDED" in AP.keyframes_block(p_rnd)
    assert EP.build_effective_profile(p_rnd)["gates"]["runtime_budget"]["status"] == "FAIL"

    # R3-H02: Target conflict, malformed targets, corrupt secondary target files, and missing-target restage_script!
    sh_7s = [{"shot_id": "S1", "chapter_id": "CH01", "duration_s": 10.0, "target_trim_duration_s": 7.0}]
    p_conf = _mk_ver("r3_h02_conf", _minimal_bible(extra_rules={"target_runtime_s": 7.0}), sh_7s)
    assert cli.main(["route-init", str(p_conf), "--target-minutes", "5", "--write"]) == 2
    assert "TARGET_CONFLICT" in capsys.readouterr().out
    assert cli.main(["route-init", str(p_conf), "--target-minutes", "-1", "--write"]) == 2
    capsys.readouterr()
    # Manually written conflicting route_init.json -> BOTH gates & EP fail with TARGET_CONFLICT!
    (p_conf / "route_init.json").write_text(json.dumps({"target": {"target_s": 300.0, "target_minutes": 5.0}}), encoding="utf-8")
    assert "TARGET_CONFLICT" in RV.keyframes_block(p_conf)
    assert "TARGET_CONFLICT" in AP.keyframes_block(p_conf)
    assert EP.build_effective_profile(p_conf)["gates"]["runtime_budget"]["status"] == "FAIL"
    # Corrupt route_init.json even when bible has valid target -> fail closed!
    (p_conf / "route_init.json").write_text("{corrupt", encoding="utf-8")
    assert "ROUTE_INIT_UNREADABLE" in RV.keyframes_block(p_conf)
    assert "ROUTE_INIT_UNREADABLE" in AP.keyframes_block(p_conf)
    (p_conf / "route_init.json").unlink()

    for tag, ri_doc in (
        ("str_tgt", {"target": {"target_s": "300", "target_minutes": "5"}}),
        ("bool_neg", {"target": {"target_s": False, "target_minutes": -1}}),
    ):
        p_mt = _mk_ver(f"r3_h02_{tag}", _minimal_bible(), sh_7s)
        (p_mt / "route_init.json").write_text(json.dumps(ri_doc), encoding="utf-8")
        assert "ROUTE_INIT_UNREADABLE" in RV.keyframes_block(p_mt), tag
        assert "ROUTE_INIT_UNREADABLE" in AP.keyframes_block(p_mt), tag
        assert EP.build_effective_profile(p_mt)["gates"]["runtime_budget"]["status"] == "FAIL", tag

    p_pmbad = _mk_ver("r3_h02_pmbad", _minimal_bible(), sh_7s)
    (p_pmbad / "preprod" / "manifest.json").write_text("{bad", encoding="utf-8")
    assert "preprod/manifest.json" in RV.keyframes_block(p_pmbad)
    assert "preprod/manifest.json" in AP.keyframes_block(p_pmbad)
    assert EP.build_effective_profile(p_pmbad)["gates"]["runtime_budget"]["status"] == "FAIL"

    p_norest = _mk_ver("r3_h02_norest", _minimal_bible(), sh_7s)
    (p_norest / P.RUNTIME_DECISION_NAME).write_text(json.dumps({
        "manifest_sha256": _sha256_file(p_norest / "shots_manifest.json"),
        "decision": "restage_script", "decided_by": "owner", "reason": "Restage even without explicit target.",
    }), encoding="utf-8")
    assert "RESTAGE_REQUIRED" in RV.keyframes_block(p_norest)
    assert "RESTAGE_REQUIRED" in AP.keyframes_block(p_norest)
    assert EP.build_effective_profile(p_norest)["gates"]["runtime_budget"]["status"] == "FAIL"

    # R3-H03: Cross-chapter answer reuse, wrong chapter_id ("CH99"), UTF-8 BOM answer parity, and missing beats.json!
    p_ch2 = _mk_ver("r3_h03_reuse", _minimal_bible(), sh_7s, chapters=("CH01", "CH02"))
    assert RV.keyframes_block(p_ch2) == "" and AP.keyframes_block(p_ch2) == ""
    # Reuse CH01 answers for CH02 + update review_state & hashes -> BOTH gates & EP MUST BLOCK!
    st_p2 = p_ch2 / "preprod" / "review" / "review_state.json"
    st_doc2 = json.loads(st_p2.read_text(encoding="utf-8"))
    for t in st_doc2["lens_tasks"]:
        if t["chapter_id"] == "CH02":
            t["answer"] = str(p_ch2 / "preprod" / "answers" / f"review_{t['lens']}_CH01.json")
    st_p2.write_text(json.dumps(st_doc2), encoding="utf-8")
    rep_p2 = p_ch2 / RV.REPORT_FILE
    rep_doc2 = json.loads(rep_p2.read_text(encoding="utf-8"))
    rep_doc2["reviewed_hashes"]["review_state_sha256"] = _sha256_file(st_p2)
    rep_p2.write_text(json.dumps(rep_doc2), encoding="utf-8")
    assert bool(RV.keyframes_block(p_ch2)) and bool(AP.keyframes_block(p_ch2))
    assert EP.build_effective_profile(p_ch2)["gates"]["preprod_review"]["status"] != "PASS"

    # Answer claiming chapter_id="CH99" for CH01 task -> BLOCKS!
    p_ch99 = _mk_ver("r3_h03_ch99", _minimal_bible(), sh_7s)
    a99 = p_ch99 / "preprod" / "answers" / "review_continuity_CH01.json"
    a99.write_text(json.dumps({"lens": "continuity", "chapter_id": "CH99", "findings": []}), encoding="utf-8")
    r99 = json.loads((p_ch99 / RV.REPORT_FILE).read_text(encoding="utf-8"))
    r99["reviewed_hashes"]["answers_sha256"][a99.name] = _sha256_file(a99)
    (p_ch99 / RV.REPORT_FILE).write_text(json.dumps(r99), encoding="utf-8")
    assert bool(RV.keyframes_block(p_ch99)) and bool(AP.keyframes_block(p_ch99))

    # UTF-8 BOM valid lens answers -> ALLOW on BOTH RV and AP (exact parity!)
    p_abom = _mk_ver("r3_h03_bom", _minimal_bible(), sh_7s, answer_bom=True)
    assert RV.keyframes_block(p_abom) == "" and AP.keyframes_block(p_abom) == ""

    # Deleting beats.json + beats_sha256 from real film -> BLOCKS BOTH gates identically!
    p_nobeats = _mk_ver("r3_h03_nobeats", _minimal_bible(), sh_7s)
    (p_nobeats / "beats.json").unlink()
    rnb = json.loads((p_nobeats / RV.REPORT_FILE).read_text(encoding="utf-8"))
    rnb["reviewed_hashes"].pop("beats_sha256", None)
    (p_nobeats / RV.REPORT_FILE).write_text(json.dumps(rnb), encoding="utf-8")
    assert "beats_sha256" in RV.keyframes_block(p_nobeats)
    assert AP.keyframes_block(p_nobeats) == RV.keyframes_block(p_nobeats)

    # R3-H04: Overriding requires_beat_id with null / [] / B0 replacement + post-cut assemble with stripped manifest key!
    bb_h4 = _minimal_bible()
    beats_h4 = [
        {"beat_id": "B0", "chapter_id": "CH01", "scene_id": "SC01", "location": "LOC_OFFICE", "characters_present": ["CHAR_MARA"], "framing": "Wide Shot", "action_summary": "Mara steps to desk.", "opening_state": "In office."},
        {"beat_id": "B1", "chapter_id": "CH01", "scene_id": "SC01", "location": "LOC_OFFICE", "characters_present": ["CHAR_MARA"], "framing": "Medium Shot", "action_summary": "Mara opens the ledger.", "opening_state": "At desk."},
        {"beat_id": "B2", "chapter_id": "CH01", "scene_id": "SC01", "location": "LOC_OFFICE", "characters_present": ["CHAR_MARA"], "framing": "Medium Close-Up", "action_summary": "Mara signs the receipt.", "opening_state": "Ledger open.", "requires_beat_id": "B1"},
    ]
    comp_h4 = ScreenplayCompiler.compile_shots(bb_h4, beats_h4, audio_mode="native_drama", strict_bible=True)
    s0, s1, s2 = comp_h4["shots"]
    for override_val in (None, [], "B0"):
        mut_s2 = {**s2, "requires_beat_id": override_val}
        reord = {"shots": [s0, mut_s2, s1]}
        cc_mut = RV.code_checks(beats_h4, bb_h4, reord)
        assert any(r["class"] == "CAUSAL_PRECONDITION_BROKEN" and r["severity"] == "HARD" for r in cc_mut), override_val

    # Post-cut assemble (--allow-missing) with requires_beat_id stripped from shots_manifest.json while intact in beats.json -> REFUSED!
    p_pc = tmp_path / "r3_h04_postcut"
    p_pc.mkdir()
    (p_pc / "story_bible.json").write_text(json.dumps(bb_h4), encoding="utf-8")
    (p_pc / "beats.json").write_text(json.dumps(beats_h4), encoding="utf-8")
    stripped_shots = [{k: v for k, v in sh.items() if k != "requires_beat_id"} for sh in comp_h4["shots"]]
    (p_pc / "shots_manifest.json").write_text(json.dumps({"shots": stripped_shots}), encoding="utf-8")
    (p_pc / "verified_clips").mkdir()
    clip_s2 = p_pc / "verified_clips" / f"{s2['shot_id']}.mp4"
    clip_s2.write_bytes(b"fake-s2-clip-bytes")
    fp_s2 = cli._render_fingerprint(cli.resolve_eval_shot(stripped_shots[2], p_pc), False)
    (p_pc / "qc_audit_report.json").write_text(json.dumps({
        "passed_clips": {s2["shot_id"]: str(clip_s2)},
        "render_fingerprints": {s2["shot_id"]: fp_s2},
        "per_shot_qc": {s2["shot_id"]: {"verdict": "PASS", "sha256": _sha256_file(clip_s2), "fingerprint": fp_s2}},
    }), encoding="utf-8")
    with patch.object(MasterAssembler, "assemble_project") as mock_asm:
        capsys.readouterr()
        rc_pc = cli.main(["assemble", str(p_pc), "--allow-missing"])
        out_pc = capsys.readouterr().out
        assert rc_pc == 1
        assert "POST_CUT_CONTINUITY_BROKEN" in out_pc
        assert "CAUSAL_PRECONDITION_DROPPED" in out_pc or "CAUSAL_PRECONDITION_CONFLICT" in out_pc
        assert mock_asm.call_count == 0

    # R3-H05: Live clip byte change + updated QC digest -> deliver --strict-release REFUSES (parity with effective_profile);
    # missing edl_lock.json -> deliver --strict-release REFUSES and delivery_release=FAIL!
    proj5, m5, m5_sha = _setup_deliver_project(tmp_path / "r3_h05", model_first=True)
    clip5_dir = proj5 / "verified_clips"
    clip5_dir.mkdir(exist_ok=True)
    clip5 = clip5_dir / "SHOT_001_CH01.mp4"
    clip5.write_bytes(b"clip-001")
    sh5_0 = json.loads((proj5 / "shots_manifest.json").read_text(encoding="utf-8"))["shots"][0]
    fp5 = cli._render_fingerprint(cli.resolve_eval_shot(sh5_0, proj5), False)
    (proj5 / "qc_audit_report.json").write_text(json.dumps({
        "passed_clips": {"SHOT_001_CH01": str(clip5)},
        "render_fingerprints": {"SHOT_001_CH01": fp5},
        "per_shot_qc": {"SHOT_001_CH01": {"verdict": "PASS", "sha256": _sha256_file(clip5), "fingerprint": fp5}},
    }), encoding="utf-8")
    srt5 = proj5 / "MASTER_OUTPUT" / "final_master_1080p.srt"
    srt5.write_text("1\n00:00:00,000 --> 00:00:04,000\nThe deadline is midnight.\n", encoding="utf-8")
    r5, a5 = _valid_attestation(m5_sha, "MASTER_OUTPUT/final_master_1080p.srt", _sha256_file(srt5))
    (proj5 / DeliveryPackager.RIGHTS_LEDGER_NAME).write_text(json.dumps(r5), encoding="utf-8")
    (proj5 / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps(a5), encoding="utf-8")
    sfa5_p = proj5 / "MASTER_OUTPUT" / "story_fact_audit.json"
    sfa5_ok = {
        "verification_status": "PASS", "missing_high": 0, "asr_unverified_shots": [],
        "unreadable": [], "unreadable_high": 0, "gate_errors": {}, "gate_ok": True,
        "plan_only": False, "master_mp4": m5.name, "master_sha256": m5_sha,
        "master_lock_sha256": _sha256_file(proj5 / "MASTER_OUTPUT" / "master_lock.json"),
    }
    sfa5_p.write_text(json.dumps(sfa5_ok), encoding="utf-8")
    kit5 = _materialize_fake_kit(proj5 / "MASTER_OUTPUT" / "DELIVERY_KIT")
    with (
        patch.object(MasterAssembler, "_probe_duration", return_value=5.0),
        patch.object(DeliveryPackager, "build_delivery_kit", return_value=dict(kit5)),
    ):
        assert cli.main(["deliver", str(proj5), "--strict-release"]) == 0
        capsys.readouterr()
        assert EP.build_effective_profile(proj5)["gates"]["delivery_release"]["status"] == "PASS"

        # Mutate clip bytes + update QC digest -> BOTH deliver --strict-release and effective_profile FAIL!
        clip5.write_bytes(b"clip-001-mutated-bytes")
        (proj5 / "qc_audit_report.json").write_text(json.dumps({
            "passed_clips": {"SHOT_001_CH01": str(clip5)},
            "render_fingerprints": {"SHOT_001_CH01": fp5},
            "per_shot_qc": {"SHOT_001_CH01": {"verdict": "PASS", "sha256": _sha256_file(clip5), "fingerprint": fp5}},
        }), encoding="utf-8")
        assert EP.build_effective_profile(proj5)["gates"]["edl_lock"]["status"] == "FAIL"
        assert cli.main(["deliver", str(proj5), "--strict-release"]) == 2
        out_e5 = capsys.readouterr().out
        assert "live_edl" in out_e5 or "edl_lock" in out_e5, out_e5
        clip5.write_bytes(b"clip-001")
        (proj5 / "qc_audit_report.json").write_text(json.dumps({
            "passed_clips": {"SHOT_001_CH01": str(clip5)},
            "render_fingerprints": {"SHOT_001_CH01": fp5},
            "per_shot_qc": {"SHOT_001_CH01": {"verdict": "PASS", "sha256": _sha256_file(clip5), "fingerprint": fp5}},
        }), encoding="utf-8")

        # Deleting edl_lock.json -> deliver --strict-release REFUSES AND delivery_release=FAIL!
        edl5_p = proj5 / "MASTER_OUTPUT" / "edl_lock.json"
        edl5_backup = edl5_p.read_text(encoding="utf-8")
        edl5_p.unlink()
        assert EP.build_effective_profile(proj5)["gates"]["delivery_release"]["status"] == "FAIL"
        assert cli.main(["deliver", str(proj5), "--strict-release"]) == 2
        assert "edl_lock.json missing" in capsys.readouterr().out
        edl5_p.write_text(edl5_backup, encoding="utf-8")

        # R3-H06: Real Fountain source mutation invalidates story_fact_audit.json via source_sha256 + schema mutations!
        fsrc6 = proj5 / "source_original.fountain"
        fsrc6.write_text("INT. OFFICE - NIGHT\n\nMARA\nThe deadline is midnight.\n", encoding="utf-8")
        b6 = json.loads((proj5 / "story_bible.json").read_text(encoding="utf-8"))
        b6["source_script_path"] = str(fsrc6)
        (proj5 / "story_bible.json").write_text(json.dumps(b6), encoding="utf-8")
        ml6_p = proj5 / "MASTER_OUTPUT" / "master_lock.json"
        ml6_doc = json.loads(ml6_p.read_text(encoding="utf-8"))
        ml6_doc["super_log"] = [{"shot_id": "SHOT_001_CH01", "kind": "card", "text": "The deadline is midnight.", "t0_s": 0.0, "t1_s": 4.0}]
        ml6_p.write_text(json.dumps(ml6_doc), encoding="utf-8")
        g6 = cli._master_story_fact_gate(proj5, b6, m5)
        assert g6["ok"] is True
        assert cli.main(["deliver", str(proj5), "--strict-release"]) == 0
        capsys.readouterr()
        # Add HIGH fact "auction" to Fountain without re-running gate -> deliver & profile MUST FAIL!
        fsrc6.write_text("INT. OFFICE - NIGHT\n\nMARA\nThe auction deadline is midnight.\n", encoding="utf-8")
        assert EP.build_effective_profile(proj5)["gates"]["story_fact_audit"]["status"] == "FAIL"
        assert EP.build_effective_profile(proj5)["gates"]["delivery_release"]["status"] == "FAIL"
        assert cli.main(["deliver", str(proj5), "--strict-release"]) == 2
        assert "source_sha256" in capsys.readouterr().out
        fsrc6.unlink()
        b6.pop("source_script_path", None)
        (proj5 / "story_bible.json").write_text(json.dumps(b6), encoding="utf-8")
        ml6_doc.pop("super_log", None)
        ml6_p.write_text(json.dumps(ml6_doc), encoding="utf-8")
        sfa5_fresh = {**sfa5_ok, "master_lock_sha256": _sha256_file(ml6_p)}

        for bad_sfa6, exp_tok6 in (
            ({**sfa5_fresh, "source_kind": "fountain", "facts": [{"severity": "HIGH", "status": "MISSING_CARRIER", "shot_id": None}]}, "unplaced HIGH"),
            ({**sfa5_fresh, "facts": [False]}, "non-object row"),
            ({**sfa5_fresh, "facts": [{"severity": "HIGH", "status": "CARRIED", "carriers": []}]}, "without valid carriers"),
            ({**sfa5_fresh, "plan_only": "true"}, "plan_only"),
            ({**sfa5_fresh, "facts": [{"severity": "HIGH", "status": "UNKNOWN_BOGUS"}]}, "invalid or unwaived status"),
        ):
            sfa5_p.write_text(json.dumps(bad_sfa6), encoding="utf-8")
            assert cli.main(["deliver", str(proj5), "--strict-release"]) == 2, bad_sfa6
            assert exp_tok6 in capsys.readouterr().out, exp_tok6
        sfa5_p.write_text(json.dumps(sfa5_fresh), encoding="utf-8")

        # R3-H06: --strict-release with model_first_preprod_v1=False & missing story_fact_audit.json -> REFUSED!
        proj_off, m_off, m_off_sha = _setup_deliver_project(tmp_path / "r3_h06_off", model_first=False)
        srt_off = proj_off / "MASTER_OUTPUT" / "final_master_1080p.srt"
        srt_off.write_text("1\n00:00:00,000 --> 00:00:04,000\nLine.\n", encoding="utf-8")
        r_off, a_off = _valid_attestation(m_off_sha, "MASTER_OUTPUT/final_master_1080p.srt", _sha256_file(srt_off))
        (proj_off / DeliveryPackager.RIGHTS_LEDGER_NAME).write_text(json.dumps(r_off), encoding="utf-8")
        (proj_off / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps(a_off), encoding="utf-8")
        assert cli.main(["deliver", str(proj_off), "--strict-release"]) == 2
        assert "story_fact_audit" in capsys.readouterr().out

        # R3-H07: srt_path aliasing master, non-SRT text, trailer aliasing master, boolean/list approved_by, burned_in_languages=True!
        for bad_att7, exp_tok7 in (
            ({**a5, "subtitles": {"burned_in_languages": [], "srt_path": str(m5), "srt_sha256": m5_sha}}, "srt_path"),
            ({**a5, "creative_approval": {**a5["creative_approval"], "approved_by": True}}, "creative_approval"),
            ({**a5, "poster_approval": {**a5["poster_approval"], "approved_by": [""]}}, "poster_approval"),
            ({**a5, "ai_disclosure": {"synthetic_media": True, "disclosure_label": True}}, "ai_disclosure"),
            ({**a5, "subtitles": {"burned_in_languages": True, "srt_path": "MASTER_OUTPUT/final_master_1080p.srt", "srt_sha256": _sha256_file(srt5)}}, "burned_in_languages"),
        ):
            (proj5 / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps(bad_att7), encoding="utf-8")
            assert cli.main(["deliver", str(proj5), "--strict-release"]) == 2, bad_att7
            assert exp_tok7 in capsys.readouterr().out, exp_tok7
        # Non-SRT garbage inside a .srt file -> REFUSED!
        bad_srt = proj5 / "MASTER_OUTPUT" / "not_really.srt"
        bad_srt.write_text("not a subtitle cue file at all", encoding="utf-8")
        (proj5 / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps({
            **a5, "subtitles": {"burned_in_languages": [], "srt_path": "MASTER_OUTPUT/not_really.srt", "srt_sha256": _sha256_file(bad_srt)},
        }), encoding="utf-8")
        assert cli.main(["deliver", str(proj5), "--strict-release"]) == 2
        assert "valid SRT/VTT cue file" in capsys.readouterr().out
        (proj5 / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps(a5), encoding="utf-8")

        # trailer_mp4 aliasing master MP4 path OR identical bytes -> REFUSED!
        with patch.object(DeliveryPackager, "build_delivery_kit", return_value={**kit5, "trailer_mp4": str(m5)}):
            assert cli.main(["deliver", str(proj5), "--strict-release"]) == 2
            assert "aliases the locked master MP4" in capsys.readouterr().out
        copy_tr = proj5 / "MASTER_OUTPUT" / "DELIVERY_KIT" / "copy_of_master.mp4"
        copy_tr.write_bytes(m5.read_bytes())
        with patch.object(DeliveryPackager, "build_delivery_kit", return_value={**kit5, "trailer_mp4": str(copy_tr)}):
            assert cli.main(["deliver", str(proj5), "--strict-release"]) == 2
            assert "identical bytes to master MP4" in capsys.readouterr().out

    # R3-M01: Provenance ledger invalid hash types (bool, None, non-64-hex source_sha256) flagged & refuse append without AttributeError!
    p_m1 = tmp_path / "r3_m01_led"
    P.record_provenance_event(p_m1, stage="prepare", mode="cli", author="owner")
    lp_m1 = p_m1 / "preprod" / P.PROVENANCE_LEDGER_NAME
    base_m1 = json.loads(lp_m1.read_text(encoding="utf-8"))
    for mut_ev in (
        {**base_m1["events"][0], "output_hashes": {"shots_manifest.json": True}},
        {**base_m1["events"][0], "output_hashes": None},
        {**base_m1["events"][0], "source_sha256": "oops"},
    ):
        lp_m1.write_text(json.dumps({**base_m1, "events": [mut_ev]}), encoding="utf-8")
        assert P.read_provenance_ledger(p_m1)["corrupted"] is True, mut_ev
        with pytest.raises(ValueError, match="corrupted provenance ledger"):
            P.record_provenance_event(p_m1, stage="next")

    # R3-M02: Contraction/absence negations rejected + legacy strict_p1=False keeps exact P0 behavior!
    prev_m2 = {"shot_id": "S1", "scene_id": "SC01", "location": "LOC_OFFICE", "characters_present": ["CHAR_MARA"], "framing": "Medium Shot"}
    for neg_m2 in ("There isn't a sound bridge", "Mara doesn't enter the hallway", "A sound bridge is absent"):
        curr_m2 = {"shot_id": "S2", "scene_id": "SC02", "location": "LOC_HALL", "characters_present": ["CHAR_MARA"], "framing": "Medium Shot", "transition_motivation": neg_m2}
        assert any("SEQ_CROSS_SCENE_UNMOTIVATED_JUMP" in x for x in SEQ.detect_pair_transition_issues(prev_m2, curr_m2, strict_p1=True)), neg_m2
    # Legacy strict_p1=False: valid transition_motivation does NOT alter P0 behavior (still raises jump!)
    curr_mot = {"shot_id": "S2", "scene_id": "SC02", "location": "LOC_HALL", "characters_present": ["CHAR_MARA"], "framing": "Medium Shot", "transition_motivation": "Sound bridge over rain cut"}
    assert any("SEQ_CROSS_SCENE_UNMOTIVATED_JUMP" in x for x in SEQ.detect_pair_transition_issues(prev_m2, curr_mot, strict_p1=False))
    assert not any("SEQ_CROSS_SCENE_UNMOTIVATED_JUMP" in x for x in SEQ.detect_pair_transition_issues(prev_m2, curr_mot, strict_p1=True))

    # R3-M03: Adverb-negated & cognitive-clause actions rejected; real concrete "The clerk signs the form." ACCEPTED!
    bb_m3 = _minimal_bible(extra_rules={"scene_drama_contract_v1": True}, scene_drama={
        "SC01": {"objective": "Sign form", "obstacle": "Delay", "audience_before": "Before.", "audience_after": "After."}
    })
    for bad_m3 in (
        "Mara never actually opens the door.",
        "Mara won't ever open the door.",
        "Mara remembers how she opens the door.",
    ):
        c_m3 = {f["code"] for f in DP.validate_scene_drama_contract([{"beat_id": "B1", "scene_id": "SC01", "scene_turn": True, "action_summary": bad_m3}], bb_m3)}
        assert "SCENE_PERCEPTIBLE_ACTION_INVISIBLE" in c_m3, bad_m3
    assert DP.validate_scene_drama_contract([{"beat_id": "B1", "scene_id": "SC01", "scene_turn": True, "action_summary": "The clerk signs the form."}], bb_m3) == []

    # R3-M04: Master-aliased slate, untrusted foreign slate dir, and omitted master_lock.duration_s under model_first_preprod_v1 ALL FAIL!
    m4_dir = tmp_path / "r3_m04" / "MASTER_OUTPUT"
    m4_dir.mkdir(parents=True)
    m4_mp4 = m4_dir / "final_master_1080p.mp4"
    m4_mp4.write_bytes(b"real-master-bytes-m04")
    m4_sha = _sha256_file(m4_mp4)
    c4_sha = _sha256_bytes(b"clip-m04")
    edl4 = {"entries": [{"shot_id": "SHOT_001_CH01", "trim_in_s": 0.0, "trim_out_s": 2.5, "speed_factor": 1.0, "clip_sha256": c4_sha}]}
    row4 = {"shot_id": "SHOT_001_CH01", "start_s": 2.5, "end_s": 5.0, "duration_s": 2.5, "trim_in_s": 0.0, "trim_out_s": 2.5, "speed_factor": 1.0, "clip_sha256": c4_sha}

    # (a) Master-byte-aliased slate in valid normalized_clips dir -> OPENING_TITLE_SLATE_ALIASES_MASTER
    ncd_ok = m4_dir / "_build_final_master_1080p" / "normalized_clips"
    ncd_ok.mkdir(parents=True)
    sl_alias = ncd_ok / "00_opening_title.mp4"
    sl_alias.write_bytes(m4_mp4.read_bytes())
    res_alias = EDL.verify_master_timeline(edl4, {
        "master_abs": str(m4_mp4.resolve()), "sha256": m4_sha, "duration_s": 5.0,
        "normalized_clips_dir": str(ncd_ok), "opening_title_s": 2.5,
        "opening_title_slate": {"filename": "00_opening_title.mp4", "duration_s": 2.5, "sha256": m4_sha},
        "shot_timeline": [row4],
    })
    assert res_alias["ok"] is False and any(m.get("reason") == "OPENING_TITLE_SLATE_ALIASES_MASTER" for m in res_alias["mismatches"])

    # (b) Slate placed in untrusted foreign directory outside master output dir -> OPENING_TITLE_SLATE_UNTRUSTED_DIR
    foreign_dir = tmp_path / "r3_m04_foreign" / "normalized_clips"
    foreign_dir.mkdir(parents=True)
    sl_for = foreign_dir / "00_opening_title.mp4"
    sl_for.write_bytes(b"distinct-slate-bytes-foreign")
    res_for = EDL.verify_master_timeline(edl4, {
        "master_abs": str(m4_mp4.resolve()), "sha256": m4_sha, "duration_s": 5.0,
        "normalized_clips_dir": str(foreign_dir), "opening_title_s": 2.5,
        "opening_title_slate": {"filename": "00_opening_title.mp4", "duration_s": 2.5, "sha256": _sha256_file(sl_for)},
        "shot_timeline": [row4],
    })
    assert res_for["ok"] is False and any(m.get("reason") == "OPENING_TITLE_SLATE_UNTRUSTED_DIR" for m in res_for["mismatches"])

    # (c) Omitting duration_s from master_lock.json under model_first_preprod_v1=True -> FAIL master_lock in effective_profile!
    p_nodur, _, _ = _setup_deliver_project(tmp_path / "r3_m04_nodur", model_first=True)
    ml_nd_p = p_nodur / "MASTER_OUTPUT" / "master_lock.json"
    ml_nd = json.loads(ml_nd_p.read_text(encoding="utf-8"))
    ml_nd.pop("duration_s", None)
    ml_nd_p.write_text(json.dumps(ml_nd), encoding="utf-8")
    assert EP.build_effective_profile(p_nodur)["gates"]["master_lock"]["status"] == "FAIL"


# ==============================================================================
# Astra P1 R4 Finding Closure Suite (R4-H01..H08, R4-M01..M03)
# ==============================================================================


def test_astra_r4_h01_to_h08_and_m01_to_m03_counterexamples(lane_autopilot, tmp_path: Path, capsys):
    AP = lane_autopilot
    def _mk_ver(name: str, bible: dict, shots: list, *, beats: list | None = None) -> Path:
        p = tmp_path / name
        (p / "preprod" / "review").mkdir(parents=True)
        (p / "preprod" / "answers").mkdir(parents=True)
        bp = p / "story_bible.json"
        bp.write_text(json.dumps(bible), encoding="utf-8")
        beats_list = beats if beats is not None else [{"beat_id": "B001", "chapter_id": "CH01", "scene_id": "SC01", "location": "LOC_OFFICE", "characters_present": ["CHAR_MARA"], "framing": "Medium Shot", "action_summary": "Mara opens the ledger.", "opening_state": "At desk."}]
        (p / "beats.json").write_text(json.dumps(beats_list), encoding="utf-8")
        mp = p / "shots_manifest.json"
        mp.write_text(json.dumps({"shots": shots}), encoding="utf-8")
        lt, ah = [], {}
        for lens in ("continuity", "story_flow", "generability"):
            ap = p / "preprod" / "answers" / f"review_{lens}_CH01.json"
            ap.write_text(json.dumps({"lens": lens, "chapter_id": "CH01", "findings": []}), encoding="utf-8")
            lt.append({"lens": lens, "chapter_id": "CH01", "answer": str(ap)})
            ah[ap.name] = _sha256_file(ap)
        stp = p / "preprod" / "review" / "review_state.json"
        stp.write_text(json.dumps({"chapters": ["CH01"], "lens_tasks": lt}), encoding="utf-8")
        (p / RV.REPORT_FILE).write_text(json.dumps({
            "schema_version": "preprod/1",
            "checks_version": RV._checks_version(bible),
            "exit_code": 0, "keyframes_blocked": False, "lenses_verified": True,
            "summary": {"hard_open": 0, "warn": 0}, "findings": [],
            "reviewed_hashes": {
                "beats_sha256": _sha256_file(p / "beats.json"),
                "bible_sha256": _sha256_file(bp),
                "manifest_sha256": _sha256_file(mp),
                "review_state_sha256": _sha256_file(stp),
                "answers_sha256": ah,
            },
        }), encoding="utf-8")
        return p

    # R4-H01: 269.96s / 300s + adjust_target(new_target_s=300) MUST STILL FAIL on RV, AP, and EP (exact pre-rounding!)
    sh_26996 = [{"shot_id": f"S{i}", "chapter_id": "CH01", "duration_s": 10.0, "target_trim_duration_s": 10.0} for i in range(26)]
    sh_26996.append({"shot_id": "S26", "chapter_id": "CH01", "duration_s": 10.0, "target_trim_duration_s": 9.96})
    p_h01 = _mk_ver("r4_h01", _minimal_bible(extra_rules={"target_runtime_s": 300.0}), sh_26996)
    (p_h01 / P.RUNTIME_DECISION_NAME).write_text(json.dumps({
        "manifest_sha256": _sha256_file(p_h01 / "shots_manifest.json"),
        "target_s": 300.0, "decision": "adjust_target", "new_target_s": 300.0,
        "decided_by": "owner", "reason": "Attempt to bypass 269.96s drift via rounded adjust_target.",
    }), encoding="utf-8")
    assert "INVALID_DECISION" in RV.keyframes_block(p_h01)
    assert "INVALID_DECISION" in AP.keyframes_block(p_h01)
    assert EP.build_effective_profile(p_h01)["gates"]["runtime_budget"]["status"] == "FAIL"

    # R4-H02: route-init --write WITHOUT --target-minutes MUST REFUSE (exit 2) when route_init.json is corrupt or invalid!
    sh_7s = [{"shot_id": "S1", "chapter_id": "CH01", "duration_s": 10.0, "target_trim_duration_s": 7.0}]
    for tag, bad_ri_txt in (("corrupt", "{bad-json"), ("str_tgt", json.dumps({"target": {"target_s": "300"}}))):
        p_h02 = _mk_ver(f"r4_h02_{tag}", _minimal_bible(), sh_7s)
        (p_h02 / "route_init.json").write_text(bad_ri_txt, encoding="utf-8")
        assert cli.main(["route-init", str(p_h02), "--write"]) == 2, tag
        assert "TARGET_INVALID" in capsys.readouterr().out
        assert bool(RV.keyframes_block(p_h02)) and bool(AP.keyframes_block(p_h02))

    # R4-H03: Enabling scene_drama_contract_v1=True on a reviewed film and running verify_gate() for B001 MUST NOT unblock keyframes!
    bb_h03 = _minimal_bible(extra_rules={"review_s1_v1": True, "gap_g7_v1": True})
    beats_h03 = [
        {"beat_id": "B001", "chapter_id": "CH01", "scene_id": "SC01", "location": "LOC_OFFICE", "characters_present": ["CHAR_MARA"], "framing": "Medium Shot", "action_summary": "Mara opens ledger.", "opening_state": "At desk."},
        {"beat_id": "B002", "chapter_id": "CH01", "scene_id": "SC01", "location": "LOC_OFFICE", "characters_present": ["CHAR_MARA"], "framing": "Medium Close-Up", "action_summary": "Mara feels guilty silently.", "opening_state": "At desk."},
    ]
    comp_h03 = ScreenplayCompiler.compile_shots(bb_h03, beats_h03, audio_mode="native_drama", strict_bible=True)
    p_h03 = _mk_ver("r4_h03", bb_h03, comp_h03["shots"], beats=beats_h03)
    assert RV.keyframes_block(p_h03) == ""
    # Enable scene_drama_contract_v1 (introduces deterministic scene_drama HARDs + changes checks_version!)
    bb_h03_on = _minimal_bible(extra_rules={"review_s1_v1": True, "gap_g7_v1": True, "scene_drama_contract_v1": True})
    (p_h03 / "story_bible.json").write_text(json.dumps(bb_h03_on), encoding="utf-8")
    (p_h03 / "preprod" / "answers" / "lens_patch_r01.json").write_text(json.dumps({"round": 1, "ops": [{"op": "set", "beat_id": "B001", "fields": {"opening_state": "At desk alone."}}]}), encoding="utf-8")
    st_v = RV.verify_prepare(p_h03, 1)
    for t in st_v["tasks"]:
        Path(t["answer"]).write_text(json.dumps({"lens": t["lens"], "round": 1, "closed": [], "findings": []}), encoding="utf-8")
    RV.verify_gate(p_h03, 1)
    assert bool(RV.keyframes_block(p_h03))
    assert bool(AP.keyframes_block(p_h03))
    assert EP.build_effective_profile(p_h03)["gates"]["preprod_review"]["status"] != "PASS"

    # R4-H04: Post-cut assemble with stripped beat_id on compiled shots OR corrupt beats.json MUST REFUSE (mock assembler 0 calls)!
    bb_h04 = _minimal_bible()
    beats_h04 = [
        {"beat_id": "B1", "chapter_id": "CH01", "scene_id": "SC01", "location": "LOC_OFFICE", "characters_present": ["CHAR_MARA"], "framing": "Medium Shot", "action_summary": "Mara opens ledger.", "opening_state": "At desk."},
        {"beat_id": "B2", "chapter_id": "CH01", "scene_id": "SC01", "location": "LOC_OFFICE", "characters_present": ["CHAR_MARA"], "framing": "Medium Close-Up", "action_summary": "Mara signs receipt.", "opening_state": "Open.", "requires_beat_id": "B1"},
    ]
    comp_h04 = ScreenplayCompiler.compile_shots(bb_h04, beats_h04, audio_mode="native_drama", strict_bible=True)
    for mode_h04 in ("strip_beat_id", "corrupt_beats"):
        p_h04 = tmp_path / f"r4_h04_{mode_h04}"
        p_h04.mkdir()
        (p_h04 / "story_bible.json").write_text(json.dumps(bb_h04), encoding="utf-8")
        if mode_h04 == "corrupt_beats":
            (p_h04 / "beats.json").write_text("{corrupt", encoding="utf-8")
            shots_m = [{k: v for k, v in sh.items() if k != "requires_beat_id"} for sh in comp_h04["shots"]]
        else:
            (p_h04 / "beats.json").write_text(json.dumps(beats_h04), encoding="utf-8")
            shots_m = [{k: v for k, v in sh.items() if k not in ("beat_id", "requires_beat_id")} for sh in comp_h04["shots"]]
        (p_h04 / "shots_manifest.json").write_text(json.dumps({"shots": shots_m}), encoding="utf-8")
        (p_h04 / "verified_clips").mkdir()
        s2_id = shots_m[1]["shot_id"]
        c2_p = p_h04 / "verified_clips" / f"{s2_id}.mp4"
        c2_p.write_bytes(b"clip-s2-r4h04")
        fp2 = cli._render_fingerprint(cli.resolve_eval_shot(shots_m[1], p_h04), False)
        (p_h04 / "qc_audit_report.json").write_text(json.dumps({
            "passed_clips": {s2_id: str(c2_p)},
            "render_fingerprints": {s2_id: fp2},
            "per_shot_qc": {s2_id: {"verdict": "PASS", "sha256": _sha256_file(c2_p), "fingerprint": fp2}},
        }), encoding="utf-8")
        with patch.object(MasterAssembler, "assemble_project") as mock_asm4:
            capsys.readouterr()
            assert cli.main(["assemble", str(p_h04), "--allow-missing"]) == 1, mode_h04
            out_h04 = capsys.readouterr().out
            assert "POST_CUT_CONTINUITY_BROKEN" in out_h04, (mode_h04, out_h04)
            assert mock_asm4.call_count == 0, mode_h04

    # R4-H05, R4-H06, R4-H07, R4-H08, R4-M03 on delivery pipeline
    proj, m_mp4, m_sha = _setup_deliver_project(tmp_path / "r4_deliv", model_first=True)
    vc = proj / "verified_clips"
    vc.mkdir(exist_ok=True)
    c1 = vc / "SHOT_001_CH01.mp4"
    c1.write_bytes(b"clip-001")
    c1_sha = _sha256_file(c1)
    sh_d0 = json.loads((proj / "shots_manifest.json").read_text(encoding="utf-8"))["shots"][0]
    fp_d0 = cli._render_fingerprint(cli.resolve_eval_shot(sh_d0, proj), False)
    qc_ok_doc = {
        "passed_clips": {"SHOT_001_CH01": str(c1)},
        "render_fingerprints": {"SHOT_001_CH01": fp_d0},
        "per_shot_qc": {"SHOT_001_CH01": {"verdict": "PASS", "sha256": c1_sha, "fingerprint": fp_d0}},
    }
    (proj / "qc_audit_report.json").write_text(json.dumps(qc_ok_doc), encoding="utf-8")
    srt_p = proj / "MASTER_OUTPUT" / "final_master_1080p.srt"
    srt_p.write_text("1\n00:00:00,000 --> 00:00:04,000\nThe deadline is midnight.\n", encoding="utf-8")
    r_ok, a_ok = _valid_attestation(m_sha, "MASTER_OUTPUT/final_master_1080p.srt", _sha256_file(srt_p))
    (proj / DeliveryPackager.RIGHTS_LEDGER_NAME).write_text(json.dumps(r_ok), encoding="utf-8")
    (proj / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps(a_ok), encoding="utf-8")
    fsrc = proj / "source_original.fountain"
    fsrc.write_text("INT. OFFICE - NIGHT\n\nMARA\nThe deadline is midnight.\n", encoding="utf-8")
    b_d = json.loads((proj / "story_bible.json").read_text(encoding="utf-8"))
    b_d["source_script_path"] = str(fsrc)
    (proj / "story_bible.json").write_text(json.dumps(b_d), encoding="utf-8")
    ml_p = proj / "MASTER_OUTPUT" / "master_lock.json"
    ml_d = json.loads(ml_p.read_text(encoding="utf-8"))
    ml_d["super_log"] = [{"shot_id": "SHOT_001_CH01", "kind": "card", "text": "The deadline is midnight.", "t0_s": 0.0, "t1_s": 4.0}]
    ml_p.write_text(json.dumps(ml_d), encoding="utf-8")
    assert cli._master_story_fact_gate(proj, b_d, m_mp4)["ok"] is True
    kit_d = _materialize_fake_kit(proj / "MASTER_OUTPUT" / "DELIVERY_KIT")

    with (
        patch.object(MasterAssembler, "_probe_duration", return_value=5.0),
        patch.object(DeliveryPackager, "build_delivery_kit", return_value=dict(kit_d)),
    ):
        assert cli.main(["deliver", str(proj), "--strict-release"]) == 0
        capsys.readouterr()
        assert EP.build_effective_profile(proj)["gates"]["delivery_release"]["status"] == "PASS"

        # R4-H05: QC verdict=REJECT or failed_or_missing overlap -> strict deliver REFUSES & delivery_release=FAIL!
        for bad_qc in (
            {"passed_clips": {"SHOT_001_CH01": str(c1)}, "render_fingerprints": {"SHOT_001_CH01": fp_d0}, "per_shot_qc": {"SHOT_001_CH01": {"verdict": "REJECT", "sha256": c1_sha, "fingerprint": fp_d0}}},
            {"passed_clips": {"SHOT_001_CH01": str(c1)}, "render_fingerprints": {"SHOT_001_CH01": fp_d0}, "failed_or_missing": ["SHOT_001_CH01"], "per_shot_qc": {"SHOT_001_CH01": {"verdict": "PASS", "sha256": c1_sha, "fingerprint": fp_d0}}},
        ):
            (proj / "qc_audit_report.json").write_text(json.dumps(bad_qc), encoding="utf-8")
            assert EP.build_effective_profile(proj)["gates"]["qc_audit"]["status"] == "FAIL"
            assert EP.build_effective_profile(proj)["gates"]["delivery_release"]["status"] == "FAIL"
            assert cli.main(["deliver", str(proj), "--strict-release"]) == 2
            assert "qc_audit" in capsys.readouterr().out
        (proj / "qc_audit_report.json").write_text(json.dumps(qc_ok_doc), encoding="utf-8")

        # R4-H06: Replacing carriers with SHOT_GHOST OR deleting/emptying facts -> strict deliver & profile FAIL!
        sfa_p = proj / "MASTER_OUTPUT" / "story_fact_audit.json"
        sfa_orig = json.loads(sfa_p.read_text(encoding="utf-8"))
        sfa_ghost = copy.deepcopy(sfa_orig)
        for f in sfa_ghost["facts"]:
            if f.get("severity") == "HIGH":
                f["carriers"] = [{"shot_id": "SHOT_GHOST", "field": "scene_card_overlay"}]
        for mut_sfa, exp_sfa_tok in (
            (sfa_ghost, "absent from locked master_lock"),
            ({**sfa_orig, "facts": [], "facts_total": 0}, "fewer than"),
            ({k: v for k, v in sfa_orig.items() if k != "facts"}, "missing required facts list"),
        ):
            sfa_p.write_text(json.dumps(mut_sfa), encoding="utf-8")
            assert EP.build_effective_profile(proj)["gates"]["story_fact_audit"]["status"] == "FAIL"
            assert EP.build_effective_profile(proj)["gates"]["delivery_release"]["status"] == "FAIL"
            assert cli.main(["deliver", str(proj), "--strict-release"]) == 2
            assert exp_sfa_tok in capsys.readouterr().out, exp_sfa_tok
        sfa_p.write_text(json.dumps(sfa_orig), encoding="utf-8")

        # R4-H07: Timestamp-only SRT, reversed SRT timestamps, and impossible 00:99:99,999 ALL REFUSED!
        for tag7, bad_srt_txt in (
            ("ts_only", "1\n00:00:00,000 --> 00:00:04,000\n"),
            ("reversed", "1\n00:00:05,000 --> 00:00:01,000\nLine.\n"),
            ("impossible", "1\n00:00:00,000 --> 00:99:99,999\nLine.\n"),
        ):
            bs = proj / "MASTER_OUTPUT" / f"bad_{tag7}.srt"
            bs.write_text(bad_srt_txt, encoding="utf-8")
            (proj / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps({
                **a_ok, "subtitles": {"burned_in_languages": [], "srt_path": f"MASTER_OUTPUT/bad_{tag7}.srt", "srt_sha256": _sha256_file(bs)},
            }), encoding="utf-8")
            assert cli.main(["deliver", str(proj), "--strict-release"]) == 2, tag7
            assert "valid SRT/VTT cue file" in capsys.readouterr().out, tag7
        (proj / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps(a_ok), encoding="utf-8")

        # R4-H08: Slate outside MASTER_OUTPUT with deleted OR forged master_abs -> REFUSED by EDL, deliver, & EP!
        for_ncd = tmp_path / "r4_h08_foreign" / "normalized_clips"
        for_ncd.mkdir(parents=True)
        for_sl = for_ncd / "00_opening_title.mp4"
        for_sl.write_bytes(b"foreign-opening-slate-bytes")
        for_sha = _sha256_file(for_sl)
        ml_ot = copy.deepcopy(ml_d)
        ml_ot["opening_title_s"] = 2.5
        ml_ot["opening_title_slate"] = {"filename": "00_opening_title.mp4", "duration_s": 2.5, "sha256": for_sha}
        ml_ot["normalized_clips_dir"] = str(for_ncd)
        ml_ot["shot_timeline"][0] = {**ml_ot["shot_timeline"][0], "start_s": 2.5, "end_s": 5.0, "duration_s": 2.5, "trim_out_s": 2.5}
        for mode_abs in ("delete_master_abs", "forge_master_abs"):
            ml_try = copy.deepcopy(ml_ot)
            if mode_abs == "delete_master_abs":
                ml_try.pop("master_abs", None)
            else:
                ml_try["master_abs"] = str((tmp_path / "r4_h08_foreign" / "final_master_1080p.mp4").resolve())
            ml_p.write_text(json.dumps(ml_try), encoding="utf-8")
            res_h08 = EDL.validate_master_timeline_schema(ml_try, master_output_dir=proj / "MASTER_OUTPUT")
            assert res_h08["ok"] is False and any(m.get("reason") == "OPENING_TITLE_SLATE_UNTRUSTED_DIR" for m in res_h08["mismatches"]), mode_abs
            assert EP.build_effective_profile(proj)["gates"]["master_lock"]["status"] == "FAIL", mode_abs
            assert cli.main(["deliver", str(proj), "--strict-release"]) == 2, mode_abs
            assert "master lock" in capsys.readouterr().out, mode_abs
        ml_p.write_text(json.dumps(ml_d), encoding="utf-8")

        # R4-M03: model_first=False non-strict deliver without story_fact_audit or without edl_lock MUST set release_ready=False & EP=PARTIAL (never FAIL!)
        p_ns, m_ns, m_ns_sha = _setup_deliver_project(tmp_path / "r4_m03_ns", model_first=False, write_edl=False)
        srt_ns = p_ns / "MASTER_OUTPUT" / "final_master_1080p.srt"
        srt_ns.write_text("1\n00:00:00,000 --> 00:00:04,000\nLine.\n", encoding="utf-8")
        r_ns, a_ns = _valid_attestation(m_ns_sha, "MASTER_OUTPUT/final_master_1080p.srt", _sha256_file(srt_ns))
        (p_ns / DeliveryPackager.RIGHTS_LEDGER_NAME).write_text(json.dumps(r_ns), encoding="utf-8")
        (p_ns / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps(a_ns), encoding="utf-8")
        kit_ns = _materialize_fake_kit(p_ns / "MASTER_OUTPUT" / "DELIVERY_KIT")
        with patch.object(DeliveryPackager, "build_delivery_kit", return_value=dict(kit_ns)):
            assert cli.main(["deliver", str(p_ns)]) == 0
            out_ns = json.loads(capsys.readouterr().out)
            assert out_ns["release_ready"] is False
            assert EP.build_effective_profile(p_ns)["gates"]["delivery_release"]["status"] == "PARTIAL"

    # R4-M01: "The sound bridge was omitted" and "Mara never enters the hallway." MUST emit SEQ_CROSS_SCENE_UNMOTIVATED_JUMP!
    prev_m1 = {"shot_id": "S1", "scene_id": "SC01", "location": "LOC_OFFICE", "characters_present": ["CHAR_MARA"], "framing": "Medium Shot"}
    c_omit = {"shot_id": "S2", "scene_id": "SC02", "location": "LOC_HALL", "characters_present": ["CHAR_MARA"], "framing": "Medium Shot", "transition_motivation": "The sound bridge was omitted"}
    c_nev = {"shot_id": "S2", "scene_id": "SC02", "location": "LOC_HALL", "characters_present": ["CHAR_MARA"], "framing": "Medium Shot", "action_summary": "Mara never enters the hallway."}
    assert any("SEQ_CROSS_SCENE_UNMOTIVATED_JUMP" in x for x in SEQ.detect_pair_transition_issues(prev_m1, c_omit, strict_p1=True))
    assert any("SEQ_CROSS_SCENE_UNMOTIVATED_JUMP" in x for x in SEQ.detect_pair_transition_issues(prev_m1, c_nev, strict_p1=True))

    # R4-M02: Curly apostrophe "Mara won\u2019t ever open the door." and "Mara considers whether to open the door." REJECTED!
    bb_m2 = _minimal_bible(extra_rules={"scene_drama_contract_v1": True}, scene_drama={
        "SC01": {"objective": "Open door", "obstacle": "Lock", "audience_before": "Before.", "audience_after": "After."}
    })
    for inv_m2 in ("Mara won\u2019t ever open the door.", "Mara considers whether to open the door."):
        c_m2 = {f["code"] for f in DP.validate_scene_drama_contract([{"beat_id": "B1", "scene_id": "SC01", "scene_turn": True, "action_summary": inv_m2}], bb_m2)}
        assert "SCENE_PERCEPTIBLE_ACTION_INVISIBLE" in c_m2, inv_m2


# ==============================================================================
# Astra P1 R5 Finding Closure Suite (R5-H01..H05, R5-M01..M05)
# ==============================================================================


def test_astra_r5_h01_to_h05_and_m01_to_m05_counterexamples(lane_autopilot, tmp_path: Path, capsys):
    AP = lane_autopilot
    def _mk_ver(name: str, bible: dict, shots: list, *, beats: list | None = None) -> Path:
        p = tmp_path / name
        (p / "preprod" / "review").mkdir(parents=True)
        (p / "preprod" / "answers").mkdir(parents=True)
        bp = p / "story_bible.json"
        bp.write_text(json.dumps(bible), encoding="utf-8")
        beats_list = beats if beats is not None else [{"beat_id": "B001", "chapter_id": "CH01", "scene_id": "SC01", "location": "LOC_OFFICE", "characters_present": ["CHAR_MARA"], "framing": "Medium Shot", "action_summary": "Mara opens the ledger.", "opening_state": "At desk."}]
        (p / "beats.json").write_text(json.dumps(beats_list), encoding="utf-8")
        mp = p / "shots_manifest.json"
        mp.write_text(json.dumps({"shots": shots}), encoding="utf-8")
        lt, ah = [], {}
        for lens in ("continuity", "story_flow", "generability"):
            ap = p / "preprod" / "answers" / f"review_{lens}_CH01.json"
            ap.write_text(json.dumps({"lens": lens, "chapter_id": "CH01", "findings": []}), encoding="utf-8")
            lt.append({"lens": lens, "chapter_id": "CH01", "answer": str(ap)})
            ah[ap.name] = _sha256_file(ap)
        stp = p / "preprod" / "review" / "review_state.json"
        stp.write_text(json.dumps({"chapters": ["CH01"], "lens_tasks": lt}), encoding="utf-8")
        (p / RV.REPORT_FILE).write_text(json.dumps({
            "schema_version": "preprod/1",
            "checks_version": RV._checks_version(bible),
            "exit_code": 0, "keyframes_blocked": False, "lenses_verified": True,
            "summary": {"hard_open": 0, "warn": 0}, "findings": [],
            "reviewed_hashes": {
                "beats_sha256": _sha256_file(p / "beats.json"),
                "bible_sha256": _sha256_file(bp),
                "manifest_sha256": _sha256_file(mp),
                "review_state_sha256": _sha256_file(stp),
                "answers_sha256": ah,
            },
        }), encoding="utf-8")
        return p

    # R5-H01 + R5-M05: Deleting review_state.json OR adding a HARD to full-review continuity answer OR introducing a
    # deterministic code_checks HARD on an unverified beat (with UNCHANGED checks_version!) then running narrow verify_gate()
    # on B001 MUST keep keyframes blocked across RV, AP, and EP!
    bb_h1 = _minimal_bible(extra_rules={"review_s1_v1": True, "gap_g7_v1": True})
    beats_h1 = [
        {"beat_id": "B001", "chapter_id": "CH01", "scene_id": "SC01", "location": "LOC_OFFICE", "characters_present": ["CHAR_MARA"], "framing": "Medium Shot", "action_summary": "Mara opens ledger.", "opening_state": "At desk."},
        {"beat_id": "B002", "chapter_id": "CH01", "scene_id": "SC01", "location": "LOC_OFFICE", "characters_present": ["CHAR_MARA"], "framing": "Medium Close-Up", "action_summary": "Mara signs receipt.", "opening_state": "At desk."},
    ]
    comp_h1 = ScreenplayCompiler.compile_shots(bb_h1, beats_h1, audio_mode="native_drama", strict_bible=True)

    # (a) Delete review_state.json -> verify B001 -> STILL BLOCKED and reviewed_hashes IMMUTABLE (R6-M05)!
    p_delrs = _mk_ver("r5_h01_delrs", bb_h1, comp_h1["shots"], beats=beats_h1)
    orig_hashes_delrs = copy.deepcopy(json.loads((p_delrs / RV.REPORT_FILE).read_text(encoding="utf-8"))["reviewed_hashes"])
    (p_delrs / "preprod" / "review" / "review_state.json").unlink()
    (p_delrs / "preprod" / "answers" / "lens_patch_r01.json").write_text(json.dumps({"round": 1, "ops": [{"op": "set", "beat_id": "B001", "fields": {"opening_state": "At desk."}}]}), encoding="utf-8")
    st_d = RV.verify_prepare(p_delrs, 1)
    for t in st_d["tasks"]:
        Path(t["answer"]).write_text(json.dumps({"lens": t["lens"], "round": 1, "closed": [], "findings": []}), encoding="utf-8")
    RV.verify_gate(p_delrs, 1)
    rep_delrs_after = json.loads((p_delrs / RV.REPORT_FILE).read_text(encoding="utf-8"))
    assert rep_delrs_after["reviewed_hashes"] == orig_hashes_delrs
    assert rep_delrs_after["lenses_verified"] is False
    assert bool(RV.keyframes_block(p_delrs)) and bool(AP.keyframes_block(p_delrs))
    assert EP.build_effective_profile(p_delrs)["gates"]["preprod_review"]["status"] != "PASS"

    # (b) Inject HARD for B002 into full-review continuity answer -> verify B001 -> STILL BLOCKED and reviewed_hashes IMMUTABLE (R6-M05)!
    p_tamans = _mk_ver("r5_h01_tamans", bb_h1, comp_h1["shots"], beats=beats_h1)
    orig_hashes_tamans = copy.deepcopy(json.loads((p_tamans / RV.REPORT_FILE).read_text(encoding="utf-8"))["reviewed_hashes"])
    (p_tamans / "preprod" / "answers" / "review_continuity_CH01.json").write_text(json.dumps({
        "lens": "continuity", "chapter_id": "CH01",
        "findings": [{"beat_id": "B002", "severity": "HARD", "class": "TIME_OF_DAY_JUMP", "finding": "Injected hard"}],
    }), encoding="utf-8")
    (p_tamans / "preprod" / "answers" / "lens_patch_r01.json").write_text(json.dumps({"round": 1, "ops": [{"op": "set", "beat_id": "B001", "fields": {"opening_state": "At desk."}}]}), encoding="utf-8")
    st_t = RV.verify_prepare(p_tamans, 1)
    for t in st_t["tasks"]:
        Path(t["answer"]).write_text(json.dumps({"lens": t["lens"], "round": 1, "closed": [], "findings": []}), encoding="utf-8")
    RV.verify_gate(p_tamans, 1)
    rep_tamans_after = json.loads((p_tamans / RV.REPORT_FILE).read_text(encoding="utf-8"))
    assert rep_tamans_after["reviewed_hashes"] == orig_hashes_tamans
    assert rep_tamans_after["lenses_verified"] is False
    assert bool(RV.keyframes_block(p_tamans)) and bool(AP.keyframes_block(p_tamans))
    assert EP.build_effective_profile(p_tamans)["gates"]["preprod_review"]["status"] != "PASS"

    # (c) R5-M05: UNCHANGED checks_version, deterministic code_checks HARD (MUST_SHOW_UNSHOWN) introduced -> verify B001 -> MUST catch via full code_checks!
    bb_ms = _minimal_bible(extra_rules={"review_s1_v1": True, "gap_g7_v1": True})
    p_ms = _mk_ver("r5_m05_codechk", bb_ms, comp_h1["shots"], beats=beats_h1)
    bb_ms_bad = {**bb_ms, "must_show": ["a red pickup truck parked beside the barn"]}
    (p_ms / "story_bible.json").write_text(json.dumps(bb_ms_bad), encoding="utf-8")
    (p_ms / "preprod" / "answers" / "lens_patch_r01.json").write_text(json.dumps({"round": 1, "ops": [{"op": "set", "beat_id": "B001", "fields": {"opening_state": "At desk."}}]}), encoding="utf-8")
    st_ms = RV.verify_prepare(p_ms, 1)
    for t in st_ms["tasks"]:
        Path(t["answer"]).write_text(json.dumps({"lens": t["lens"], "round": 1, "closed": [], "findings": []}), encoding="utf-8")
    RV.verify_gate(p_ms, 1)
    rep_ms = json.loads((p_ms / RV.REPORT_FILE).read_text(encoding="utf-8"))
    assert rep_ms["keyframes_blocked"] is True
    assert any(f.get("class") == "MUST_SHOW_UNSHOWN" and f.get("severity") == "HARD" for f in rep_ms["findings"])
    assert bool(RV.keyframes_block(p_ms)) and bool(AP.keyframes_block(p_ms))

    # R5-H02: Post-cut causal gate catches malformed authored dep object, missing beat_id on authored dep, AND beat_id moved to dropped shot!
    bb_h2 = _minimal_bible()
    beats_h2_base = [
        {"beat_id": "B1", "chapter_id": "CH01", "scene_id": "SC01", "location": "LOC_OFFICE", "characters_present": ["CHAR_MARA"], "framing": "Medium Shot", "action_summary": "Mara opens ledger.", "opening_state": "At desk."},
        {"beat_id": "B2", "chapter_id": "CH01", "scene_id": "SC01", "location": "LOC_OFFICE", "characters_present": ["CHAR_MARA"], "framing": "Medium Close-Up", "action_summary": "Mara signs receipt.", "opening_state": "Open.", "requires_beat_id": "B1"},
    ]
    comp_h2 = ScreenplayCompiler.compile_shots(bb_h2, beats_h2_base, audio_mode="native_drama", strict_bible=True)
    for mode_h2 in ("malformed_authored", "missing_authored_bid", "moved_bid_to_dropped"):
        p_h2 = tmp_path / f"r5_h02_{mode_h2}"
        p_h2.mkdir()
        (p_h2 / "story_bible.json").write_text(json.dumps(bb_h2), encoding="utf-8")
        b_mut = copy.deepcopy(beats_h2_base)
        sh_mut = [{k: v for k, v in sh.items() if k != "requires_beat_id"} for sh in comp_h2["shots"]]
        if mode_h2 == "malformed_authored":
            b_mut[1]["requires_beat_id"] = {"bad": 1}
        elif mode_h2 == "missing_authored_bid":
            b_mut[1].pop("beat_id", None)
        else:
            sh_mut[0]["beat_id"] = "B2"
            sh_mut[1].pop("beat_id", None)
        (p_h2 / "beats.json").write_text(json.dumps(b_mut), encoding="utf-8")
        (p_h2 / "shots_manifest.json").write_text(json.dumps({"shots": sh_mut}), encoding="utf-8")
        (p_h2 / "verified_clips").mkdir()
        s2_id = sh_mut[1]["shot_id"]
        c2_p = p_h2 / "verified_clips" / f"{s2_id}.mp4"
        c2_p.write_bytes(b"clip-r5h02")
        fp2 = cli._render_fingerprint(cli.resolve_eval_shot(sh_mut[1], p_h2), False)
        (p_h2 / "qc_audit_report.json").write_text(json.dumps({
            "passed_clips": {s2_id: str(c2_p)},
            "render_fingerprints": {s2_id: fp2},
            "per_shot_qc": {s2_id: {"verdict": "PASS", "sha256": _sha256_file(c2_p), "fingerprint": fp2}},
        }), encoding="utf-8")
        with patch.object(MasterAssembler, "assemble_project") as mock_asm5:
            capsys.readouterr()
            assert cli.main(["assemble", str(p_h2), "--allow-missing"]) == 1, mode_h2
            assert "POST_CUT_CONTINUITY_BROKEN" in capsys.readouterr().out, mode_h2
            assert mock_asm5.call_count == 0, mode_h2

    # R5-H03, R5-H04, R5-M04 on strict delivery
    proj, m_mp4, m_sha = _setup_deliver_project(tmp_path / "r5_deliv", model_first=True)
    srt_p = proj / "MASTER_OUTPUT" / "final_master_1080p.srt"
    srt_p.write_text("1\n00:00:00,000 --> 00:00:04,000\nThe deadline is midnight.\n", encoding="utf-8")
    r_ok, a_ok = _valid_attestation(m_sha, "MASTER_OUTPUT/final_master_1080p.srt", _sha256_file(srt_p))
    (proj / DeliveryPackager.RIGHTS_LEDGER_NAME).write_text(json.dumps(r_ok), encoding="utf-8")
    (proj / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps(a_ok), encoding="utf-8")
    fsrc = proj / "source_original.fountain"
    fsrc.write_text("INT. OFFICE - NIGHT\n\nMARA\nThe deadline is midnight.\n", encoding="utf-8")
    b_d = json.loads((proj / "story_bible.json").read_text(encoding="utf-8"))
    b_d["source_script_path"] = str(fsrc)
    (proj / "story_bible.json").write_text(json.dumps(b_d), encoding="utf-8")
    ml_p = proj / "MASTER_OUTPUT" / "master_lock.json"
    ml_d = json.loads(ml_p.read_text(encoding="utf-8"))
    ml_d["super_log"] = [{"shot_id": "SHOT_001_CH01", "kind": "card", "text": "The deadline is midnight.", "t0_s": 0.0, "t1_s": 4.0}]
    ml_p.write_text(json.dumps(ml_d), encoding="utf-8")
    assert cli._master_story_fact_gate(proj, b_d, m_mp4)["ok"] is True
    kit_d = _materialize_fake_kit(proj / "MASTER_OUTPUT" / "DELIVERY_KIT")
    qc_orig_txt = (proj / "qc_audit_report.json").read_text(encoding="utf-8")
    qc_orig_doc = json.loads(qc_orig_txt)

    with (
        patch.object(MasterAssembler, "_probe_duration", return_value=5.0),
        patch.object(DeliveryPackager, "build_delivery_kit", return_value=dict(kit_d)),
    ):
        assert cli.main(["deliver", str(proj), "--strict-release"]) == 0
        capsys.readouterr()
        assert EP.build_effective_profile(proj)["gates"]["delivery_release"]["status"] == "PASS"

        # R5-H03: Delete QC, empty QC {}, scoped QC (PARTIAL), corrupt QC JSON -> ALL refused by strict CLI AND delivery_release=FAIL!
        qc_p = proj / "qc_audit_report.json"
        for tag_qc, qc_mut in (
            ("missing", None),
            ("empty", "{}"),
            ("scoped", json.dumps({**qc_orig_doc, "audit_scope": "chapter_1_only"})),
            ("corrupt", "{bad-json"),
        ):
            if qc_mut is None:
                qc_p.unlink()
            else:
                qc_p.write_text(qc_mut, encoding="utf-8")
            assert EP.build_effective_profile(proj)["gates"]["delivery_release"]["status"] == "FAIL", tag_qc
            assert cli.main(["deliver", str(proj), "--strict-release"]) == 2, tag_qc
            assert "qc_audit" in capsys.readouterr().out, tag_qc
        qc_p.write_text(qc_orig_txt, encoding="utf-8")

        # R5-H04: Duplicated deadline/dropped midnight, stripped fact identity, mixed real+SHOT_GHOST, and card missing midnight with refreshed master_lock_sha256 -> ALL FAIL!
        sfa_p = proj / "MASTER_OUTPUT" / "story_fact_audit.json"
        sfa_orig = json.loads(sfa_p.read_text(encoding="utf-8"))
        hi_rows = [f for f in sfa_orig["facts"] if f.get("severity") == "HIGH"]
        assert len(hi_rows) >= 2

        sfa_dup = copy.deepcopy(sfa_orig)
        sfa_dup["facts"] = [copy.deepcopy(hi_rows[0]), copy.deepcopy(hi_rows[0])]
        sfa_dup["facts_total"] = 2

        sfa_noid = copy.deepcopy(sfa_orig)
        sfa_noid["facts"] = [{"severity": "HIGH", "status": "CARRIED", "carriers": [{"shot_id": "SHOT_001_CH01", "field": "scene_card_overlay"}]} for _ in hi_rows]
        sfa_noid["facts_total"] = len(hi_rows)

        sfa_mix = copy.deepcopy(sfa_orig)
        for f in sfa_mix["facts"]:
            if f.get("severity") == "HIGH":
                f["carriers"] = [{"shot_id": "SHOT_001_CH01", "field": "scene_card_overlay"}, {"shot_id": "SHOT_GHOST", "field": "scene_card_overlay"}]

        for tag_sf, bad_sf in (("dup", sfa_dup), ("noid", sfa_noid), ("mix_ghost", sfa_mix)):
            sfa_p.write_text(json.dumps(bad_sf), encoding="utf-8")
            assert EP.build_effective_profile(proj)["gates"]["story_fact_audit"]["status"] == "FAIL", tag_sf
            assert EP.build_effective_profile(proj)["gates"]["delivery_release"]["status"] == "FAIL", tag_sf
            assert cli.main(["deliver", str(proj), "--strict-release"]) == 2, tag_sf
            assert "story_fact_audit" in capsys.readouterr().out, tag_sf

        # Card drops "midnight" + refreshes master_lock_sha256 on stale PASS report -> live recomputation catches missing HIGH!
        ml_drop = copy.deepcopy(ml_d)
        ml_drop["super_log"] = [{"shot_id": "SHOT_001_CH01", "kind": "card", "text": "The deadline is soon.", "t0_s": 0.0, "t1_s": 4.0}]
        ml_p.write_text(json.dumps(ml_drop), encoding="utf-8")
        sfa_refreshed_lock = {**sfa_orig, "master_lock_sha256": _sha256_file(ml_p)}
        sfa_p.write_text(json.dumps(sfa_refreshed_lock), encoding="utf-8")
        assert EP.build_effective_profile(proj)["gates"]["story_fact_audit"]["status"] == "FAIL"
        assert cli.main(["deliver", str(proj), "--strict-release"]) == 2
        assert "live recomputation" in capsys.readouterr().out
        ml_p.write_text(json.dumps(ml_d), encoding="utf-8")
        sfa_p.write_text(json.dumps(sfa_orig), encoding="utf-8")

        # R5-M04: Mixed valid + empty cue SRT AND .vtt with SRT syntax / missing WEBVTT header -> REFUSED!
        srt_mix = proj / "MASTER_OUTPUT" / "mixed_empty.srt"
        srt_mix.write_text("1\n00:00:00,000 --> 00:00:02,000\nValid line.\n\n2\n00:00:02,500 --> 00:00:04,000\n", encoding="utf-8")
        vtt_bad = proj / "MASTER_OUTPUT" / "fake.vtt"
        vtt_bad.write_text("1\n00:00:00,000 --> 00:00:02,000\nSRT syntax inside VTT.\n", encoding="utf-8")
        for sub_name, sub_p in (("MASTER_OUTPUT/mixed_empty.srt", srt_mix), ("MASTER_OUTPUT/fake.vtt", vtt_bad)):
            (proj / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps({
                **a_ok, "subtitles": {"burned_in_languages": [], "srt_path": sub_name, "srt_sha256": _sha256_file(sub_p)},
            }), encoding="utf-8")
            assert cli.main(["deliver", str(proj), "--strict-release"]) == 2, sub_name
            assert "valid SRT/VTT cue file" in capsys.readouterr().out, sub_name
        (proj / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps(a_ok), encoding="utf-8")

        # R5-H05 & R5-M05: Non-strict deliver with (a) isolated missing EDL (valid story_fact_audit + QC),
        # (b) incomplete story_fact_audit (missing gate_ok/master_sha256), and (c) kit missing poster_png -> NEVER claims release_ready=True!
        p_ns1, m_ns1, m_ns1_sha = _setup_deliver_project(tmp_path / "r5_m05_noedl", model_first=False, write_edl=False, write_qc=True)
        srt_ns1 = p_ns1 / "MASTER_OUTPUT" / "final_master_1080p.srt"
        srt_ns1.write_text("1\n00:00:00,000 --> 00:00:04,000\nLine.\n", encoding="utf-8")
        r_ns1, a_ns1 = _valid_attestation(m_ns1_sha, "MASTER_OUTPUT/final_master_1080p.srt", _sha256_file(srt_ns1))
        (p_ns1 / DeliveryPackager.RIGHTS_LEDGER_NAME).write_text(json.dumps(r_ns1), encoding="utf-8")
        (p_ns1 / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps(a_ns1), encoding="utf-8")
        (p_ns1 / "MASTER_OUTPUT" / "story_fact_audit.json").write_text(json.dumps({
            "verification_status": "PASS", "missing_high": 0, "asr_unverified_shots": [],
            "unreadable": [], "unreadable_high": 0, "gate_errors": {}, "gate_ok": True,
            "plan_only": False, "master_mp4": m_ns1.name, "master_sha256": m_ns1_sha,
            "master_lock_sha256": _sha256_file(p_ns1 / "MASTER_OUTPUT" / "master_lock.json"),
        }), encoding="utf-8")
        kit_ns1 = _materialize_fake_kit(p_ns1 / "MASTER_OUTPUT" / "DELIVERY_KIT")
        with patch.object(DeliveryPackager, "build_delivery_kit", return_value=dict(kit_ns1)):
            assert cli.main(["deliver", str(p_ns1)]) == 0
            out_ns1 = json.loads(capsys.readouterr().out)
            assert out_ns1["release_ready"] is False
            assert EP.build_effective_profile(p_ns1)["gates"]["delivery_release"]["status"] == "PARTIAL"

        p_ns2, m_ns2, m_ns2_sha = _setup_deliver_project(tmp_path / "r5_h05_incomp", model_first=False, write_edl=True, write_qc=True)
        srt_ns2 = p_ns2 / "MASTER_OUTPUT" / "final_master_1080p.srt"
        srt_ns2.write_text("1\n00:00:00,000 --> 00:00:04,000\nLine.\n", encoding="utf-8")
        r_ns2, a_ns2 = _valid_attestation(m_ns2_sha, "MASTER_OUTPUT/final_master_1080p.srt", _sha256_file(srt_ns2))
        (p_ns2 / DeliveryPackager.RIGHTS_LEDGER_NAME).write_text(json.dumps(r_ns2), encoding="utf-8")
        (p_ns2 / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps(a_ns2), encoding="utf-8")
        (p_ns2 / "MASTER_OUTPUT" / "story_fact_audit.json").write_text(json.dumps({"verification_status": "PASS", "missing_high": 0}), encoding="utf-8")
        kit_ns2 = _materialize_fake_kit(p_ns2 / "MASTER_OUTPUT" / "DELIVERY_KIT")
        with patch.object(DeliveryPackager, "build_delivery_kit", return_value=dict(kit_ns2)):
            assert cli.main(["deliver", str(p_ns2)]) == 0
            out_ns2 = json.loads(capsys.readouterr().out)
            assert out_ns2["release_ready"] is False
            assert EP.build_effective_profile(p_ns2)["gates"]["delivery_release"]["status"] == "PARTIAL"
        # Kit missing poster_png -> NEVER claims release_ready=True!
        kit_noposter = {k: v for k, v in kit_ns2.items() if k != "poster_png"}
        (p_ns2 / "MASTER_OUTPUT" / "story_fact_audit.json").write_text(json.dumps({
            "verification_status": "PASS", "missing_high": 0, "asr_unverified_shots": [],
            "unreadable": [], "unreadable_high": 0, "gate_errors": {}, "gate_ok": True,
            "plan_only": False, "master_mp4": m_ns2.name, "master_sha256": m_ns2_sha,
            "master_lock_sha256": _sha256_file(p_ns2 / "MASTER_OUTPUT" / "master_lock.json"),
        }), encoding="utf-8")
        with patch.object(DeliveryPackager, "build_delivery_kit", return_value=kit_noposter):
            assert cli.main(["deliver", str(p_ns2)]) == 0
            assert json.loads(capsys.readouterr().out)["release_ready"] is False

    # R5-M01: Internal conflict inside route_init.json (target_s=7 vs target_minutes=5) -> TARGET_CONFLICT on RV, AP, EP, and route-init --write!
    sh_7 = [{"shot_id": "S1", "chapter_id": "CH01", "duration_s": 10.0, "target_trim_duration_s": 7.0}]
    p_ic = _mk_ver("r5_m01_ic", _minimal_bible(), sh_7)
    (p_ic / "route_init.json").write_text(json.dumps({"target": {"target_s": 7.0, "target_minutes": 5.0}}), encoding="utf-8")
    assert cli.main(["route-init", str(p_ic), "--write"]) == 2
    assert "TARGET_CONFLICT" in capsys.readouterr().out
    assert "TARGET_CONFLICT" in RV.keyframes_block(p_ic)
    assert "TARGET_CONFLICT" in AP.keyframes_block(p_ic)
    assert EP.build_effective_profile(p_ic)["gates"]["runtime_budget"]["status"] == "FAIL"

    # R5-M02: Cancelled/rejected transition motivations & imagined arrival rejected!
    prev_m2 = {"shot_id": "S1", "scene_id": "SC01", "location": "LOC_OFFICE", "characters_present": ["CHAR_MARA"], "framing": "Medium Shot"}
    for mot_m2 in ("The sound bridge was cancelled", "A sound bridge was rejected"):
        c_m2 = {"shot_id": "S2", "scene_id": "SC02", "location": "LOC_HALL", "characters_present": ["CHAR_MARA"], "framing": "Medium Shot", "transition_motivation": mot_m2}
        assert any("SEQ_CROSS_SCENE_UNMOTIVATED_JUMP" in x for x in SEQ.detect_pair_transition_issues(prev_m2, c_m2, strict_p1=True)), mot_m2
    c_img = {"shot_id": "S2", "scene_id": "SC02", "location": "LOC_HALL", "characters_present": ["CHAR_MARA"], "framing": "Medium Shot", "action_summary": "Mara only imagines she enters the hallway."}
    assert any("SEQ_CROSS_SCENE_UNMOTIVATED_JUMP" in x for x in SEQ.detect_pair_transition_issues(prev_m2, c_img, strict_p1=True))

    # R5-M03: Unsure / no intention / refuses to open rejected while concrete actions still pass!
    bb_m3 = _minimal_bible(extra_rules={"scene_drama_contract_v1": True}, scene_drama={
        "SC01": {"objective": "Open door", "obstacle": "Lock", "audience_before": "Before.", "audience_after": "After."}
    })
    for inv_m3 in (
        "Mara is unsure whether to open the door.",
        "Mara has no intention to open the door.",
        "Mara refuses to open the door.",
    ):
        c_m3 = {f["code"] for f in DP.validate_scene_drama_contract([{"beat_id": "B1", "scene_id": "SC01", "scene_turn": True, "action_summary": inv_m3}], bb_m3)}
        assert "SCENE_PERCEPTIBLE_ACTION_INVISIBLE" in c_m3, inv_m3
    assert DP.validate_scene_drama_contract([{"beat_id": "B1", "scene_id": "SC01", "scene_turn": True, "action_summary": "The clerk signs the form."}], bb_m3) == []


# ==============================================================================
# Astra P1 R6 Finding Closure Suite (R6-H01..H05, R6-M01..M05)
# ==============================================================================


def test_astra_r6_h01_to_h05_and_m01_to_m05_counterexamples(lane_autopilot, tmp_path: Path, capsys):
    AP = lane_autopilot
    def _mk_full_rev(name: str, bible: dict, beats: list) -> Path:
        p = tmp_path / name
        (p / "preprod" / "review").mkdir(parents=True)
        (p / "preprod" / "answers").mkdir(parents=True)
        bp = p / "story_bible.json"
        bp.write_text(json.dumps(bible), encoding="utf-8")
        (p / "beats.json").write_text(json.dumps(beats), encoding="utf-8")
        comp = ScreenplayCompiler.compile_shots(bible, beats, audio_mode="native_drama", strict_bible=True)
        ratings = P.rate_manifest(comp, bible)
        for sh_r in comp["shots"]:
            sh_r["generability"] = ratings[sh_r["shot_id"]]
        assert [r for r in RV.code_checks(beats, bible, comp) if r.get("severity") == "HARD"] == []
        mp = p / "shots_manifest.json"
        mp.write_text(json.dumps({"shots": comp["shots"]}), encoding="utf-8")
        lt, ah = [], {}
        for lens in ("continuity", "story_flow", "generability"):
            ap = p / "preprod" / "answers" / f"review_{lens}_CH01.json"
            ap.write_text(json.dumps({"lens": lens, "chapter_id": "CH01", "findings": []}), encoding="utf-8")
            lt.append({"lens": lens, "chapter_id": "CH01", "answer": str(ap)})
            ah[ap.name] = _sha256_file(ap)
        stp = p / "preprod" / "review" / "review_state.json"
        stp.write_text(json.dumps({
            "chapters": ["CH01"],
            "lens_tasks": lt,
            "chapter_hashes": RV._chapter_keys(beats),
            "bible_hash": RV._bible_key(bible),
            "manifest_sha256": _sha256_file(mp),
        }), encoding="utf-8")
        rev_h = {
            "beats_sha256": _sha256_file(p / "beats.json"),
            "bible_sha256": _sha256_file(bp),
            "manifest_sha256": _sha256_file(mp),
            "review_state_sha256": _sha256_file(stp),
            "answers_sha256": ah,
        }
        (p / RV.REPORT_FILE).write_text(json.dumps({
            "schema_version": "preprod/1",
            "checks_version": RV._checks_version(bible),
            "exit_code": 0, "keyframes_blocked": False, "lenses_verified": True,
            "summary": {"hard_open": 0, "warn": 0}, "findings": [],
            "full_review_hashes": rev_h,
            "reviewed_hashes": rev_h,
        }), encoding="utf-8")
        return p

    # R6-H01 + R6-M05: Editing unverified B005 outside review_gate() and running narrow verify_gate() on B001
    # MUST keep keyframes BLOCKED across RV, AP, and EP, and MUST NOT overwrite reviewed_hashes!
    bb_r6 = _minimal_bible(extra_rules={"review_s1_v1": True, "gap_g7_v1": True})
    beats_5 = [
        {"beat_id": f"B00{i}", "chapter_id": "CH01", "scene_id": "SC01", "location": "LOC_OFFICE",
         "characters_present": ["CHAR_MARA"], "framing": "Medium Shot", "gaze": "looking screen-right",
         "action_summary": "Mara stands motionless beside the wooden desk.", "opening_state": "Mara stands at the desk."}
        for i in range(1, 6)
    ]
    p_h01 = _mk_full_rev("r6_h01_b005", bb_r6, beats_5)
    assert RV.keyframes_block(p_h01) == "" and AP.keyframes_block(p_h01) == ""
    assert EP.build_effective_profile(p_h01)["gates"]["preprod_review"]["status"] == "PASS"
    orig_h01_hashes = copy.deepcopy(json.loads((p_h01 / RV.REPORT_FILE).read_text(encoding="utf-8"))["reviewed_hashes"])

    beats_5_mut = copy.deepcopy(beats_5)
    beats_5_mut[4]["opening_state"] = "In a different city, alone at midnight."
    (p_h01 / "beats.json").write_text(json.dumps(beats_5_mut), encoding="utf-8")
    assert RV._stale_chapters(json.loads((p_h01 / "preprod" / "review" / "review_state.json").read_text(encoding="utf-8")), beats_5_mut, bb_r6, manifest_sha=_sha256_file(p_h01 / "shots_manifest.json")) == ["CH01"]
    assert bool(RV.keyframes_block(p_h01)) and bool(AP.keyframes_block(p_h01))
    assert EP.build_effective_profile(p_h01)["gates"]["preprod_review"]["status"] == "FAIL"

    (p_h01 / "preprod" / "answers" / "lens_patch_r01.json").write_text(json.dumps({"round": 1, "ops": [{"op": "set", "beat_id": "B001", "fields": {"opening_state": "Mara stands at the desk."}}]}), encoding="utf-8")
    st_h01 = RV.verify_prepare(p_h01, 1, ["B001"])
    for t in st_h01["tasks"]:
        Path(t["answer"]).write_text(json.dumps({"lens": t["lens"], "round": 1, "closed": [], "findings": []}), encoding="utf-8")
    RV.verify_gate(p_h01, 1, ["B001"])
    rep_h01_after = json.loads((p_h01 / RV.REPORT_FILE).read_text(encoding="utf-8"))
    assert rep_h01_after["keyframes_blocked"] is True
    assert rep_h01_after["lenses_verified"] is False
    assert rep_h01_after["reviewed_hashes"] == orig_h01_hashes
    assert bool(RV.keyframes_block(p_h01)) and bool(AP.keyframes_block(p_h01))
    assert EP.build_effective_profile(p_h01)["gates"]["preprod_review"]["status"] != "PASS"

    # R6-H02: Valid round-1 narrow verify -> delete review_state.json + all 3 chapter answers + reviewed_hashes
    # + add unshown must_show -> round-2 narrow verify on B001 MUST catch MUST_SHOW_UNSHOWN & BLOCK RV/AP/EP!
    p_h02 = _mk_full_rev("r6_h02_wipe", bb_r6, beats_5)
    (p_h02 / "preprod" / "answers" / "lens_patch_r01.json").write_text(json.dumps({"round": 1, "ops": [{"op": "set", "beat_id": "B001", "fields": {"opening_state": "Mara stands at the desk."}}]}), encoding="utf-8")
    st_r1 = RV.verify_prepare(p_h02, 1, ["B001"])
    for t in st_r1["tasks"]:
        Path(t["answer"]).write_text(json.dumps({"lens": t["lens"], "round": 1, "closed": [], "findings": []}), encoding="utf-8")
    RV.verify_gate(p_h02, 1, ["B001"])
    assert RV.keyframes_block(p_h02) == "" and AP.keyframes_block(p_h02) == ""
    assert EP.build_effective_profile(p_h02)["gates"]["preprod_review"]["status"] == "PASS"

    (p_h02 / "preprod" / "review" / "review_state.json").unlink()
    for p_ans in (p_h02 / "preprod" / "answers").glob("review_*_CH01.json"):
        p_ans.unlink()
    rep_r1 = json.loads((p_h02 / RV.REPORT_FILE).read_text(encoding="utf-8"))
    rep_r1.pop("reviewed_hashes", None)
    rep_r1.pop("full_review_hashes", None)
    (p_h02 / RV.REPORT_FILE).write_text(json.dumps(rep_r1), encoding="utf-8")
    bb_h02_ms = {**bb_r6, "must_show": ["a red rescue helicopter parked on the gravel roof"]}
    (p_h02 / "story_bible.json").write_text(json.dumps(bb_h02_ms), encoding="utf-8")
    st_r2 = RV.verify_prepare(p_h02, 2, ["B001"])
    for t in st_r2["tasks"]:
        Path(t["answer"]).write_text(json.dumps({"lens": t["lens"], "round": 2, "closed": [], "findings": []}), encoding="utf-8")
    RV.verify_gate(p_h02, 2, ["B001"])
    rep_r2 = json.loads((p_h02 / RV.REPORT_FILE).read_text(encoding="utf-8"))
    assert rep_r2["keyframes_blocked"] is True and rep_r2["lenses_verified"] is False
    assert any(f.get("class") == "MUST_SHOW_UNSHOWN" and f.get("severity") == "HARD" and f.get("status") == "open" for f in rep_r2["findings"])
    assert bool(RV.keyframes_block(p_h02)) and bool(AP.keyframes_block(p_h02))
    assert EP.build_effective_profile(p_h02)["gates"]["preprod_review"]["status"] != "PASS"

    # R6-H03: Cross-swapping valid B1/B2 beat_ids across dropped & surviving shots (even if reordered) OR
    # appending duplicate authored B2 without dependency MUST REFUSE assembly (mock assembler 0 calls)!
    bb_h03 = _minimal_bible()
    beats_h03 = [
        {"beat_id": "B1", "chapter_id": "CH01", "scene_id": "SC01", "location": "LOC_OFFICE", "characters_present": ["CHAR_MARA"], "framing": "Medium Shot", "action_summary": "Mara opens ledger.", "opening_state": "At desk."},
        {"beat_id": "B2", "chapter_id": "CH01", "scene_id": "SC01", "location": "LOC_OFFICE", "characters_present": ["CHAR_MARA"], "framing": "Medium Close-Up", "action_summary": "Mara signs receipt.", "opening_state": "Open.", "requires_beat_id": "B1"},
    ]
    comp_h03 = ScreenplayCompiler.compile_shots(bb_h03, beats_h03, audio_mode="native_drama", strict_bible=True)
    for mode_h03 in ("swap_bids", "swap_and_reverse", "dup_authored_b2"):
        p_c3 = tmp_path / f"r6_h03_{mode_h03}"
        p_c3.mkdir()
        (p_c3 / "story_bible.json").write_text(json.dumps(bb_h03), encoding="utf-8")
        b_c3 = copy.deepcopy(beats_h03)
        sh_c3 = [{k: v for k, v in sh.items() if k != "requires_beat_id"} for sh in comp_h03["shots"]]
        surviving_sh = sh_c3[1]
        if mode_h03 == "swap_bids":
            sh_c3[0]["beat_id"] = "B2"
            sh_c3[1]["beat_id"] = "B1"
        elif mode_h03 == "swap_and_reverse":
            sh_c3[0]["beat_id"] = "B2"
            sh_c3[1]["beat_id"] = "B1"
            sh_c3 = [sh_c3[1], sh_c3[0]]
            surviving_sh = sh_c3[0]
        else:
            b_c3.append({"beat_id": "B2", "chapter_id": "CH01", "scene_id": "SC01", "location": "LOC_OFFICE", "characters_present": ["CHAR_MARA"], "framing": "Medium Close-Up", "action_summary": "Mara signs receipt.", "opening_state": "Open."})
        (p_c3 / "beats.json").write_text(json.dumps(b_c3), encoding="utf-8")
        (p_c3 / "shots_manifest.json").write_text(json.dumps({"shots": sh_c3}), encoding="utf-8")
        (p_c3 / "verified_clips").mkdir()
        s_keep_id = surviving_sh["shot_id"]
        c_keep_p = p_c3 / "verified_clips" / f"{s_keep_id}.mp4"
        c_keep_p.write_bytes(b"clip-r6h03")
        fp_keep = cli._render_fingerprint(cli.resolve_eval_shot(surviving_sh, p_c3), False)
        (p_c3 / "qc_audit_report.json").write_text(json.dumps({
            "passed_clips": {s_keep_id: str(c_keep_p)},
            "render_fingerprints": {s_keep_id: fp_keep},
            "per_shot_qc": {s_keep_id: {"verdict": "PASS", "sha256": _sha256_file(c_keep_p), "fingerprint": fp_keep}},
        }), encoding="utf-8")
        with patch.object(MasterAssembler, "assemble_project") as mock_asm6:
            capsys.readouterr()
            assert cli.main(["assemble", str(p_c3), "--allow-missing"]) == 1, mode_h03
            assert "POST_CUT_CONTINUITY_BROKEN" in capsys.readouterr().out, mode_h03
            assert mock_asm6.call_count == 0, mode_h03

    # R6-H04, R6-H05, R6-M01, R6-M02, R6-M03 on strict delivery & QC
    proj, m_mp4, m_sha = _setup_deliver_project(tmp_path / "r6_deliv", model_first=True)
    srt_p = proj / "MASTER_OUTPUT" / "final_master_1080p.srt"
    srt_p.write_text("1\n00:00:00,000 --> 00:00:04,000\nThe deadline is midnight.\n", encoding="utf-8")
    r_ok, a_ok = _valid_attestation(m_sha, "MASTER_OUTPUT/final_master_1080p.srt", _sha256_file(srt_p))
    (proj / DeliveryPackager.RIGHTS_LEDGER_NAME).write_text(json.dumps(r_ok), encoding="utf-8")
    (proj / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps(a_ok), encoding="utf-8")
    fsrc = proj / "source_original.fountain"
    fsrc_txt = "INT. OFFICE - NIGHT\n\nMARA\nThe deadline is midnight.\n"
    fsrc.write_text(fsrc_txt, encoding="utf-8")
    b_d = json.loads((proj / "story_bible.json").read_text(encoding="utf-8"))
    b_d["source_script_path"] = str(fsrc)
    (proj / "story_bible.json").write_text(json.dumps(b_d), encoding="utf-8")
    ml_p = proj / "MASTER_OUTPUT" / "master_lock.json"
    ml_d = json.loads(ml_p.read_text(encoding="utf-8"))
    ml_d["super_log"] = [{"shot_id": "SHOT_001_CH01", "kind": "card", "text": "The deadline is midnight.", "t0_s": 0.0, "t1_s": 4.0}]
    ml_p.write_text(json.dumps(ml_d), encoding="utf-8")
    assert cli._master_story_fact_gate(proj, b_d, m_mp4)["ok"] is True
    kit_d = _materialize_fake_kit(proj / "MASTER_OUTPUT" / "DELIVERY_KIT")
    sfa_p = proj / "MASTER_OUTPUT" / "story_fact_audit.json"
    sfa_orig = json.loads(sfa_p.read_text(encoding="utf-8"))
    qc_p = proj / "qc_audit_report.json"
    qc_orig_doc = json.loads(qc_p.read_text(encoding="utf-8"))

    with (
        patch.object(MasterAssembler, "_probe_duration", return_value=5.0),
        patch.object(DeliveryPackager, "build_delivery_kit", return_value=dict(kit_d)),
    ):
        assert cli.main(["deliver", str(proj), "--strict-release"]) == 0
        capsys.readouterr()

        # R6-H04: Delete Fountain file AND delete source_sha256 (with original card AND with card dropping midnight + refreshed lock sha) -> BOTH FAIL!
        fsrc.unlink()
        sfa_no_src = {k: v for k, v in sfa_orig.items() if k != "source_sha256"}
        sfa_p.write_text(json.dumps(sfa_no_src), encoding="utf-8")
        assert EP.build_effective_profile(proj)["gates"]["story_fact_audit"]["status"] == "FAIL"
        assert EP.build_effective_profile(proj)["gates"]["delivery_release"]["status"] == "FAIL"
        assert cli.main(["deliver", str(proj), "--strict-release"]) == 2
        assert "source" in capsys.readouterr().out.lower()

        ml_drop_mid = {**ml_d, "super_log": [{"shot_id": "SHOT_001_CH01", "kind": "card", "text": "The deadline is soon.", "t0_s": 0.0, "t1_s": 4.0}]}
        ml_p.write_text(json.dumps(ml_drop_mid), encoding="utf-8")
        sfa_p.write_text(json.dumps({**sfa_no_src, "master_lock_sha256": _sha256_file(ml_p)}), encoding="utf-8")
        assert EP.build_effective_profile(proj)["gates"]["story_fact_audit"]["status"] == "FAIL"
        assert EP.build_effective_profile(proj)["gates"]["delivery_release"]["status"] == "FAIL"
        assert cli.main(["deliver", str(proj), "--strict-release"]) == 2
        capsys.readouterr()
        fsrc.write_text(fsrc_txt, encoding="utf-8")
        ml_p.write_text(json.dumps(ml_d), encoding="utf-8")
        sfa_p.write_text(json.dumps(sfa_orig), encoding="utf-8")

        # R6-M01: (a) text="deadline" + stem="midnight", (b) fake readable_insert carrier, (c) MEDIUM SHOT_GHOST carrier -> ALL FAIL!
        sfa_text_stem = copy.deepcopy(sfa_orig)
        for f in sfa_text_stem["facts"]:
            if f.get("stem") == "midnight":
                f["text"] = "deadline"
        sfa_fake_ins = copy.deepcopy(sfa_orig)
        for f in sfa_fake_ins["facts"]:
            if f.get("severity") == "HIGH":
                f["carriers"] = [{"shot_id": "SHOT_001_CH01", "field": "readable_insert"}]
        sfa_med_ghost = copy.deepcopy(sfa_orig)
        sfa_med_ghost["facts"].append({
            "kind": "NUMBER", "text": "42", "value": 42.0, "unit": "count", "severity": "MEDIUM",
            "status": "CARRIED", "shot_id": "SHOT_001_CH01", "carriers": [{"shot_id": "SHOT_GHOST", "field": "dialogue"}],
        })
        sfa_med_ghost["facts_total"] = len(sfa_med_ghost["facts"])
        for tag_m1, mut_m1 in (("text_stem", sfa_text_stem), ("fake_insert", sfa_fake_ins), ("med_ghost", sfa_med_ghost)):
            sfa_p.write_text(json.dumps(mut_m1), encoding="utf-8")
            assert EP.build_effective_profile(proj)["gates"]["story_fact_audit"]["status"] == "FAIL", tag_m1
            assert EP.build_effective_profile(proj)["gates"]["delivery_release"]["status"] == "FAIL", tag_m1
            assert cli.main(["deliver", str(proj), "--strict-release"]) == 2, tag_m1
            assert "story_fact_audit" in capsys.readouterr().out, tag_m1
        sfa_p.write_text(json.dumps(sfa_orig), encoding="utf-8")

        # R6-H05: Boolean approved_by=True rejected as QC reviewer identity, while string reviewer passes!
        c1_sha = qc_orig_doc["per_shot_qc"]["SHOT_001_CH01"]["sha256"]
        fp_d0 = qc_orig_doc["render_fingerprints"]["SHOT_001_CH01"]
        qc_bool_rev = {
            **qc_orig_doc,
            "per_shot_qc": {
                "SHOT_001_CH01": {
                    "verdict": "PASS", "original_qc_verdict": "REJECT", "selected_by": "promote-take",
                    "sha256": c1_sha, "copy_sha256": c1_sha, "fingerprint": fp_d0,
                    "pin": {"allow_qc_reject": True, "why": "usable window", "trim_in_s": 0.0, "trim_out_s": 5.0, "approved_by": True},
                }
            },
        }
        qc_p.write_text(json.dumps(qc_bool_rev), encoding="utf-8")
        assert EP.build_effective_profile(proj)["gates"]["qc_audit"]["status"] == "FAIL"
        assert EP.build_effective_profile(proj)["gates"]["delivery_release"]["status"] == "FAIL"
        assert cli.main(["deliver", str(proj), "--strict-release"]) == 2
        assert "qc_audit" in capsys.readouterr().out

        qc_str_rev = copy.deepcopy(qc_bool_rev)
        qc_str_rev["per_shot_qc"]["SHOT_001_CH01"]["pin"]["approved_by"] = "lead_editor"
        qc_p.write_text(json.dumps(qc_str_rev), encoding="utf-8")
        assert EP.build_effective_profile(proj)["gates"]["qc_audit"]["status"] == "PASS"
        assert cli.main(["deliver", str(proj), "--strict-release"]) == 0
        capsys.readouterr()

        # R6-M03: failed_or_missing=True returns structured FAIL / non-zero exit (NEVER TypeError!)
        qc_p.write_text(json.dumps({**qc_orig_doc, "failed_or_missing": True}), encoding="utf-8")
        ep_fom = EP.build_effective_profile(proj)["gates"]
        assert ep_fom["qc_audit"]["status"] == "FAIL" and ep_fom["delivery_release"]["status"] == "FAIL"
        assert cli.main(["deliver", str(proj), "--strict-release"]) == 2
        assert "qc_audit" in capsys.readouterr().out
        assert cli.main(["assemble", str(proj)]) == 1
        assert "QC_VERDICT_CONTRADICTION" in capsys.readouterr().out
        qc_p.write_text(json.dumps(qc_orig_doc), encoding="utf-8")

        # R6-M02: .vtt with only NOTE block fake timestamp AND .srt with 2nd cue using single-arrow -> BOTH REFUSED!
        vtt_note = proj / "MASTER_OUTPUT" / "note_only.vtt"
        vtt_note.write_text("WEBVTT\n\nNOTE\n00:00:00.000 --> 00:00:04.000\nComment timestamp only.\n", encoding="utf-8")
        srt_arrow = proj / "MASTER_OUTPUT" / "bad_second_arrow.srt"
        srt_arrow.write_text("1\n00:00:00,000 --> 00:00:02,000\nFirst cue.\n\n2\n00:00:02,500 -> 00:00:04,000\nBad arrow.\n", encoding="utf-8")
        for sub_rel, sub_f in (("MASTER_OUTPUT/note_only.vtt", vtt_note), ("MASTER_OUTPUT/bad_second_arrow.srt", srt_arrow)):
            (proj / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps({
                **a_ok, "subtitles": {"burned_in_languages": [], "srt_path": sub_rel, "srt_sha256": _sha256_file(sub_f)},
            }), encoding="utf-8")
            assert cli.main(["deliver", str(proj), "--strict-release"]) == 2, sub_rel
            assert "valid SRT/VTT cue file" in capsys.readouterr().out, sub_rel
        (proj / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps(a_ok), encoding="utf-8")

    # R6-M04: "Mara enters the hallway." + unrelated negation in narration/opening_state MUST PASS (zero false positive!),
    # while negated arrival in the same clause MUST STILL FAIL!
    prev_m4 = {"shot_id": "S1", "scene_id": "SC01", "location": "LOC_OFFICE", "characters_present": ["CHAR_MARA"], "framing": "Medium Shot"}
    for extra_m4 in (
        {"narration": "She refuses to speak."},
        {"opening_state": "The windows are blocked."},
        {"narration": "She refuses to speak.", "opening_state": "The windows are blocked."},
    ):
        curr_ok_m4 = {
            "shot_id": "S2", "scene_id": "SC02", "location": "LOC_HALL",
            "characters_present": ["CHAR_MARA"], "framing": "Medium Shot",
            "action_summary": "Mara enters the hallway.",
            **extra_m4,
        }
        assert not any("SEQ_CROSS_SCENE_UNMOTIVATED_JUMP" in x for x in SEQ.detect_pair_transition_issues(prev_m4, curr_ok_m4, strict_p1=True)), extra_m4
    for neg_arr in ("Mara never enters the hallway.", "Mara refuses to enter the hallway."):
        curr_bad_m4 = {
            "shot_id": "S2", "scene_id": "SC02", "location": "LOC_HALL",
            "characters_present": ["CHAR_MARA"], "framing": "Medium Shot",
            "action_summary": neg_arr,
        }
        assert any("SEQ_CROSS_SCENE_UNMOTIVATED_JUMP" in x for x in SEQ.detect_pair_transition_issues(prev_m4, curr_bad_m4, strict_p1=True)), neg_arr


# ==============================================================================
# Astra P1 R7 Finding Closure Suite (R7-H01..H05, R7-M01..M06)
# ==============================================================================


def test_astra_r7_h01_to_h05_and_m01_to_m06_counterexamples(lane_autopilot, tmp_path: Path, capsys):
    AP = lane_autopilot
    def _mk_full_rev_r7(name: str, bible: dict, beats: list) -> Path:
        p = tmp_path / name
        (p / "preprod" / "review").mkdir(parents=True)
        (p / "preprod" / "answers").mkdir(parents=True)
        bp = p / "story_bible.json"
        bp.write_text(json.dumps(bible), encoding="utf-8")
        (p / "beats.json").write_text(json.dumps(beats), encoding="utf-8")
        comp = ScreenplayCompiler.compile_shots(bible, beats, audio_mode="native_drama", strict_bible=True)
        ratings = P.rate_manifest(comp, bible)
        for sh_r in comp["shots"]:
            sh_r["generability"] = ratings[sh_r["shot_id"]]
        assert [r for r in RV.code_checks(beats, bible, comp) if r.get("severity") == "HARD"] == []
        mp = p / "shots_manifest.json"
        mp.write_text(json.dumps({"shots": comp["shots"]}), encoding="utf-8")
        lt, ah = [], {}
        for lens in ("continuity", "story_flow", "generability"):
            ap = p / "preprod" / "answers" / f"review_{lens}_CH01.json"
            ap.write_text(json.dumps({"lens": lens, "chapter_id": "CH01", "findings": []}), encoding="utf-8")
            lt.append({"lens": lens, "chapter_id": "CH01", "answer": str(ap)})
            ah[ap.name] = _sha256_file(ap)
        stp = p / "preprod" / "review" / "review_state.json"
        stp.write_text(json.dumps({
            "chapters": ["CH01"],
            "lens_tasks": lt,
            "chapter_hashes": RV._chapter_keys(beats),
            "bible_hash": RV._bible_key(bible),
            "manifest_sha256": _sha256_file(mp),
        }), encoding="utf-8")
        rev_h = {
            "beats_sha256": _sha256_file(p / "beats.json"),
            "bible_sha256": _sha256_file(bp),
            "manifest_sha256": _sha256_file(mp),
            "review_state_sha256": _sha256_file(stp),
            "answers_sha256": ah,
        }
        (p / RV.REPORT_FILE).write_text(json.dumps({
            "schema_version": "preprod/1",
            "checks_version": RV._checks_version(bible),
            "exit_code": 0, "keyframes_blocked": False, "lenses_verified": True,
            "summary": {"hard_open": 0, "warn": 0}, "findings": [],
            "full_review_hashes": copy.deepcopy(rev_h),
            "reviewed_hashes": copy.deepcopy(rev_h),
        }), encoding="utf-8")
        return p

    bb_r7 = _minimal_bible(extra_rules={"review_s1_v1": True, "gap_g7_v1": True})
    beats_r7 = [
        {"beat_id": f"B00{i}", "chapter_id": "CH01", "scene_id": "SC01", "location": "LOC_OFFICE",
         "characters_present": ["CHAR_MARA"], "framing": "Medium Shot", "gaze": "looking screen-right",
         "action_summary": "Mara stands motionless beside the wooden desk.", "opening_state": "Mara stands at the desk."}
        for i in range(1, 6)
    ]

    # R7-H01: Injecting a HARD finding on B005 into review_continuity_CH01.json AND refreshing reviewed_hashes
    # (or even BOTH reviewed_hashes and full_review_hashes!) MUST immediately block RV, AP, EP, AND narrow verify on B001!
    for refresh_both in (False, True):
        p_h01 = _mk_full_rev_r7(f"r7_h01_{refresh_both}", bb_r7, beats_r7)
        ans_c = p_h01 / "preprod" / "answers" / "review_continuity_CH01.json"
        ans_c.write_text(json.dumps({
            "lens": "continuity", "chapter_id": "CH01",
            "findings": [{"beat_id": "B005", "severity": "HARD", "class": "TIME_OF_DAY_JUMP", "finding": "Night jump in B005"}],
        }), encoding="utf-8")
        rep_h01 = json.loads((p_h01 / RV.REPORT_FILE).read_text(encoding="utf-8"))
        rep_h01["reviewed_hashes"]["answers_sha256"]["review_continuity_CH01.json"] = _sha256_file(ans_c)
        if refresh_both:
            rep_h01["full_review_hashes"]["answers_sha256"]["review_continuity_CH01.json"] = _sha256_file(ans_c)
        (p_h01 / RV.REPORT_FILE).write_text(json.dumps(rep_h01), encoding="utf-8")
        assert bool(RV.keyframes_block(p_h01)) and bool(AP.keyframes_block(p_h01)), refresh_both
        assert EP.build_effective_profile(p_h01)["gates"]["preprod_review"]["status"] == "FAIL", refresh_both

        (p_h01 / "preprod" / "answers" / "lens_patch_r01.json").write_text(json.dumps({"round": 1, "ops": [{"op": "set", "beat_id": "B001", "fields": {"opening_state": "Mara stands at the desk."}}]}), encoding="utf-8")
        st_1 = RV.verify_prepare(p_h01, 1, ["B001"])
        for t in st_1["tasks"]:
            Path(t["answer"]).write_text(json.dumps({"lens": t["lens"], "round": 1, "closed": [], "findings": []}), encoding="utf-8")
        RV.verify_gate(p_h01, 1, ["B001"])
        assert bool(RV.keyframes_block(p_h01)) and bool(AP.keyframes_block(p_h01)), refresh_both
        assert EP.build_effective_profile(p_h01)["gates"]["preprod_review"]["status"] != "PASS", refresh_both

    # R7-H02 + R7-M05: After valid full review + round-1 narrow verify:
    # (a) deleting ONLY reviewed_hashes (keeping full_review_hashes), (b) truncating reviewed_hashes, or
    # (c) corrupting round-1 verify answer -> round-2 verify MUST STAY BLOCKED!
    # AND R7-M05: directly assert had_full_review=True persisted in BOTH report["verify"] and verify_r01_state.json,
    # and verify round-1 persistence when only verify_r01_state.json remains!
    for mode_h02 in ("delete_rh_only", "partial_rh", "corrupt_r1_verify_ans", "r1_state_only_persistence"):
        p_h02 = _mk_full_rev_r7(f"r7_h02_{mode_h02}", bb_r7, beats_r7)
        (p_h02 / "preprod" / "answers" / "lens_patch_r01.json").write_text(json.dumps({"round": 1, "ops": [{"op": "set", "beat_id": "B001", "fields": {"opening_state": "Mara stands at the desk."}}]}), encoding="utf-8")
        st_r1 = RV.verify_prepare(p_h02, 1, ["B001"])
        for t in st_r1["tasks"]:
            Path(t["answer"]).write_text(json.dumps({"lens": t["lens"], "round": 1, "closed": [], "findings": []}), encoding="utf-8")
        RV.verify_gate(p_h02, 1, ["B001"])
        rep1 = json.loads((p_h02 / RV.REPORT_FILE).read_text(encoding="utf-8"))
        vst1 = json.loads((p_h02 / "preprod" / "review" / "verify_r01_state.json").read_text(encoding="utf-8"))
        assert rep1["verify"]["had_full_review"] is True
        assert vst1["had_full_review"] is True
        assert RV.keyframes_block(p_h02) == "" and AP.keyframes_block(p_h02) == ""

        if mode_h02 == "delete_rh_only":
            rep1.pop("reviewed_hashes", None)
            (p_h02 / RV.REPORT_FILE).write_text(json.dumps(rep1), encoding="utf-8")
            next_rnd = 2
        elif mode_h02 == "partial_rh":
            rep1["reviewed_hashes"] = {"beats_sha256": rep1["reviewed_hashes"]["beats_sha256"]}
            (p_h02 / RV.REPORT_FILE).write_text(json.dumps(rep1), encoding="utf-8")
            next_rnd = 2
        elif mode_h02 == "corrupt_r1_verify_ans":
            Path(st_r1["tasks"][0]["answer"]).write_text("{corrupt-verify-ans", encoding="utf-8")
            next_rnd = 2
        else:
            # R7-M05: wipe review_state.json, chapter answers, and report metadata, leaving ONLY verify_r01_state.json["had_full_review"],
            # add unshown must_show, and run round 1 (rnd == 1, NOT rnd == 2!) -> fails if had_full_review persistence was mutated to False!
            (p_h02 / "preprod" / "review" / "review_state.json").unlink()
            for pa in (p_h02 / "preprod" / "answers").glob("review_*_CH01.json"):
                pa.unlink()
            (p_h02 / RV.REPORT_FILE).write_text(json.dumps({"findings": [], "keyframes_blocked": True}), encoding="utf-8")
            (p_h02 / "story_bible.json").write_text(json.dumps({**bb_r7, "must_show": ["a yellow submarine docked at the courthouse pier"]}), encoding="utf-8")
            next_rnd = 1

        if mode_h02 != "r1_state_only_persistence":
            assert bool(RV.keyframes_block(p_h02)) and bool(AP.keyframes_block(p_h02)), mode_h02
        st_nxt = RV.verify_prepare(p_h02, next_rnd, ["B001"])
        for t in st_nxt["tasks"]:
            Path(t["answer"]).write_text(json.dumps({"lens": t["lens"], "round": next_rnd, "closed": [], "findings": []}), encoding="utf-8")
        RV.verify_gate(p_h02, next_rnd, ["B001"])
        rep_nxt = json.loads((p_h02 / RV.REPORT_FILE).read_text(encoding="utf-8"))
        assert rep_nxt["keyframes_blocked"] is True, mode_h02
        if mode_h02 == "r1_state_only_persistence":
            assert any(f.get("class") == "MUST_SHOW_UNSHOWN" and f.get("severity") == "HARD" for f in rep_nxt["findings"])
        assert bool(RV.keyframes_block(p_h02)) and bool(AP.keyframes_block(p_h02)), mode_h02
        assert EP.build_effective_profile(p_h02)["gates"]["preprod_review"]["status"] != "PASS", mode_h02

    # R7-H03: Compiler-backed causal mapping catches:
    # (1) swap + reverse + strip action_summary,
    # (2) swap + reverse + cross-swap action_summary,
    # (3) near-identical action_summary differing only by trailing period ("Mara opens ledger." vs "Mara opens ledger")!
    bb_h03 = _minimal_bible(extra_rules={"model_first_preprod_v1": True})
    for mode_h03 in ("strip_action", "swap_action", "near_identical_period"):
        p_c3 = tmp_path / f"r7_h03_{mode_h03}"
        p_c3.mkdir()
        (p_c3 / "story_bible.json").write_text(json.dumps(bb_h03), encoding="utf-8")
        act2 = "Mara opens ledger" if mode_h03 == "near_identical_period" else "Mara signs receipt."
        b_c3 = [
            {"beat_id": "B1", "chapter_id": "CH01", "scene_id": "SC01", "location": "LOC_OFFICE", "characters_present": ["CHAR_MARA"], "framing": "Medium Shot", "action_summary": "Mara opens ledger.", "opening_state": "At desk."},
            {"beat_id": "B2", "chapter_id": "CH01", "scene_id": "SC01", "location": "LOC_OFFICE", "characters_present": ["CHAR_MARA"], "framing": "Medium Close-Up", "action_summary": act2, "opening_state": "Open.", "requires_beat_id": "B1"},
        ]
        comp_c3 = ScreenplayCompiler.compile_shots(bb_h03, b_c3, audio_mode="native_drama", strict_bible=True)
        sh_c3 = [{k: v for k, v in sh.items() if k != "requires_beat_id"} for sh in comp_c3["shots"]]
        # Compute real clip render fingerprint BEFORE tampering beat_id / action_summary!
        orig_surviving = copy.deepcopy(sh_c3[1])
        s_keep_id = orig_surviving["shot_id"]
        (p_c3 / "verified_clips").mkdir()
        c_keep_p = p_c3 / "verified_clips" / f"{s_keep_id}.mp4"
        c_keep_p.write_bytes(b"clip-r7h03")
        (p_c3 / "beats.json").write_text(json.dumps(b_c3), encoding="utf-8")
        (p_c3 / "shots_manifest.json").write_text(json.dumps({"shots": sh_c3}), encoding="utf-8")
        fp_keep = cli._render_fingerprint(cli.resolve_eval_shot(orig_surviving, p_c3), False)

        # Now swap beat_ids + reverse shots + strip/swap action_summary
        sh_c3[0]["beat_id"] = "B2"
        sh_c3[1]["beat_id"] = "B1"
        if mode_h03 == "strip_action":
            sh_c3[0].pop("action_summary", None)
            sh_c3[1].pop("action_summary", None)
        elif mode_h03 == "swap_action":
            sh_c3[0]["action_summary"], sh_c3[1]["action_summary"] = sh_c3[1]["action_summary"], sh_c3[0]["action_summary"]
        sh_rev = [sh_c3[1], sh_c3[0]]
        (p_c3 / "shots_manifest.json").write_text(json.dumps({"shots": sh_rev}), encoding="utf-8")
        assert cli._render_fingerprint(cli.resolve_eval_shot(sh_rev[0], p_c3), False) == fp_keep
        assert any(r["class"] == "CAUSAL_PRECONDITION_BROKEN" and r["severity"] == "HARD" for r in RV.code_checks(b_c3, bb_h03, {"shots": sh_rev})), mode_h03
        (p_c3 / "qc_audit_report.json").write_text(json.dumps({
            "passed_clips": {s_keep_id: str(c_keep_p)},
            "render_fingerprints": {s_keep_id: fp_keep},
            "per_shot_qc": {s_keep_id: {"verdict": "PASS", "sha256": _sha256_file(c_keep_p), "fingerprint": fp_keep}},
        }), encoding="utf-8")
        with patch.object(MasterAssembler, "assemble_project") as mock_asm7:
            capsys.readouterr()
            assert cli.main(["assemble", str(p_c3), "--allow-missing"]) == 1, mode_h03
            assert "POST_CUT_CONTINUITY_BROKEN" in capsys.readouterr().out, mode_h03
            assert mock_asm7.call_count == 0, mode_h03

    # R7-H04, R7-H05, R7-M01, R7-M02, R7-M03, R7-M06 on strict delivery & QC
    proj, m_mp4, m_sha = _setup_deliver_project(tmp_path / "r7_deliv", model_first=True)
    srt_p = proj / "MASTER_OUTPUT" / "final_master_1080p.srt"
    srt_p.write_text("1\n00:00:00,000 --> 00:00:04,000\nThe deadline is midnight.\n", encoding="utf-8")
    r_ok, a_ok = _valid_attestation(m_sha, "MASTER_OUTPUT/final_master_1080p.srt", _sha256_file(srt_p))
    (proj / DeliveryPackager.RIGHTS_LEDGER_NAME).write_text(json.dumps(r_ok), encoding="utf-8")
    (proj / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps(a_ok), encoding="utf-8")
    fsrc = proj / "source_original.fountain"
    fsrc.write_text("INT. OFFICE - NIGHT\n\nMARA\nThe deadline is midnight.\n", encoding="utf-8")
    b_d = json.loads((proj / "story_bible.json").read_text(encoding="utf-8"))
    b_d["source_script_path"] = str(fsrc)
    (proj / "story_bible.json").write_text(json.dumps(b_d), encoding="utf-8")
    ml_p = proj / "MASTER_OUTPUT" / "master_lock.json"
    ml_d = json.loads(ml_p.read_text(encoding="utf-8"))
    ml_d["super_log"] = [{"shot_id": "SHOT_001_CH01", "kind": "card", "text": "The deadline is midnight.", "t0_s": 0.0, "t1_s": 4.0}]
    ml_p.write_text(json.dumps(ml_d), encoding="utf-8")
    assert cli._master_story_fact_gate(proj, b_d, m_mp4)["ok"] is True
    kit_d = _materialize_fake_kit(proj / "MASTER_OUTPUT" / "DELIVERY_KIT")
    sfa_p = proj / "MASTER_OUTPUT" / "story_fact_audit.json"
    sfa_orig = json.loads(sfa_p.read_text(encoding="utf-8"))
    qc_p = proj / "qc_audit_report.json"
    qc_orig_doc = json.loads(qc_p.read_text(encoding="utf-8"))
    c1_sha = qc_orig_doc["per_shot_qc"]["SHOT_001_CH01"]["sha256"]
    fp_d0 = qc_orig_doc["render_fingerprints"]["SHOT_001_CH01"]

    with (
        patch.object(MasterAssembler, "_probe_duration", return_value=5.0),
        patch.object(DeliveryPackager, "build_delivery_kit", return_value=dict(kit_d)),
    ):
        assert cli.main(["deliver", str(proj), "--strict-release"]) == 0
        capsys.readouterr()

        # R7-H04: Non-string original_qc_verdict=["REJECT"] or qc_verdict={"verdict":"REJECT"} with approved_by=True -> FAIL QC, FAIL deliver, 0 assemble calls!
        for bad_ov in (
            {"original_qc_verdict": ["REJECT"]},
            {"qc_verdict": {"verdict": "REJECT"}},
        ):
            qc_bad_ov = {
                **qc_orig_doc,
                "per_shot_qc": {
                    "SHOT_001_CH01": {
                        "verdict": "PASS", "selected_by": "promote-take",
                        "sha256": c1_sha, "copy_sha256": c1_sha, "fingerprint": fp_d0,
                        "pin": {"allow_qc_reject": True, "why": "usable window", "trim_in_s": 0.0, "trim_out_s": 5.0, "approved_by": True},
                        **bad_ov,
                    }
                },
            }
            qc_p.write_text(json.dumps(qc_bad_ov), encoding="utf-8")
            assert EP.build_effective_profile(proj)["gates"]["qc_audit"]["status"] == "FAIL", bad_ov
            assert EP.build_effective_profile(proj)["gates"]["delivery_release"]["status"] == "FAIL", bad_ov
            assert cli.main(["deliver", str(proj), "--strict-release"]) == 2, bad_ov
            capsys.readouterr()
            with patch.object(MasterAssembler, "assemble_project") as mock_asm_ov:
                assert cli.main(["assemble", str(proj)]) == 1, bad_ov
                capsys.readouterr()
                assert mock_asm_ov.call_count == 0, bad_ov
        qc_p.write_text(json.dumps(qc_orig_doc), encoding="utf-8")

        # R7-M03: failed_or_missing=null (with or without failed_or_missing_count=1) -> FAIL QC, FAIL deliver, 0 assemble calls!
        for fom_mut in (
            {**qc_orig_doc, "failed_or_missing": None},
            {**qc_orig_doc, "failed_or_missing": None, "failed_or_missing_count": 1},
            {**qc_orig_doc, "failed_or_missing": [], "failed_or_missing_count": 1},
        ):
            qc_p.write_text(json.dumps(fom_mut), encoding="utf-8")
            assert EP.build_effective_profile(proj)["gates"]["qc_audit"]["status"] == "FAIL"
            assert EP.build_effective_profile(proj)["gates"]["delivery_release"]["status"] == "FAIL"
            assert cli.main(["deliver", str(proj), "--strict-release"]) == 2
            capsys.readouterr()
            with patch.object(MasterAssembler, "assemble_project") as mock_asm_fom:
                assert cli.main(["assemble", str(proj)]) == 1
                capsys.readouterr()
                assert mock_asm_fom.call_count == 0
        qc_p.write_text(json.dumps(qc_orig_doc), encoding="utf-8")

        # R7-H05: creative_approval.approved_by="null" or poster_approval.approved_by="null" -> REFUSED!
        for ph_val in ("null", "none", "true", "false", "N/A"):
            att_bad_ph = {
                **a_ok,
                "creative_approval": {**a_ok["creative_approval"], "approved_by": ph_val},
                "poster_approval": {**a_ok["poster_approval"], "approved_by": ph_val},
            }
            (proj / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps(att_bad_ph), encoding="utf-8")
            assert cli.main(["deliver", str(proj), "--strict-release"]) == 2, ph_val
            assert "approved_by" in capsys.readouterr().out, ph_val
            assert EP.build_effective_profile(proj)["gates"]["delivery_release"]["status"] == "FAIL", ph_val
        (proj / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps(a_ok), encoding="utf-8")

        # R7-M01 + R7-M06: bogus source_script, mismatched source_kind="srt"/source_srt, missing_total=55, and facts[1].carriers=True (no TypeError!)
        sfa_carriers_bool = copy.deepcopy(sfa_orig)
        sfa_carriers_bool["facts"][0]["carriers"] = True
        for tag_sfa7, mut_sfa7 in (
            ("bogus_script", {**sfa_orig, "source_script": str(proj / "nonexistent.fountain")}),
            ("fake_srt_kind", {**sfa_orig, "source_kind": "srt", "source_srt": str(proj / "nonexistent.srt")}),
            ("missing_tot_55", {**sfa_orig, "missing_total": 55}),
            ("carriers_bool", sfa_carriers_bool),
        ):
            sfa_p.write_text(json.dumps(mut_sfa7), encoding="utf-8")
            assert EP.build_effective_profile(proj)["gates"]["story_fact_audit"]["status"] == "FAIL", tag_sfa7
            assert EP.build_effective_profile(proj)["gates"]["delivery_release"]["status"] == "FAIL", tag_sfa7
            assert cli.main(["deliver", str(proj), "--strict-release"]) == 2, tag_sfa7
            assert "story_fact_audit" in capsys.readouterr().out, tag_sfa7
        sfa_p.write_text(json.dumps(sfa_orig), encoding="utf-8")

        # R7-M02: SRT with double --> on one timing line, VTT header "WEBVTT --> bad", VTT without whitespace around -->
        srt_2arrows = proj / "MASTER_OUTPUT" / "two_arrows.srt"
        srt_2arrows.write_text("1\n00:00:00,000 --> 00:00:02,000 --> 00:00:04,000\nLine.\n", encoding="utf-8")
        vtt_hdr_arr = proj / "MASTER_OUTPUT" / "hdr_arrow.vtt"
        vtt_hdr_arr.write_text("WEBVTT --> bad\n\n00:00:00.000 --> 00:00:02.000\nLine.\n", encoding="utf-8")
        vtt_nospace = proj / "MASTER_OUTPUT" / "nospace.vtt"
        vtt_nospace.write_text("WEBVTT\n\n00:00:00.000-->00:00:02.000\nLine.\n", encoding="utf-8")
        for srel7, sf7 in (
            ("MASTER_OUTPUT/two_arrows.srt", srt_2arrows),
            ("MASTER_OUTPUT/hdr_arrow.vtt", vtt_hdr_arr),
            ("MASTER_OUTPUT/nospace.vtt", vtt_nospace),
        ):
            (proj / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps({
                **a_ok, "subtitles": {"burned_in_languages": [], "srt_path": srel7, "srt_sha256": _sha256_file(sf7)},
            }), encoding="utf-8")
            assert cli.main(["deliver", str(proj), "--strict-release"]) == 2, srel7
            assert "valid SRT/VTT cue file" in capsys.readouterr().out, srel7
        (proj / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps(a_ok), encoding="utf-8")

    # R7-M04: ", and she refuses to speak" + "without speaking" PASS, while "fails to enter" + "is unable to enter" FAIL!
    prev_r7m4 = {"shot_id": "S1", "scene_id": "SC01", "location": "LOC_OFFICE", "characters_present": ["CHAR_MARA"], "framing": "Medium Shot"}
    for ok_act7 in (
        "Mara enters the hallway, and she refuses to speak.",
        "Mara enters the hallway without speaking.",
    ):
        c_ok7 = {"shot_id": "S2", "scene_id": "SC02", "location": "LOC_HALL", "characters_present": ["CHAR_MARA"], "framing": "Medium Shot", "action_summary": ok_act7}
        assert not any("SEQ_CROSS_SCENE_UNMOTIVATED_JUMP" in x for x in SEQ.detect_pair_transition_issues(prev_r7m4, c_ok7, strict_p1=True)), ok_act7
    for bad_act7 in (
        "Mara fails to enter the hallway.",
        "Mara is unable to enter the hallway.",
    ):
        c_bad7 = {"shot_id": "S2", "scene_id": "SC02", "location": "LOC_HALL", "characters_present": ["CHAR_MARA"], "framing": "Medium Shot", "action_summary": bad_act7}
        assert any("SEQ_CROSS_SCENE_UNMOTIVATED_JUMP" in x for x in SEQ.detect_pair_transition_issues(prev_r7m4, c_bad7, strict_p1=True)), bad_act7


def test_astra_r8_h01_to_h05_and_m01_to_m04_counterexamples(lane_autopilot, tmp_path: Path, capsys):
    AP = lane_autopilot
    def _mk_full_rev_r8(name: str, bible: dict, beats: list) -> Path:
        p = tmp_path / name
        (p / "preprod" / "review").mkdir(parents=True)
        (p / "preprod" / "answers").mkdir(parents=True)
        bp = p / "story_bible.json"
        bp.write_text(json.dumps(bible), encoding="utf-8")
        (p / "beats.json").write_text(json.dumps(beats), encoding="utf-8")
        comp = ScreenplayCompiler.compile_shots(bible, beats, audio_mode="native_drama", strict_bible=True)
        ratings = P.rate_manifest(comp, bible)
        for sh_r in comp["shots"]:
            sh_r["generability"] = ratings[sh_r["shot_id"]]
        mp = p / "shots_manifest.json"
        mp.write_text(json.dumps({"shots": comp["shots"]}), encoding="utf-8")
        lt, ah = [], {}
        for lens in ("continuity", "story_flow", "generability"):
            ap = p / "preprod" / "answers" / f"review_{lens}_CH01.json"
            ap.write_text(json.dumps({"lens": lens, "chapter_id": "CH01", "findings": []}), encoding="utf-8")
            lt.append({"lens": lens, "chapter_id": "CH01", "answer": str(ap)})
            ah[ap.name] = _sha256_file(ap)
        stp = p / "preprod" / "review" / "review_state.json"
        stp.write_text(json.dumps({
            "chapters": ["CH01"], "lens_tasks": lt,
            "chapter_hashes": RV._chapter_keys(beats), "bible_hash": RV._bible_key(bible),
            "manifest_sha256": _sha256_file(mp),
        }), encoding="utf-8")
        rev_h = {
            "beats_sha256": _sha256_file(p / "beats.json"), "bible_sha256": _sha256_file(bp),
            "manifest_sha256": _sha256_file(mp), "review_state_sha256": _sha256_file(stp), "answers_sha256": ah,
        }
        (p / RV.REPORT_FILE).write_text(json.dumps({
            "schema_version": "preprod/1", "checks_version": RV._checks_version(bible),
            "exit_code": 0, "keyframes_blocked": False, "lenses_verified": True,
            "summary": {"hard_open": 0, "warn": 0}, "findings": [],
            "full_review_hashes": copy.deepcopy(rev_h), "reviewed_hashes": copy.deepcopy(rev_h),
        }), encoding="utf-8")
        return p

    def _set_lens_answer(p: Path, findings: list, rows: list) -> None:
        ans = p / "preprod" / "answers" / "review_continuity_CH01.json"
        ans.write_text(json.dumps({"lens": "continuity", "chapter_id": "CH01", "findings": findings}), encoding="utf-8")
        rep = json.loads((p / RV.REPORT_FILE).read_text(encoding="utf-8"))
        rep["findings"] = rows
        rep["reviewed_hashes"]["answers_sha256"][ans.name] = _sha256_file(ans)
        rep["full_review_hashes"]["answers_sha256"][ans.name] = _sha256_file(ans)
        (p / RV.REPORT_FILE).write_text(json.dumps(rep), encoding="utf-8")

    bb_r8 = _minimal_bible(extra_rules={"review_s1_v1": True, "gap_g7_v1": True})
    beats_r8 = [
        {"beat_id": f"B00{i}", "chapter_id": "CH01", "scene_id": "SC01", "location": "LOC_OFFICE",
         "characters_present": ["CHAR_MARA"], "framing": "Medium Shot", "gaze": "looking screen-right",
         "action_summary": "Mara stands motionless beside the wooden desk.", "opening_state": "Mara stands at the desk."}
        for i in range(1, 6)
    ]

    # R8-H01: RV and AP share the real is_s1_class (whole words): CLOCK_MOTION_RISK is not LOCK, PROP_STATE / MUST_SHOW_MISSING are
    classes_r8 = [
        "CLOCK_MOTION_RISK", "BLOCKING_NOTE", "BLOCK_RISK", "LOCKED_DOOR", "LOCK", "PROP_STATE", "PROP_CUSTODY", "MUST_SHOW_MISSING",
        "TIME_OF_DAY_JUMP", "DAY_NIGHT_MISMATCH", "OPENING_STATE_DRIFT", "ARRIVAL_UNMOTIVATED", "EXIT_WITHOUT_DOOR", "VANISHES",
        "APPEARS_FROM_NOWHERE", "UNESTABLISHED_ELEMENT", "UNPLANTED_PROP", "HAND_ON_SMALL_PROP", "TEXT_NUMBER_ON_PROP", "PROP_ONLY",
        "STATE_MISMATCH", "STATE_JUMP", "WARDROBE_STATE", "TIMEOUT", "DAYDREAM_STYLE", "ECLIPSE", "MIDNIGHT_BLUE", "FOCUS_PULL",
        "COVERAGE_ELSEWHERE", "GAZE_AXIS", "SCREEN_DIRECTION", "SHOT_REVERSE", "MUST_SHOW", "SHOW_MUST_GO_ON", "NIGHTMARE_TONE",
    ]
    for cls_r8 in classes_r8:
        assert RV.is_s1_class(cls_r8) == AP._ap_is_s1_class(cls_r8), cls_r8
    assert RV.is_s1_class("CLOCK_MOTION_RISK") is False
    assert RV.is_s1_class("PROP_STATE") is True and RV.is_s1_class("MUST_SHOW_MISSING") is True

    # positive control: a WARN CLOCK_MOTION_RISK (B020 of the real sample) never blocks, RV == AP == EP
    p_pos = _mk_full_rev_r8("r8_pos", bb_r8, beats_r8)
    _set_lens_answer(p_pos, [{"beat_id": "B002", "severity": "WARN", "class": "CLOCK_MOTION_RISK", "finding": "clock hands may drift"}],
                     [{"source": "continuity", "class": "CLOCK_MOTION_RISK", "severity": "WARN", "beat_id": "B002", "status": "noted", "finding": "clock hands may drift"}])
    assert RV.keyframes_block(p_pos) == "" and AP.keyframes_block(p_pos) == ""
    assert EP.build_effective_profile(p_pos)["gates"]["preprod_review"]["status"] == "PASS"
    real_tlr = Path(r"D:\film-work\_eval_dev\the_last_reading_dev_v1")
    if real_tlr.is_dir():
        assert RV.keyframes_block(real_tlr) == "" and AP.keyframes_block(real_tlr) == ""
        assert EP.build_effective_profile(real_tlr)["gates"]["preprod_review"]["status"] == "PASS"
    for blk_cls in ("PROP_STATE", "MUST_SHOW_MISSING"):
        p_blk = _mk_full_rev_r8(f"r8_blk_{blk_cls}", bb_r8, beats_r8)
        _set_lens_answer(p_blk, [{"beat_id": "B002", "severity": "WARN", "class": blk_cls, "finding": "state changes"}], [])
        assert RV.keyframes_block(p_blk) and AP.keyframes_block(p_blk), blk_cls

    # R8-H02: a second HARD of the same (lens, class, beat) with other wording is not settled by the first one
    p_h02 = _mk_full_rev_r8("r8_h02", bb_r8, beats_r8)
    row_fixed = {"source": "continuity", "class": "PROP_STATE", "severity": "HARD", "beat_id": "B003", "status": "fixed", "finding": "ledger is closed"}
    one = {"beat_id": "B003", "severity": "HARD", "class": "PROP_STATE", "finding": "ledger is closed"}
    two = {"beat_id": "B003", "severity": "HARD", "class": "PROP_STATE", "finding": "ledger vanished from the desk"}
    _set_lens_answer(p_h02, [one], [row_fixed])
    assert RV.keyframes_block(p_h02) == "" and AP.keyframes_block(p_h02) == ""
    _set_lens_answer(p_h02, [one, two], [row_fixed])
    assert RV.keyframes_block(p_h02) and AP.keyframes_block(p_h02)
    assert EP.build_effective_profile(p_h02)["gates"]["preprod_review"]["status"] == "FAIL"

    # R8-H03: sticky invalidation, deleted verify block, HARD injected into a verify answer on disk
    def _verified_r1(name: str) -> Path:
        p = _mk_full_rev_r8(name, bb_r8, beats_r8)
        (p / "preprod" / "answers" / "lens_patch_r01.json").write_text(json.dumps({"round": 1, "ops": [{"op": "set", "beat_id": "B001", "fields": {"opening_state": "Mara stands at the desk."}}]}), encoding="utf-8")
        st = RV.verify_prepare(p, 1, ["B001"])
        for t in st["tasks"]:
            Path(t["answer"]).write_text(json.dumps({"lens": t["lens"], "round": 1, "closed": [], "findings": []}), encoding="utf-8")
        RV.verify_gate(p, 1, ["B001"])
        assert RV.keyframes_block(p) == "" and AP.keyframes_block(p) == ""
        return p, st

    def _run_round(p: Path, rnd: int) -> dict:
        st = RV.verify_prepare(p, rnd, ["B001"])
        for t in st["tasks"]:
            Path(t["answer"]).write_text(json.dumps({"lens": t["lens"], "round": rnd, "closed": [], "findings": []}), encoding="utf-8")
        RV.verify_gate(p, rnd, ["B001"])
        return json.loads((p / RV.REPORT_FILE).read_text(encoding="utf-8"))

    p_a, st_a = _verified_r1("r8_h03_retry")
    Path(st_a["tasks"][0]["answer"]).write_bytes(b"{bad")
    for attempt in (1, 2, 3):
        rep_a = _run_round(p_a, 2)
        assert rep_a["keyframes_blocked"] is True and rep_a["lenses_verified"] is False, attempt
        assert bool(RV.keyframes_block(p_a)) and bool(AP.keyframes_block(p_a)), attempt

    p_b, st_b = _verified_r1("r8_h03_deleted_verify")
    Path(st_b["tasks"][0]["answer"]).write_bytes(b"{bad")
    rep_b = json.loads((p_b / RV.REPORT_FILE).read_text(encoding="utf-8"))
    rep_b.pop("verify", None)
    (p_b / RV.REPORT_FILE).write_text(json.dumps(rep_b), encoding="utf-8")
    assert bool(RV.keyframes_block(p_b)) and bool(AP.keyframes_block(p_b))
    rep_b2 = _run_round(p_b, 2)
    assert rep_b2["keyframes_blocked"] is True
    assert bool(RV.keyframes_block(p_b)) and bool(AP.keyframes_block(p_b))

    p_d, st_d = _verified_r1("r8_h03_deleted_verify_and_hashes")
    Path(st_d["tasks"][0]["answer"]).write_bytes(b"{bad")
    rep_d = json.loads((p_d / RV.REPORT_FILE).read_text(encoding="utf-8"))
    rep_d.pop("verify", None)
    for vk_d in ("verify_state_sha256", "verify_answers_sha256"):
        rep_d["reviewed_hashes"].pop(vk_d, None)
    (p_d / RV.REPORT_FILE).write_text(json.dumps(rep_d), encoding="utf-8")
    rep_d2 = _run_round(p_d, 2)   # only the corrupted round-1 answer on disk can fail this round
    assert rep_d2["keyframes_blocked"] is True and rep_d2["lenses_verified"] is False
    assert bool(RV.keyframes_block(p_d)) and bool(AP.keyframes_block(p_d))

    p_c, st_c = _verified_r1("r8_h03_inject_hard")
    va = Path(st_c["tasks"][0]["answer"])
    va_doc = json.loads(va.read_text(encoding="utf-8"))
    va_doc["findings"] = [{"beat_id": "B001", "severity": "HARD", "class": "PROP_STATE", "finding": "ledger vanished"}]
    va.write_text(json.dumps(va_doc), encoding="utf-8")
    rep_c = json.loads((p_c / RV.REPORT_FILE).read_text(encoding="utf-8"))
    rep_c["reviewed_hashes"]["verify_answers_sha256"][va.name] = _sha256_file(va)
    (p_c / RV.REPORT_FILE).write_text(json.dumps(rep_c), encoding="utf-8")
    assert bool(RV.keyframes_block(p_c)) and bool(AP.keyframes_block(p_c))
    assert EP.build_effective_profile(p_c)["gates"]["preprod_review"]["status"] != "PASS"

    # R8-H04 + R8-M04(3): model-first causal project, swap + reverse + strip action; every variant refuses to assemble
    bb_h04 = _minimal_bible(extra_rules={"model_first_preprod_v1": True})
    b_c4 = [
        {"beat_id": "B1", "chapter_id": "CH01", "scene_id": "SC01", "location": "LOC_OFFICE", "characters_present": ["CHAR_MARA"], "framing": "Medium Shot", "action_summary": "Mara opens ledger.", "opening_state": "At desk."},
        {"beat_id": "B2", "chapter_id": "CH01", "scene_id": "SC01", "location": "LOC_OFFICE", "characters_present": ["CHAR_MARA"], "framing": "Medium Close-Up", "action_summary": "Mara signs receipt.", "opening_state": "Open.", "requires_beat_id": "B1"},
    ]
    for mode_h04 in ("no_locations", "no_beats_json", "empty_beats_json", "renamed_prompt_only"):
        p_c4 = tmp_path / f"r8_h04_{mode_h04}"
        p_c4.mkdir()
        bible_w = copy.deepcopy(bb_h04)
        comp_c4 = ScreenplayCompiler.compile_shots(bb_h04, b_c4, audio_mode="native_drama", strict_bible=True)
        sh_c4 = [{k: v for k, v in sh.items() if k != "requires_beat_id"} for sh in comp_c4["shots"]]
        (p_c4 / "verified_clips").mkdir()
        if mode_h04 == "renamed_prompt_only":
            keep = copy.deepcopy(sh_c4[1])   # the B2 shot (B2 compiled_prompt) renamed to the B1 shot id, claimed as B1
            keep["shot_id"] = sh_c4[0]["shot_id"]
            keep["beat_id"] = "B1"
            keep.pop("action_summary", None)
            sh_final = [keep, copy.deepcopy(sh_c4[1])]   # SHOT_002 stays in the manifest with no clip: --allow-missing runs
        else:
            keep = copy.deepcopy(sh_c4[1])
            sh_c4[0]["beat_id"], sh_c4[1]["beat_id"] = "B2", "B1"
            sh_c4[0].pop("action_summary", None)
            sh_c4[1].pop("action_summary", None)
            sh_final = [sh_c4[1], sh_c4[0]]
        if mode_h04 == "no_locations":
            bible_w["locations"] = []
        (p_c4 / "story_bible.json").write_text(json.dumps(bible_w), encoding="utf-8")
        s_keep_id = sh_final[0]["shot_id"] if mode_h04 == "renamed_prompt_only" else keep["shot_id"]
        c_keep_p = p_c4 / "verified_clips" / f"{s_keep_id}.mp4"
        c_keep_p.write_bytes(b"clip-r8h04")
        (p_c4 / "shots_manifest.json").write_text(json.dumps({"shots": sh_final}), encoding="utf-8")
        probe = sh_final[0] if mode_h04 == "renamed_prompt_only" else keep
        fp_keep = cli._render_fingerprint(cli.resolve_eval_shot(probe, p_c4), False)
        if mode_h04 == "no_beats_json":
            pass
        elif mode_h04 == "empty_beats_json":
            (p_c4 / "beats.json").write_text("[]", encoding="utf-8")
        else:
            (p_c4 / "beats.json").write_text(json.dumps(b_c4), encoding="utf-8")
        (p_c4 / "qc_audit_report.json").write_text(json.dumps({
            "passed_clips": {s_keep_id: str(c_keep_p)},
            "render_fingerprints": {s_keep_id: fp_keep},
            "per_shot_qc": {s_keep_id: {"verdict": "PASS", "sha256": _sha256_file(c_keep_p), "fingerprint": fp_keep}},
        }), encoding="utf-8")
        with patch.object(MasterAssembler, "assemble_project") as mock_asm8:
            capsys.readouterr()
            assert cli.main(["assemble", str(p_c4), "--allow-missing"]) == 1, mode_h04
            assert "POST_CUT_CONTINUITY_BROKEN" in capsys.readouterr().out, mode_h04
            assert mock_asm8.call_count == 0, mode_h04

    # R8-H05 / R8-M03 / R8-M04(1,2) / R8-M01 / R8-M02 on strict delivery and QC
    assert EP._PLACEHOLDER_IDENTITY_LITERALS == DeliveryPackager._PLACEHOLDER_STR_LITERALS
    proj, m_mp4, m_sha = _setup_deliver_project(tmp_path / "r8_deliv", model_first=True)
    srt_p = proj / "MASTER_OUTPUT" / "final_master_1080p.srt"
    srt_p.write_text("1\n00:00:00,000 --> 00:00:04,000\nThe deadline is midnight.\n", encoding="utf-8")
    r_ok, a_ok = _valid_attestation(m_sha, "MASTER_OUTPUT/final_master_1080p.srt", _sha256_file(srt_p))
    (proj / DeliveryPackager.RIGHTS_LEDGER_NAME).write_text(json.dumps(r_ok), encoding="utf-8")
    (proj / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps(a_ok), encoding="utf-8")
    fsrc = proj / "source_original.fountain"
    fsrc.write_text("INT. OFFICE - NIGHT\n\nMARA\nThe deadline is midnight.\n", encoding="utf-8")
    b_d = json.loads((proj / "story_bible.json").read_text(encoding="utf-8"))
    b_d["source_script_path"] = str(fsrc)
    (proj / "story_bible.json").write_text(json.dumps(b_d), encoding="utf-8")
    ml_p = proj / "MASTER_OUTPUT" / "master_lock.json"
    ml_d = json.loads(ml_p.read_text(encoding="utf-8"))
    ml_d["super_log"] = [{"shot_id": "SHOT_001_CH01", "kind": "card", "text": "The deadline is midnight.", "t0_s": 0.0, "t1_s": 4.0}]
    ml_p.write_text(json.dumps(ml_d), encoding="utf-8")
    assert cli._master_story_fact_gate(proj, b_d, m_mp4)["ok"] is True
    kit_d = _materialize_fake_kit(proj / "MASTER_OUTPUT" / "DELIVERY_KIT")
    sfa_p = proj / "MASTER_OUTPUT" / "story_fact_audit.json"
    sfa_orig = json.loads(sfa_p.read_text(encoding="utf-8"))
    qc_p = proj / "qc_audit_report.json"
    qc_orig_doc = json.loads(qc_p.read_text(encoding="utf-8"))
    c1_sha = qc_orig_doc["per_shot_qc"]["SHOT_001_CH01"]["sha256"]
    fp_d0 = qc_orig_doc["render_fingerprints"]["SHOT_001_CH01"]

    def _qc_with(**extra: object) -> dict:
        rec = {
            "verdict": "PASS", "selected_by": "promote-take", "sha256": c1_sha, "copy_sha256": c1_sha, "fingerprint": fp_d0,
            "pin": {"allow_qc_reject": True, "why": "usable window", "trim_in_s": 0.0, "trim_out_s": 5.0, "approved_by": "lead_editor"},
            "original_qc_verdict": "REJECT",
        }
        rec.update(extra)
        return {**qc_orig_doc, "per_shot_qc": {"SHOT_001_CH01": rec}}

    with (
        patch.object(MasterAssembler, "_probe_duration", return_value=5.0),
        patch.object(DeliveryPackager, "build_delivery_kit", return_value=dict(kit_d)),
    ):
        assert cli.main(["deliver", str(proj), "--strict-release"]) == 0
        capsys.readouterr()

        # positive control: the same record with a real reviewer and a string verdict passes QC
        qc_p.write_text(json.dumps(_qc_with()), encoding="utf-8")
        assert EP.build_effective_profile(proj)["gates"]["qc_audit"]["status"] == "PASS"

        # R8-M04(1)+R8-M03: typed / null verdicts fail with a VALID reviewer (so approved_by cannot be what blocks)
        for bad_v in ({"original_qc_verdict": ["REJECT"]}, {"qc_verdict": {"verdict": "REJECT"}},
                      {"original_qc_verdict": None}, {"qc_verdict": None}, {"verdict": None}):
            qc_p.write_text(json.dumps(_qc_with(**bad_v)), encoding="utf-8")
            assert EP.build_effective_profile(proj)["gates"]["qc_audit"]["status"] == "FAIL", bad_v
            assert cli.main(["deliver", str(proj), "--strict-release"]) == 2, bad_v
            capsys.readouterr()
            with patch.object(MasterAssembler, "assemble_project") as mock_asm_v:
                assert cli.main(["assemble", str(proj)]) == 1, bad_v
                capsys.readouterr()
                assert mock_asm_v.call_count == 0, bad_v

        # R8-H05: every placeholder reviewer identity fails QC exactly like creative/poster approvals
        for ph_id in ("N/A", "n/a", "na", "undefined", "nil", "unknown", "tbd", "-", "null", "true"):
            rec_ph = _qc_with()
            rec_ph["per_shot_qc"]["SHOT_001_CH01"]["pin"]["approved_by"] = ph_id
            qc_p.write_text(json.dumps(rec_ph), encoding="utf-8")
            assert EP.build_effective_profile(proj)["gates"]["qc_audit"]["status"] == "FAIL", ph_id
        qc_p.write_text(json.dumps(qc_orig_doc), encoding="utf-8")

        # R8-M04(2): creative_approval and poster_approval placeholders each fail on their own
        for which, ph_val in (("creative_approval", "null"), ("poster_approval", "null"), ("creative_approval", "N/A"), ("poster_approval", "N/A")):
            att_one = {**a_ok, which: {**a_ok[which], "approved_by": ph_val}}
            (proj / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps(att_one), encoding="utf-8")
            assert cli.main(["deliver", str(proj), "--strict-release"]) == 2, (which, ph_val)
            assert "approved_by" in capsys.readouterr().out, (which, ph_val)
        (proj / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps(a_ok), encoding="utf-8")

        # R8-M01: strict release needs facts_total / missing_total / missing_by_shot, equal to the facts list
        for drop in ("facts_total", "missing_total", "missing_by_shot"):
            sfa_drop = {k: v for k, v in sfa_orig.items() if k != drop}
            sfa_p.write_text(json.dumps(sfa_drop), encoding="utf-8")
            assert EP.build_effective_profile(proj)["gates"]["story_fact_audit"]["status"] == "FAIL", drop
            assert cli.main(["deliver", str(proj), "--strict-release"]) == 2, drop
            capsys.readouterr()
        sfa_p.write_text(json.dumps({**sfa_orig, "missing_by_shot": {"SHOT_001_CH01": ["NAME:ghost"]}}), encoding="utf-8")
        assert EP.build_effective_profile(proj)["gates"]["story_fact_audit"]["status"] == "FAIL"
        sfa_p.write_text(json.dumps(sfa_orig), encoding="utf-8")
        other_srt = proj / "other_story.srt"
        other_srt.write_text("1\n00:00:00,000 --> 00:00:02,000\nA different story.\n", encoding="utf-8")
        pm_p = proj / "preprod" / "manifest.json"
        pm_p.parent.mkdir(parents=True, exist_ok=True)
        pm_p.write_text(json.dumps({"source_path": str(other_srt)}), encoding="utf-8")
        assert EP.build_effective_profile(proj)["gates"]["story_fact_audit"]["status"] == "FAIL"
        assert cli.main(["deliver", str(proj), "--strict-release"]) == 2
        capsys.readouterr()
        pm_p.write_text(json.dumps({"source_path": str(fsrc)}), encoding="utf-8")
        assert EP.build_effective_profile(proj)["gates"]["story_fact_audit"]["status"] == "PASS"
        pm_p.unlink()

        # R8-M02: WEBVTT must be line 0, column 0
        for tag_v, body_v in (
            ("leading_blank", "\nWEBVTT\n\n00:00:00.000 --> 00:00:02.000\nLine.\n"),
            ("leading_space", " WEBVTT\n\n00:00:00.000 --> 00:00:02.000\nLine.\n"),
            ("leading_blank_lines", "\n\n\nWEBVTT\n\n00:00:00.000 --> 00:00:02.000\nLine.\n"),
        ):
            vtt_bad = proj / "MASTER_OUTPUT" / f"{tag_v}.vtt"
            vtt_bad.write_text(body_v, encoding="utf-8")
            (proj / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps({
                **a_ok, "subtitles": {"burned_in_languages": [], "srt_path": f"MASTER_OUTPUT/{tag_v}.vtt", "srt_sha256": _sha256_file(vtt_bad)},
            }), encoding="utf-8")
            assert cli.main(["deliver", str(proj), "--strict-release"]) == 2, tag_v
            assert "valid SRT/VTT cue file" in capsys.readouterr().out, tag_v
        vtt_ok = proj / "MASTER_OUTPUT" / "good.vtt"
        vtt_ok.write_text("\ufeffWEBVTT\n\n00:00:00.000 --> 00:00:02.000\nLine.\n", encoding="utf-8")
        assert DeliveryPackager._has_valid_subtitle_cue(vtt_ok.read_text(encoding="utf-8"), ".vtt") is True
        (proj / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps(a_ok), encoding="utf-8")


def test_astra_r9_h01_to_h05_and_m01_to_m04_counterexamples(lane_autopilot, tmp_path: Path, capsys):
    AP = lane_autopilot
    def _mk_full_rev_r9(name: str, bible: dict, beats: list) -> Path:
        p = tmp_path / name
        (p / "preprod" / "review").mkdir(parents=True)
        (p / "preprod" / "answers").mkdir(parents=True)
        bp = p / "story_bible.json"
        bp.write_text(json.dumps(bible), encoding="utf-8")
        (p / "beats.json").write_text(json.dumps(beats), encoding="utf-8")
        comp = ScreenplayCompiler.compile_shots(bible, beats, audio_mode="native_drama", strict_bible=True)
        ratings = P.rate_manifest(comp, bible)
        for sh_r in comp["shots"]:
            sh_r["generability"] = ratings[sh_r["shot_id"]]
        mp = p / "shots_manifest.json"
        mp.write_text(json.dumps({"shots": comp["shots"]}), encoding="utf-8")
        lt, ah = [], {}
        for lens in ("continuity", "story_flow", "generability"):
            ap = p / "preprod" / "answers" / f"review_{lens}_CH01.json"
            ap.write_text(json.dumps({"lens": lens, "chapter_id": "CH01", "findings": []}), encoding="utf-8")
            lt.append({"lens": lens, "chapter_id": "CH01", "answer": str(ap)})
            ah[ap.name] = _sha256_file(ap)
        stp = p / "preprod" / "review" / "review_state.json"
        stp.write_text(json.dumps({
            "chapters": ["CH01"], "lens_tasks": lt,
            "chapter_hashes": RV._chapter_keys(beats), "bible_hash": RV._bible_key(bible),
            "manifest_sha256": _sha256_file(mp),
        }), encoding="utf-8")
        rev_h = {
            "beats_sha256": _sha256_file(p / "beats.json"), "bible_sha256": _sha256_file(bp),
            "manifest_sha256": _sha256_file(mp), "review_state_sha256": _sha256_file(stp), "answers_sha256": ah,
        }
        (p / RV.REPORT_FILE).write_text(json.dumps({
            "schema_version": "preprod/1", "checks_version": RV._checks_version(bible),
            "exit_code": 0, "keyframes_blocked": False, "lenses_verified": True,
            "summary": {"hard_open": 0, "warn": 0}, "findings": [],
            "full_review_hashes": copy.deepcopy(rev_h), "reviewed_hashes": copy.deepcopy(rev_h),
        }), encoding="utf-8")
        return p

    def _set_answer(p: Path, findings: list, rows: list) -> None:
        ans = p / "preprod" / "answers" / "review_continuity_CH01.json"
        ans.write_text(json.dumps({"lens": "continuity", "chapter_id": "CH01", "findings": findings}), encoding="utf-8")
        rep = json.loads((p / RV.REPORT_FILE).read_text(encoding="utf-8"))
        rep["findings"] = rows
        rep["reviewed_hashes"]["answers_sha256"][ans.name] = _sha256_file(ans)
        rep["full_review_hashes"]["answers_sha256"][ans.name] = _sha256_file(ans)
        (p / RV.REPORT_FILE).write_text(json.dumps(rep), encoding="utf-8")

    bb = _minimal_bible(extra_rules={"review_s1_v1": True, "gap_g7_v1": True})
    beats9 = [
        {"beat_id": f"B00{i}", "chapter_id": "CH01", "scene_id": "SC01", "location": "LOC_OFFICE",
         "characters_present": ["CHAR_MARA"], "framing": "Medium Shot", "gaze": "looking screen-right",
         "action_summary": "Mara stands motionless beside the wooden desk.", "opening_state": "Mara stands at the desk."}
        for i in range(1, 6)
    ]

    # R9-H01: exact wording + 1-to-1 multiplicity + D32 digest + literal " / " in finding text
    base = "ledger is closed on the desk and nobody has touched it since the scene began"
    row_fixed = {"source": "continuity", "class": "PROP_STATE", "severity": "HARD", "beat_id": "B003", "status": "fixed", "finding": base}
    hard_a = {"beat_id": "B003", "severity": "HARD", "class": "PROP_STATE", "finding": base}
    p_h01 = _mk_full_rev_r9("r9_h01", bb, beats9)
    _set_answer(p_h01, [hard_a], [row_fixed])
    assert RV.keyframes_block(p_h01) == "" and AP.keyframes_block(p_h01) == ""
    for tag, extra in (
        ("substring", {**hard_a, "finding": "ledger is closed"}),
        ("duplicate", dict(hard_a)),
        ("shared_prefix", {**hard_a, "finding": base + " and then it vanished"}),
    ):
        _set_answer(p_h01, [hard_a, extra], [row_fixed])
        assert RV.keyframes_block(p_h01) and AP.keyframes_block(p_h01), tag
        assert EP.build_effective_profile(p_h01)["gates"]["preprod_review"]["status"] == "FAIL", tag
    # Literal " / " in a settled finding text must NOT break exact settlement
    slash_txt = "door / window latch state changed"
    _set_answer(
        p_h01,
        [{"beat_id": "B003", "severity": "HARD", "class": "PROP_STATE", "finding": slash_txt}],
        [{"source": "continuity", "class": "PROP_STATE", "severity": "HARD", "beat_id": "B003", "status": "waived", "finding": slash_txt, "verify_new": 1}],
    )
    assert RV.keyframes_block(p_h01) == "" and AP.keyframes_block(p_h01) == ""
    # D32 positive & negative control via full original wording SHA-256 digest
    ms_text = "the yellow submarine must be shown in this chapter " * 4
    row_cov = {"source": "continuity", "class": "COVERAGE_ELSEWHERE", "severity": "WARN", "beat_id": "B002", "status": "noted",
               "finding": "must_show covered film-wide (the lens saw one chapter): " + ms_text.strip()[:160],
               "orig_finding_sha256": RV._ft_digest(ms_text.strip())}
    ms_f = {"beat_id": "B002", "severity": "HARD", "class": "MUST_SHOW_MISSING", "finding": ms_text}
    _set_answer(p_h01, [ms_f], [row_cov])
    assert RV.keyframes_block(p_h01) == "" and AP.keyframes_block(p_h01) == ""
    _set_answer(p_h01, [ms_f, {**ms_f, "finding": ms_text.strip()[:160] + " plus a different tail that was never covered"}], [row_cov])
    assert RV.keyframes_block(p_h01) and AP.keyframes_block(p_h01)

    legacy = dict(row_cov)
    del legacy["orig_finding_sha256"]
    _set_answer(p_h01, [{**ms_f, "finding": ms_text[:160] + " changed tail"}], [legacy])
    assert RV.keyframes_block(p_h01) and AP.keyframes_block(p_h01)

    # R9-H02 / R9-M01 / R9-M04(sticky invalidation flags): verify trail integrity & full-review recovery
    def _verified(name: str, rounds: int = 1):
        p = _mk_full_rev_r9(name, bb, beats9)
        (p / "preprod" / "answers" / "lens_patch_r01.json").write_text(json.dumps({"round": 1, "ops": [{"op": "set", "beat_id": "B001", "fields": {"opening_state": "Mara stands at the desk."}}]}), encoding="utf-8")
        sts = []
        for rnd in range(1, rounds + 1):
            st = RV.verify_prepare(p, rnd, ["B001"])
            for t in st["tasks"]:
                Path(t["answer"]).write_text(json.dumps({"lens": t["lens"], "round": rnd, "closed": [], "findings": []}), encoding="utf-8")
            RV.verify_gate(p, rnd, ["B001"])
            sts.append(st)
        assert RV.keyframes_block(p) == "" and AP.keyframes_block(p) == ""
        return p, sts

    def blocked(project):
        assert RV.keyframes_block(project)
        assert AP.keyframes_block(project)
        assert EP.build_effective_profile(project)["gates"]["preprod_review"]["status"] == "FAIL"

    ph, (first, second) = _verified("r10_history", 2)
    state_path = ph / "preprod/review/verify_r01_state.json"
    original = json.loads(state_path.read_bytes())
    for change in ({"skipped": ["continuity"]}, {"tasks": original["tasks"][1:]},
                   {"tasks": original["tasks"] + original["tasks"][:1]}):
        state_path.write_text(json.dumps({**original, **change}), encoding="utf-8")
        blocked(ph)
    state_path.write_text(json.dumps(original), encoding="utf-8")
    report_path = ph / RV.REPORT_FILE
    report = json.loads(report_path.read_bytes())
    paths = [Path(st["tasks"][0]["answer"]) for st in (first, second)]
    for i, answer in enumerate(paths):
        doc = json.loads(answer.read_bytes())
        answer.write_text(json.dumps({**doc, "findings": [{}]}), encoding="utf-8")
        if i:
            report["reviewed_hashes"]["verify_answers_sha256"][answer.name] = _sha256_file(answer)
            report_path.write_text(json.dumps(report), encoding="utf-8")
        blocked(ph)
        answer.write_text(json.dumps({**doc, "findings": [{**hard_a, "beat_id": "B001"}]}), encoding="utf-8")
        if i:
            report["reviewed_hashes"]["verify_answers_sha256"][answer.name] = _sha256_file(answer)
        fixed = {**row_fixed, "beat_id": "B001"}
        report["findings"] = [fixed]
        report_path.write_text(json.dumps(report), encoding="utf-8")
        if not i:
            assert RV.keyframes_block(ph) == AP.keyframes_block(ph) == ""
    blocked(ph)
    for rows in ([fixed, fixed], [{**fixed, "status": "waived"}]):
        report["findings"] = rows
        report_path.write_text(json.dumps(report), encoding="utf-8")
        assert RV.keyframes_block(ph) == AP.keyframes_block(ph) == ""

    pending, _ = _verified("r10_pending")
    new_round = RV.verify_prepare(pending, 2, ["B001"])
    assert RV.keyframes_block(pending) == AP.keyframes_block(pending) == ""
    Path(new_round["tasks"][0]["answer"]).write_text(json.dumps({
        "lens": "continuity", "round": 2, "closed": [], "findings": [hard_a],
    }), encoding="utf-8")
    blocked(pending)

    def _inject(p: Path, st: dict, sev: str = "HARD") -> None:
        va = Path(st["tasks"][0]["answer"])
        d = json.loads(va.read_text(encoding="utf-8"))
        d["findings"] = [{"beat_id": "B001", "severity": sev, "class": "PROP_STATE", "finding": "folder vanished"}]
        va.write_text(json.dumps(d), encoding="utf-8")
        rep = json.loads((p / RV.REPORT_FILE).read_text(encoding="utf-8"))
        if isinstance(rep.get("reviewed_hashes"), dict) and isinstance(rep["reviewed_hashes"].get("verify_answers_sha256"), dict):
            rep["reviewed_hashes"]["verify_answers_sha256"][va.name] = _sha256_file(va)
        (p / RV.REPORT_FILE).write_text(json.dumps(rep), encoding="utf-8")

    # (a) Advancing to round 2 after injecting HARD or S1-WARN into round 1 MUST STAY BLOCKED and stamp BOTH invalidation flags
    for sev_h02 in ("HARD", "WARN"):
        p_r1, (st1,) = _verified(f"r9_h02_next_round_{sev_h02}")
        _inject(p_r1, st1, sev_h02)
        assert bool(RV.keyframes_block(p_r1)) and bool(AP.keyframes_block(p_r1)), sev_h02
        st2 = RV.verify_prepare(p_r1, 2, ["B002"])
        for t in st2["tasks"]:
            Path(t["answer"]).write_text(json.dumps({"lens": t["lens"], "round": 2, "closed": [], "findings": []}), encoding="utf-8")
        RV.verify_gate(p_r1, 2, ["B002"])
        rep_r1 = json.loads((p_r1 / RV.REPORT_FILE).read_text(encoding="utf-8"))
        assert rep_r1.get("full_review_invalidated") is True, sev_h02
        assert (rep_r1.get("verify") or {}).get("full_review_invalidated") is True, sev_h02
        assert bool(RV.keyframes_block(p_r1)) and bool(AP.keyframes_block(p_r1)), sev_h02
        assert EP.build_effective_profile(p_r1)["gates"]["preprod_review"]["status"] != "PASS", sev_h02

    # (b) Injecting HARD into round 1 AFTER round 2 already passed -> BLOCKS immediately
    p_r2, (s1_, s2_) = _verified("r9_h02_inject_after_round2", rounds=2)
    _inject(p_r2, s1_)
    assert bool(RV.keyframes_block(p_r2)) and bool(AP.keyframes_block(p_r2))

    # (c) Deleting verify, verify_*_sha256, AND full_review_hashes (even with a bogus anchor in state) while round-1 answer has HARD -> STILL BLOCKS!
    p_del, (s_del,) = _verified("r9_h02_deleted_trail")
    _inject(p_del, s_del)
    sp_del = p_del / "preprod" / "review" / "verify_r01_state.json"
    sd_del = json.loads(sp_del.read_text(encoding="utf-8"))
    sd_del["full_review_anchor"] = "0" * 64
    sp_del.write_text(json.dumps(sd_del), encoding="utf-8")
    rep_del = json.loads((p_del / RV.REPORT_FILE).read_text(encoding="utf-8"))
    rep_del.pop("verify", None)
    rep_del.pop("full_review_hashes", None)
    for vk in ("verify_state_sha256", "verify_answers_sha256"):
        rep_del["reviewed_hashes"].pop(vk, None)
    (p_del / RV.REPORT_FILE).write_text(json.dumps(rep_del), encoding="utf-8")
    assert bool(RV.keyframes_block(p_del)) and bool(AP.keyframes_block(p_del))

    # (d) R9-M04: BOTH sticky invalidation flags tested INDIVIDUALLY on otherwise 100% healthy projects!
    # (d1) top-level full_review_invalidated=True ONLY (verify block clean)
    p_st1, _ = _verified("r9_sticky_top_only")
    rep_st1 = json.loads((p_st1 / RV.REPORT_FILE).read_text(encoding="utf-8"))
    rep_st1["full_review_invalidated"] = True
    (p_st1 / RV.REPORT_FILE).write_text(json.dumps(rep_st1), encoding="utf-8")
    assert bool(RV.keyframes_block(p_st1)) and bool(AP.keyframes_block(p_st1))
    st_n1 = RV.verify_prepare(p_st1, 2, ["B001"])
    for t in st_n1["tasks"]:
        Path(t["answer"]).write_text(json.dumps({"lens": t["lens"], "round": 2, "closed": [], "findings": []}), encoding="utf-8")
    RV.verify_gate(p_st1, 2, ["B001"])
    assert json.loads((p_st1 / RV.REPORT_FILE).read_text(encoding="utf-8"))["keyframes_blocked"] is True

    # (d2) verify["full_review_invalidated"]=True ONLY (NO top-level flag, matching verify_r01_state.json["applied"] & refreshed sha)
    p_st2, _ = _verified("r9_sticky_verify_only")
    rep_st2 = json.loads((p_st2 / RV.REPORT_FILE).read_text(encoding="utf-8"))
    rep_st2.pop("full_review_invalidated", None)
    rep_st2["verify"]["full_review_invalidated"] = True
    vst2_p = p_st2 / "preprod" / "review" / "verify_r01_state.json"
    vst2_d = json.loads(vst2_p.read_text(encoding="utf-8"))
    vst2_d["applied"] = copy.deepcopy(rep_st2["verify"])
    vst2_p.write_text(json.dumps(vst2_d), encoding="utf-8")
    rep_st2["reviewed_hashes"]["verify_state_sha256"] = _sha256_file(vst2_p)
    (p_st2 / RV.REPORT_FILE).write_text(json.dumps(rep_st2), encoding="utf-8")
    assert bool(RV.keyframes_block(p_st2)) and bool(AP.keyframes_block(p_st2))
    RV.verify_gate(p_st2, 1, ["B001"])
    assert json.loads((p_st2 / RV.REPORT_FILE).read_bytes())["keyframes_blocked"] is True
    blocked(p_st2)
    # Restore the original verify-only state for the independent round advance.
    vst2_p.write_text(json.dumps(vst2_d), encoding="utf-8")
    (p_st2 / RV.REPORT_FILE).write_text(json.dumps(rep_st2), encoding="utf-8")
    st_n2 = RV.verify_prepare(p_st2, 2, ["B001"])
    for t in st_n2["tasks"]:
        Path(t["answer"]).write_text(json.dumps({"lens": t["lens"], "round": 2, "closed": [], "findings": []}), encoding="utf-8")
    RV.verify_gate(p_st2, 2, ["B001"])
    assert json.loads((p_st2 / RV.REPORT_FILE).read_text(encoding="utf-8"))["keyframes_blocked"] is True

    # (e) R9-M01: Fresh full review_gate(code_only=False) archives old broken verify trail so BOTH full review AND next verify recover cleanly!
    p_rec, (s_rec,) = _verified("r9_full_review_recovery")
    Path(s_rec["tasks"][0]["answer"]).write_bytes(b"{corrupt")
    assert bool(RV.keyframes_block(p_rec)) and bool(AP.keyframes_block(p_rec))
    rc_rec, _ = RV.review_gate(p_rec, code_only=False)
    assert rc_rec == 0
    assert RV.keyframes_block(p_rec) == "" and AP.keyframes_block(p_rec) == ""
    assert not (p_rec / "preprod" / "review" / "verify_r01_state.json").is_file()
    st_rec2 = RV.verify_prepare(p_rec, 2, ["B001"])
    for t in st_rec2["tasks"]:
        Path(t["answer"]).write_text(json.dumps({"lens": t["lens"], "round": 2, "closed": [], "findings": []}), encoding="utf-8")
    RV.verify_gate(p_rec, 2, ["B001"])
    assert RV.keyframes_block(p_rec) == "" and AP.keyframes_block(p_rec) == ""

    # (f) R9-M01: code-only review after a valid verify keeps PASS, verify block, and full_review_hashes
    p_co, _ = _verified("r9_code_only")
    rc_co, _ = RV.review_gate(p_co, code_only=True)
    assert rc_co == 0
    assert RV.keyframes_block(p_co) == "" and AP.keyframes_block(p_co) == ""
    assert EP.build_effective_profile(p_co)["gates"]["preprod_review"]["status"] == "PASS"
    rep_co = json.loads((p_co / RV.REPORT_FILE).read_text(encoding="utf-8"))
    assert isinstance(rep_co.get("verify"), dict) and isinstance(rep_co.get("full_review_hashes"), dict)

    # R9-H03: location edits (look_verbatim, location.name, set_facts), bare-stub beats.json (with & without PREPROD_REVIEW),
    # and normal full-clip assemble without beats.json on a beat-bound model-first film -> ALL BLOCKED (0 assembler calls)!
    bb_loc = _minimal_bible(extra_rules={"model_first_preprod_v1": True})
    b9 = [
        {"beat_id": "B1", "chapter_id": "CH01", "scene_id": "SC01", "location": "LOC_OFFICE", "characters_present": ["CHAR_MARA"], "framing": "Medium Shot", "action_summary": "Mara opens ledger.", "opening_state": "At desk."},
        {"beat_id": "B2", "chapter_id": "CH01", "scene_id": "SC01", "location": "LOC_OFFICE", "characters_present": ["CHAR_MARA"], "framing": "Medium Close-Up", "action_summary": "Mara signs receipt.", "opening_state": "Open.", "requires_beat_id": "B1"},
    ]
    for mode9 in ("look_verbatim", "location_name", "set_facts"):
        pl = tmp_path / f"r9_h03_{mode9}"
        pl.mkdir()
        comp9 = ScreenplayCompiler.compile_shots(bb_loc, b9, audio_mode="native_drama", strict_bible=True)
        sh9 = [{k: v for k, v in sh.items() if k != "requires_beat_id"} for sh in comp9["shots"]]
        keep9 = copy.deepcopy(sh9[1])
        keep9["shot_id"] = sh9[0]["shot_id"]
        keep9["beat_id"] = "B1"
        keep9.pop("action_summary", None)
        bible9 = copy.deepcopy(bb_loc)
        loc0 = bible9["locations"][0]
        if mode9 == "look_verbatim":
            loc0["look_verbatim"] = str(loc0.get("look_verbatim") or "room") + " with a new green lamp"
        elif mode9 == "location_name":
            loc0["name"] = str(loc0.get("name") or "Office") + " Annex"
        else:
            loc0["set_facts"] = ["brass desk clock on the left corner"]
        (pl / "story_bible.json").write_text(json.dumps(bible9), encoding="utf-8")
        (pl / "beats.json").write_text(json.dumps(b9), encoding="utf-8")
        (pl / "shots_manifest.json").write_text(json.dumps({"shots": [keep9, copy.deepcopy(sh9[1])]}), encoding="utf-8")
        (pl / "verified_clips").mkdir()
        c9 = pl / "verified_clips" / f"{keep9['shot_id']}.mp4"
        c9.write_bytes(b"clip-r9h03")
        fp9 = cli._render_fingerprint(cli.resolve_eval_shot(keep9, pl), False)
        (pl / "qc_audit_report.json").write_text(json.dumps({
            "passed_clips": {keep9["shot_id"]: str(c9)}, "render_fingerprints": {keep9["shot_id"]: fp9},
            "per_shot_qc": {keep9["shot_id"]: {"verdict": "PASS", "sha256": _sha256_file(c9), "fingerprint": fp9}},
        }), encoding="utf-8")
        with patch.object(MasterAssembler, "assemble_project", return_value={"success": False, "error": "stub"}) as mock_asm9:
            capsys.readouterr()
            assert cli.main(["assemble", str(pl), "--allow-missing"]) == 1, mode9
            assert "POST_CUT_CONTINUITY_BROKEN" in capsys.readouterr().out, mode9
            assert mock_asm9.call_count == 0, mode9

    # Bare beat_id-only stub beats.json WITHOUT PREPROD_REVIEW.json AND WITH PREPROD_REVIEW.json, plus missing beats.json on full-clip assemble!
    for bmode in ("bare_no_review", "bare_with_review", "full_clips_no_beats"):
        pb = tmp_path / f"r9_h03_{bmode}"
        pb.mkdir()
        (pb / "story_bible.json").write_text(json.dumps(bb_loc), encoding="utf-8")
        sh_ok = [{k: v for k, v in sh.items() if k != "requires_beat_id"} for sh in ScreenplayCompiler.compile_shots(bb_loc, b9, audio_mode="native_drama", strict_bible=True)["shots"]]
        (pb / "shots_manifest.json").write_text(json.dumps({"shots": sh_ok}), encoding="utf-8")
        (pb / "verified_clips").mkdir()
        passed_m, fps_m, psq_m = {}, {}, {}
        shots_to_fill = sh_ok if bmode == "full_clips_no_beats" else [sh_ok[0]]
        for sf in shots_to_fill:
            cp_f = pb / "verified_clips" / f"{sf['shot_id']}.mp4"
            cp_f.write_bytes(f"clip-{sf['shot_id']}".encode("utf-8"))
            fp_f = cli._render_fingerprint(cli.resolve_eval_shot(sf, pb), False)
            passed_m[sf["shot_id"]] = str(cp_f)
            fps_m[sf["shot_id"]] = fp_f
            psq_m[sf["shot_id"]] = {"verdict": "PASS", "sha256": _sha256_file(cp_f), "fingerprint": fp_f}
        (pb / "qc_audit_report.json").write_text(json.dumps({
            "passed_clips": passed_m, "render_fingerprints": fps_m, "per_shot_qc": psq_m,
        }), encoding="utf-8")
        if bmode == "bare_no_review":
            (pb / "beats.json").write_text(json.dumps([{"beat_id": "B1"}, {"beat_id": "B2"}]), encoding="utf-8")
        elif bmode == "bare_with_review":
            (pb / "beats.json").write_text(json.dumps(b9), encoding="utf-8")
            (pb / RV.REPORT_FILE).write_text(json.dumps({"reviewed_hashes": {"beats_sha256": _sha256_file(pb / "beats.json")}}), encoding="utf-8")
            (pb / "beats.json").write_text(json.dumps([{"beat_id": "B1"}, {"beat_id": "B2"}]), encoding="utf-8")
        cmd_b = ["assemble", str(pb)] if bmode == "full_clips_no_beats" else ["assemble", str(pb), "--allow-missing"]
        with patch.object(MasterAssembler, "assemble_project", return_value={"success": False, "error": "stub"}) as mock_asm_b:
            capsys.readouterr()
            assert cli.main(cmd_b) == 1, bmode
            out_b = capsys.readouterr().out
            assert "POST_CUT_CONTINUITY_BROKEN" in out_b, (bmode, out_b)
            assert mock_asm_b.call_count == 0, bmode

    # R9-H05 + R9-M04(claimed-known): director-pass fills in fresh beats.directed.json PASS assemble; ghost/stale beats FAIL!
    from muse_studio.core import director_wiring as DW
    pd = tmp_path / "r9_h05_directed"
    pd.mkdir()
    (pd / "story_bible.json").write_text(json.dumps(bb_loc), encoding="utf-8")
    (pd / "beats.json").write_text(json.dumps(b9), encoding="utf-8")
    fill = {**b9[0], "beat_id": "B1__dp_prop1", "action_summary": "Mara glances at the ledger."}
    meta = {"class": "prop", "anchor_beat_id": "B1"}
    fill["director_pass"] = {**meta, "inserted": True}
    directed = [b9[0], fill, b9[1]]
    pass_report = {"source_sha256": DW.beats_sha256(b9), "inputs_sha256": DW.inputs_sha256(bb_loc),
                   "added": [{**meta, "beat_id": fill["beat_id"]}]}
    for override in (None, [], "B1__dp_prop1"):
        DW.write_directed(pd, [b9[0], fill, {**b9[1], "requires_beat_id": override}], pass_report)
        effective = cli._effective_beats(pd, bb_loc, b9)
        assert len(effective) == 3 and effective[-1]["requires_beat_id"] == "B1"
    DW.write_directed(pd, directed, pass_report)
    assert cli._effective_beats(pd, bb_loc, b9) == directed
    off = {"world_rules": {}}
    stubs = [{"beat_id": b["beat_id"]} for b in b9]
    (pd / RV.REPORT_FILE).write_text(json.dumps({"reviewed_hashes": {
        "beats_sha256": _sha256_file(pd / "beats.json")}}), encoding="utf-8")
    (pd / "beats.json").write_text(json.dumps(stubs), encoding="utf-8")
    assert set(cli._beats_json_gap(pd, off, stubs, stubs)) == {
        "BEATS_JSON_MALFORMED_OR_STRIPPED", "BEATS_JSON_CHANGED_AFTER_REVIEW"}
    (pd / "beats.json").write_text(json.dumps(b9), encoding="utf-8")
    comp_d = ScreenplayCompiler.compile_shots(bb_loc, directed, audio_mode="native_drama", strict_bible=True)
    sh_d = [{k: v for k, v in sh.items() if k != "requires_beat_id"} for sh in comp_d["shots"]]
    (pd / "shots_manifest.json").write_text(json.dumps({"shots": sh_d}), encoding="utf-8")
    (pd / "verified_clips").mkdir()
    # Keep B1 and fill, drop B2 (causally clean since B2 depends on B1, not vice versa) -> must reach assembler cleanly!
    p_d_clips, p_d_fps, p_d_psq = {}, {}, {}
    for sf in sh_d[:2]:
        c_d = pd / "verified_clips" / f"{sf['shot_id']}.mp4"
        c_d.write_bytes(f"clip-{sf['shot_id']}".encode("utf-8"))
        fp_d = cli._render_fingerprint(cli.resolve_eval_shot(sf, pd), False)
        p_d_clips[sf["shot_id"]] = str(c_d)
        p_d_fps[sf["shot_id"]] = fp_d
        p_d_psq[sf["shot_id"]] = {"verdict": "PASS", "sha256": _sha256_file(c_d), "fingerprint": fp_d}
    (pd / "qc_audit_report.json").write_text(json.dumps({
        "passed_clips": p_d_clips, "render_fingerprints": p_d_fps, "per_shot_qc": p_d_psq,
    }), encoding="utf-8")
    with patch.object(MasterAssembler, "assemble_project", return_value={"success": False, "error": "reached_ok"}) as mock_asm_d:
        capsys.readouterr()
        cli.main(["assemble", str(pd), "--allow-missing"])
        assert mock_asm_d.call_count == 1
    # Now replace shot[1] beat_id with an unmapped ghost beat -> CLI assemble MUST block with BEATS_JSON_EMPTY_OR_UNMAPPED!
    sh_ghost = copy.deepcopy(sh_d)
    sh_ghost[1]["beat_id"] = "B9__ghost"
    (pd / "shots_manifest.json").write_text(json.dumps({"shots": sh_ghost}), encoding="utf-8")
    p_d_fps[sh_ghost[1]["shot_id"]] = cli._render_fingerprint(cli.resolve_eval_shot(sh_ghost[1], pd), False)
    p_d_psq[sh_ghost[1]["shot_id"]]["fingerprint"] = p_d_fps[sh_ghost[1]["shot_id"]]
    (pd / "qc_audit_report.json").write_text(json.dumps({
        "passed_clips": p_d_clips, "render_fingerprints": p_d_fps, "per_shot_qc": p_d_psq,
    }), encoding="utf-8")
    with patch.object(MasterAssembler, "assemble_project", return_value={"success": False, "error": "stub"}) as mock_asm_g:
        capsys.readouterr()
        assert cli.main(["assemble", str(pd), "--allow-missing"]) == 1
        assert "BEATS_JSON_EMPTY_OR_UNMAPPED" in capsys.readouterr().out
        assert mock_asm_g.call_count == 0

    DW.write_directed(pd, [b9[0], {**fill, "beat_id": "B9__ghost"}, b9[1]], pass_report)
    assert cli._effective_beats(pd, bb_loc, b9) == b9
    with patch.object(MasterAssembler, "assemble_project") as ghost_asm:
        assert cli.main(["assemble", str(pd), "--allow-missing"]) == 1
        assert "BEATS_JSON_EMPTY_OR_UNMAPPED" in capsys.readouterr().out
        ghost_asm.assert_not_called()

    # R9-M04: SHOT_NNN order check standalone (bible=None, so no ScreenplayCompiler reference exists)
    seq_beats = [
        {"beat_id": "B1", "location": "LOC_OFFICE", "characters_present": ["CHAR_MARA"], "action_summary": "Mara opens ledger."},
        {"beat_id": "B2", "location": "LOC_OFFICE", "characters_present": ["CHAR_MARA"], "action_summary": "Mara signs receipt.", "requires_beat_id": "B1"},
    ]
    seq_shots = [
        {"shot_id": "SHOT_002_CH01", "beat_id": "B1", "location": "LOC_OFFICE", "characters_present": ["CHAR_MARA"]},
        {"shot_id": "SHOT_001_CH01", "beat_id": "B2", "location": "LOC_OFFICE", "characters_present": ["CHAR_MARA"]},
    ]
    issues_n = [x["issue"] for x in SEQ.merge_and_check_causal_dependencies(seq_beats, seq_shots, all_shots=seq_shots, bible=None)]
    assert any("shot_id_number_order_contradicts_beat_order" in x for x in issues_n), issues_n
    ok_shots = [
        {"shot_id": "SHOT_001_CH01", "beat_id": "B1", "location": "LOC_OFFICE", "characters_present": ["CHAR_MARA"]},
        {"shot_id": "SHOT_002_CH01", "beat_id": "B2", "location": "LOC_OFFICE", "characters_present": ["CHAR_MARA"]},
    ]
    assert not [x for x in SEQ.merge_and_check_causal_dependencies(seq_beats, ok_shots, all_shots=ok_shots, bible=None)
                if "number_order" in x["issue"]]

    # R9-H04: explicit QC reject override with placeholder or null reviewer fails in BOTH ON and OFF modes (QC, deliver, assemble);
    # omitted reviewer in OFF mode STILL fails --strict-release deliver!
    for mf in (True, False):
        proj, m_mp4, m_sha = _setup_deliver_project(tmp_path / f"r9_deliv_{mf}", model_first=mf)
        srt_f = proj / "MASTER_OUTPUT" / "final_master_1080p.srt"
        srt_f.write_text("1\n00:00:00,000 --> 00:00:04,000\nThe deadline is midnight.\n", encoding="utf-8")
        rf, af = _valid_attestation(m_sha, "MASTER_OUTPUT/final_master_1080p.srt", _sha256_file(srt_f))
        (proj / DeliveryPackager.RIGHTS_LEDGER_NAME).write_text(json.dumps(rf), encoding="utf-8")
        (proj / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps(af), encoding="utf-8")
        fsrc_f = proj / "source_original.fountain"
        fsrc_f.write_text("INT. OFFICE - NIGHT\n\nMARA\nThe deadline is midnight.\n", encoding="utf-8")
        bfd = json.loads((proj / "story_bible.json").read_text(encoding="utf-8"))
        bfd["source_script_path"] = str(fsrc_f)
        (proj / "story_bible.json").write_text(json.dumps(bfd), encoding="utf-8")
        ml_f = proj / "MASTER_OUTPUT" / "master_lock.json"
        ml_fd = json.loads(ml_f.read_text(encoding="utf-8"))
        ml_fd["super_log"] = [{"shot_id": "SHOT_001_CH01", "kind": "card", "text": "The deadline is midnight.", "t0_s": 0.0, "t1_s": 4.0}]
        ml_f.write_text(json.dumps(ml_fd), encoding="utf-8")
        assert cli._master_story_fact_gate(proj, {**bfd, "world_rules": {**(bfd.get("world_rules") or {}), "model_first_preprod_v1": True}}, m_mp4)["ok"] is True
        kit_f = _materialize_fake_kit(proj / "MASTER_OUTPUT" / "DELIVERY_KIT")
        qc_p = proj / "qc_audit_report.json"
        qc0 = json.loads(qc_p.read_text(encoding="utf-8"))
        c1 = qc0["per_shot_qc"]["SHOT_001_CH01"]["sha256"]
        fp0 = qc0["render_fingerprints"]["SHOT_001_CH01"]

        def _qc_rev(approved_by, omit_reviewer: bool = False):
            pin_r = {"allow_qc_reject": True, "why": "usable window", "trim_in_s": 0.0, "trim_out_s": 5.0}
            if not omit_reviewer:
                pin_r["approved_by"] = approved_by
            return {**qc0, "per_shot_qc": {"SHOT_001_CH01": {
                "verdict": "PASS", "selected_by": "promote-take", "sha256": c1, "copy_sha256": c1, "fingerprint": fp0,
                "original_qc_verdict": "REJECT", "pin": pin_r,
            }}}

        with (
            patch.object(MasterAssembler, "_probe_duration", return_value=5.0),
            patch.object(DeliveryPackager, "build_delivery_kit", return_value=dict(kit_f)),
        ):
            qc_p.write_text(json.dumps(_qc_rev("lead_editor")), encoding="utf-8")
            assert EP.build_effective_profile(proj)["gates"]["qc_audit"]["status"] == "PASS", mf
            assert cli.main(["deliver", str(proj), "--strict-release"]) == 0, mf
            capsys.readouterr()
            for ph in ("N/A", None, "unknown", "tbd", ""):
                qc_p.write_text(json.dumps(_qc_rev(ph)), encoding="utf-8")
                assert EP.build_effective_profile(proj)["gates"]["qc_audit"]["status"] == "FAIL", (mf, ph)
                assert cli.main(["deliver", str(proj), "--strict-release"]) == 2, (mf, ph)
                capsys.readouterr()
                with patch.object(MasterAssembler, "assemble_project", return_value={"success": False}) as mock_asm_r:
                    assert cli.main(["assemble", str(proj)]) == 1, (mf, ph)
                    capsys.readouterr()
                    assert mock_asm_r.call_count == 0, (mf, ph)
            # Omitting approved_by completely MUST STILL FAIL --strict-release deliver in BOTH ON and OFF modes!
            qc_p.write_text(json.dumps(_qc_rev(None, omit_reviewer=True)), encoding="utf-8")
            assert cli.main(["deliver", str(proj), "--strict-release"]) == 2, mf
            capsys.readouterr()
            assert EP.build_effective_profile(proj)["gates"]["delivery_release"]["status"] == "FAIL", mf

    # R9-M02 / R9-M03 / R9-M04(missing_by_shot non-zero mapping) on strict delivery
    proj2, m2, m2_sha = _setup_deliver_project(tmp_path / "r9_deliv_manifest", model_first=True)
    srt2 = proj2 / "MASTER_OUTPUT" / "final_master_1080p.srt"
    srt2.write_text("1\n00:00:00,000 --> 00:00:04,000\nThe deadline is midnight.\n", encoding="utf-8")
    r2, a2 = _valid_attestation(m2_sha, "MASTER_OUTPUT/final_master_1080p.srt", _sha256_file(srt2))
    (proj2 / DeliveryPackager.RIGHTS_LEDGER_NAME).write_text(json.dumps(r2), encoding="utf-8")
    (proj2 / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps(a2), encoding="utf-8")
    fsrc2 = proj2 / "source_original.fountain"
    fsrc2.write_text("INT. OFFICE - NIGHT\n\nMARA\nThe deadline is midnight.\n", encoding="utf-8")
    b2d = json.loads((proj2 / "story_bible.json").read_text(encoding="utf-8"))
    b2d["source_script_path"] = str(fsrc2)
    (proj2 / "story_bible.json").write_text(json.dumps(b2d), encoding="utf-8")
    ml2 = proj2 / "MASTER_OUTPUT" / "master_lock.json"
    ml2d = json.loads(ml2.read_text(encoding="utf-8"))
    ml2d["super_log"] = [{"shot_id": "SHOT_001_CH01", "kind": "card", "text": "The deadline is midnight.", "t0_s": 0.0, "t1_s": 4.0}]
    ml2.write_text(json.dumps(ml2d), encoding="utf-8")
    assert cli._master_story_fact_gate(proj2, b2d, m2)["ok"] is True
    kit2 = _materialize_fake_kit(proj2 / "MASTER_OUTPUT" / "DELIVERY_KIT")
    with (
        patch.object(MasterAssembler, "_probe_duration", return_value=5.0),
        patch.object(DeliveryPackager, "build_delivery_kit", return_value=dict(kit2)),
    ):
        assert cli.main(["deliver", str(proj2), "--strict-release"]) == 0
        capsys.readouterr()
        pm2 = proj2 / "preprod" / "manifest.json"
        pm2.parent.mkdir(parents=True, exist_ok=True)
        for tag_m, body_m in (("null_source", {"source_path": None}), ("empty_obj", {}), ("list", []), ("number", 42)):
            pm2.write_text(json.dumps(body_m), encoding="utf-8")
            assert EP.build_effective_profile(proj2)["gates"]["story_fact_audit"]["status"] == "FAIL", tag_m
            assert cli.main(["deliver", str(proj2), "--strict-release"]) == 2, tag_m
            capsys.readouterr()
        pm2.unlink()
        # R9-M04: non-zero MEDIUM MISSING_CARRIER missing_by_shot equality check isolated directly!
        sfa_med_ok = {
            "version": 1, "plan_only": False, "gate_ok": True, "verification_status": "PASS",
            "master_mp4": m2.name, "master_sha256": m2_sha, "master_lock_sha256": _sha256_file(ml2),
            "facts": [{"shot_id": "SHOT_001_CH01", "kind": "NUMBER", "text": "4187", "value": 4187.0, "unit": None, "status": "MISSING_CARRIER", "severity": "MEDIUM", "carriers": []}],
            "facts_total": 1, "missing_total": 1, "missing_high": 0,
            "missing_by_shot": {"SHOT_001_CH01": ["NUMBER:4187"]}, "unreadable": [],
        }
        ok_med, errs_med = DeliveryPackager.validate_story_fact_audit_doc(
            sfa_med_ok, master_mp4_name=m2.name, master_sha256=m2_sha, master_lock_sha256=_sha256_file(ml2),
            master_lock=ml2d, strict_release=True,
        )
        assert ok_med and errs_med == [], errs_med
        sfa_med_bad = {**sfa_med_ok, "missing_by_shot": {"SHOT_001_CH01": ["NUMBER:99"]}}
        ok_med_b, errs_med_b = DeliveryPackager.validate_story_fact_audit_doc(
            sfa_med_bad, master_mp4_name=m2.name, master_sha256=m2_sha, master_lock_sha256=_sha256_file(ml2),
            master_lock=ml2d, strict_release=True,
        )
        assert (not ok_med_b) and any("missing_by_shot" in e for e in errs_med_b), errs_med_b
        for tag_b, body_b in (
            ("two_bom", "\ufeff\ufeffWEBVTT\n\n00:00:00.000 --> 00:00:02.000\nLine.\n"),
            ("three_bom", "\ufeff\ufeff\ufeffWEBVTT\n\n00:00:00.000 --> 00:00:02.000\nLine.\n"),
        ):
            vb = proj2 / "MASTER_OUTPUT" / f"{tag_b}.vtt"
            vb.write_text(body_b, encoding="utf-8")
            (proj2 / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps({
                **a2, "subtitles": {"burned_in_languages": [], "srt_path": f"MASTER_OUTPUT/{tag_b}.vtt", "srt_sha256": _sha256_file(vb)},
            }), encoding="utf-8")
            assert cli.main(["deliver", str(proj2), "--strict-release"]) == 2, tag_b
            assert "valid SRT/VTT cue file" in capsys.readouterr().out, tag_b
        one = proj2 / "MASTER_OUTPUT" / "one_bom.vtt"
        one.write_text("\ufeffWEBVTT\n\n00:00:00.000 --> 00:00:02.000\nLine.\n", encoding="utf-8")
        (proj2 / DeliveryPackager.DELIVERY_ATTESTATION_NAME).write_text(json.dumps({
            **a2, "subtitles": {"burned_in_languages": [], "srt_path": "MASTER_OUTPUT/one_bom.vtt", "srt_sha256": _sha256_file(one)},
        }), encoding="utf-8")
        assert cli.main(["deliver", str(proj2), "--strict-release"]) == 0
        capsys.readouterr()
