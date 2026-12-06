"""Regression suite for Dev Package #37 (film-lessons from E8 round_208):
1. Unpaid 24h account quota-outs (`producer_rc == EXIT_QUOTA_OUT` or `"daily video limit ... no video was produced"`)
   refund `attempts` via `_quota_refund` instead of burning `max_attempts_per_shot` and falsely `CAPPING` shots
   (`SHOT_001_CH01`, `SHOT_006_CH01`, `SHOT_008_CH01`), and do NOT trip the service `vbreaker`.
2. Mid-take `HARD_CUT` + late `FACE_IDENTITY_DRIFT` (`_drift_in_take`) resends the video take once (`RETRY_TAKE:IDENTITY_DRIFT_IN_TAKE`)
   instead of immediately destroying a clean keyframe via `restage_clean_character_still` (`SHOT_131_CH05`).
3. Explicitly `AP.approve`-signed stills (`reason == "AGENT_REVIEW_PASS:..."`) are protected from silent automatic
   `redo=True` overwrite in `_restage` (`SHOT_159_CH06`), retrying the video take within `max_attempts` and flagging
   `RESTAGE_SIGNED_STILL` only at the cap.
"""
from __future__ import annotations

import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

from film_pipeline.agentic import lane_autopilot as AP
from film_pipeline.agentic import lane_runner as LR
from test_s1_autopilot import World


def test_quota_unrendered_video_wave_refunds_attempts_and_keeps_vbreaker_closed(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("AFP_AUTOPILOT_NO_PROBE_CHECK", "1")
    w = World(tmp_path, stills=("S1",), video=("V1",), needs={"V1": ["S1"]}, max_attempts_per_shot=2)
    (w.muse / "story_bible.json").write_text(json.dumps({"world_rules": {"lane_stability_v1": True}}), encoding="utf-8")

    # Simulate 3 consecutive unpaid 24h account quota-outs (exceeding max_attempts_per_shot=2!) followed by a clean render:
    quota_calls = [0]
    orig_round = w.run_round

    def run_round(plan_path, *args, **kwargs):
        plan = json.loads(Path(plan_path).read_text(encoding="utf-8"))
        waves = plan.get("waves") or []
        if waves and waves[0].get("kind") == "video" and quota_calls[0] < 3:
            quota_calls[0] += 1
            wid = waves[0]["wave_id"]
            jd = f"job_q_{quota_calls[0]}"
            jdir = w.muse / "jobs" / jd / "BATCHES_V2" / jd
            jdir.mkdir(parents=True, exist_ok=True)
            (jdir / "V1_receipt.json").write_text(
                json.dumps({"shot_id": "V1", "status": "failed", "error": "daily video limit for the last 24 hours reached (429) - no video was produced"}),
                encoding="utf-8",
            )
            return {
                "waves": {
                    wid: {
                        "state": "FAILED",
                        "account": "acc_1",
                        "job_dir": jd,
                        "producer_rc": LR.EXIT_QUOTA_OUT,
                        "intake_code": "OK",
                        "intake_state": "FAILED",
                        "children": [["V1", "FAILED_TERMINAL"]],
                    }
                }
            }, 1
        return orig_round(plan_path, *args, **kwargs)

    w.run_round = run_round
    out, rc = w.go()
    assert (rc, out["code"]) == (0, "DONE"), out
    st = w.state()
    assert st["video"]["V1"]["status"] == "PASS"
    assert st["video"]["V1"]["quota_refunds"] == 3
    assert st.get("vbreaker", {}).get("open") is not True


def test_hard_cut_plus_late_face_drift_resends_take_instead_of_destroying_still(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("AFP_AUTOPILOT_NO_PROBE_CHECK", "1")
    w = World(tmp_path, stills=("S1",), video=("V1",), needs={"V1": ["S1"]}, max_attempts_per_shot=3)
    w.video_script["V1"] = [
        (
            "QC_REJECT",
            [
                "DEFECT_HARD_CUT: hard cut at 4.17s inside the kept window",
                "DEFECT_FACE_IDENTITY_DRIFT: CHAR_CRAIG no longer looks like its anchor from 3.8s (min 0.14, median 0.36).",
            ],
        ),
        "PASS",
    ]
    out, rc = w.go()
    assert (rc, out["code"]) == (0, "DONE"), out
    st = w.state()
    # S1 was promoted once and never re-queued/redone because take 1's late drift + hard cut triggered resend_take:
    promotes = [c for c in w.muse_calls if c[3] == "lane-design" and c[5] == "promote"]
    assert len(promotes) == 1
    assert st["video"]["V1"]["drift_resent"] is True


def test_agent_approved_still_is_never_silently_redone_by_video_restage(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("AFP_AUTOPILOT_NO_PROBE_CHECK", "1")
    w = World(tmp_path, stills=("S1",), video=("V1",), needs={"V1": ["S1"]}, max_attempts_per_shot=2)
    w.spec["run_id"] = "r1"
    AP._write_json(w.spec_path, w.spec)
    cfg, err = AP._parse_spec(w.spec)
    assert not err
    st = AP._new_state("r1", cfg)
    st["stills"]["S1"].update(status="FLAGGED", reason="KF_UNVERIFIED_BY_DESIGN:ots")
    st["video"]["V1"].update(status="FLAGGED", reason="STILL_FLAGGED:S1")
    AP._write_json(w.film / "_autopilot" / "r1" / "autopilot_state.json", st)

    kf = tmp_path / "S1_v1_t3.png"
    kf.write_bytes(b"clean-approved-still")
    (w.muse / "assets" / "setups").mkdir(parents=True, exist_ok=True)
    (w.muse / "assets" / "setups" / "S1.png").write_bytes(b"clean-approved-still")
    res, rc = AP.approve(w.spec_path, [f"S1={kf}"], "visually verified clean still", muse_cmd=lambda argv: (0, '{"ok": true}'))
    assert rc == 0, res

    # Video fails all-frames identity drift twice: S1 stays PASS (never redone!), V1 retries once then flags RESTAGE_SIGNED_STILL:
    w.video_script["V1"] = [
        ("QC_REJECT", ["DEFECT_FACE_IDENTITY_DRIFT: CHAR_A no longer looks like its anchor (min 0.15, median 0.24)."]),
        ("QC_REJECT", ["DEFECT_FACE_IDENTITY_DRIFT: CHAR_A no longer looks like its anchor (min 0.15, median 0.24)."]),
    ]
    out, run_rc = w.go(run_id="r1")
    assert run_rc == 1
    final_st = w.state()
    assert final_st["stills"]["S1"]["status"] == "PASS"
    assert final_st["stills"]["S1"]["redo"] is False
    assert final_st["video"]["V1"]["status"] == "FLAGGED"
    assert final_st["video"]["V1"]["reason"] in ("ESCALATE_TO_TECH_LEAD", "RESTAGE_SIGNED_STILL")
