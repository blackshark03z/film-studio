"""Dev Package #49: wave-scoped QC on reconcile_held + automatic reclassify before late-result intake.

Fixes two live production bottlenecks observed on E8 / E14:
1. `_intake_argv()` omitted `--qc-scope wave`, causing every `reconcile_held` job intake to trigger
   a full-project 160-shot `qc-audit` (10-15 min CPU) instead of auditing only that job's wave shots.
2. When `pool_runner recover-result` exits 0 on a batch whose zip already existed on disk with a
   misclassified `lane_result.json` (`status != "OK"` and neither `late_recovery` nor `reclassified`),
   `lane intake --reconcile-late-result` failed with `AFP_EVIDENCE_CONFLICT` until an operator ran
   `pool_runner reclassify <job_dir>`. `reconcile_held()` now runs `reclassify` automatically first.
"""
from __future__ import annotations

import json
from pathlib import Path

from test_s1_autopilot import World


def test_reconcile_held_passes_wave_qc_scope_on_intake(tmp_path: Path) -> None:
    w = World(tmp_path, stills=(), video=("V1",), needs={})
    w.video_script["V1"] = ["LANE_CUSTODY_AMBIGUOUS"]
    cleared = {"n": 0}

    def custody(jd, info):
        cleared["n"] += 1
        return (cleared["n"] > 1, "")

    w.custody = custody

    def lane_cmd(argv):
        w.lane_calls.append(list(argv))
        if "intake" in argv:
            w.report["failed_or_missing"] = []
            w.report["passed_clips"]["V1"] = "v1.mp4"
            (w.muse / "qc_audit_report.json").write_text(json.dumps(w.report), encoding="utf-8")
        return 0, "{}"

    out, code = w.go(lane_cmd=lane_cmd)
    assert not out["held"]
    intakes = [c for c in w.lane_calls if "intake" in c]
    assert intakes, "expected at least one reconcile intake call"
    for call in intakes:
        assert "--qc-scope" in call
        idx = call.index("--qc-scope")
        assert call[idx + 1] == "wave"


def test_reconcile_held_runs_reclassify_when_lane_result_misclassified(tmp_path: Path) -> None:
    w = World(tmp_path, stills=(), video=("V1",), needs={})
    w.video_script["V1"] = ["LANE_CUSTODY_AMBIGUOUS"]
    cleared = {"n": 0}

    def custody(jd, info):
        cleared["n"] += 1
        return (cleared["n"] > 1, "")

    w.custody = custody

    def lane_cmd(argv):
        w.lane_calls.append(list(argv))
        if "recover-result" in argv:
            jobp = Path(argv[argv.index("recover-result") + 1])
            jobp.mkdir(parents=True, exist_ok=True)
            (jobp / "lane_result.json").write_text(
                json.dumps({"status": "INCOMPLETE", "reason": "SLOTS_NOT_ALL_RESULT"}),
                encoding="utf-8",
            )
            return 0, "{}"
        if "reclassify" in argv:
            jobp = Path(argv[argv.index("reclassify") + 1])
            (jobp / "lane_result.json").write_text(
                json.dumps({"status": "OK", "reclassified": {"at": "2026-12-07T00:00:00Z"}}),
                encoding="utf-8",
            )
            return 0, "{}"
        if "intake" in argv:
            w.report["failed_or_missing"] = []
            w.report["passed_clips"]["V1"] = "v1.mp4"
            (w.muse / "qc_audit_report.json").write_text(json.dumps(w.report), encoding="utf-8")
            return 0, "{}"
        return 0, "{}"

    out, code = w.go(lane_cmd=lane_cmd)
    assert not out["held"]
    assert len(w.lane_calls) >= 3
    assert "recover-result" in w.lane_calls[0]
    assert "reclassify" in w.lane_calls[1]
    assert "--reconcile-late-result" in w.lane_calls[2]


def test_reconcile_held_skips_reclassify_when_late_result_already_recorded(tmp_path: Path) -> None:
    """When recover-result downloads a late zip (e.g. 429 FAILED_TERMINAL VM receipt), it writes
    `late_result` (not `late_recovery`) into `lane_result.json`. `reconcile_held` must NOT run
    `reclassify` on top of `late_result`, or `AFP_EVIDENCE_CONFLICT` would reject reconciliation.
    """
    w = World(tmp_path, stills=(), video=("V1",), needs={})
    w.video_script["V1"] = ["LANE_CUSTODY_AMBIGUOUS"]
    cleared = {"n": 0}

    def custody(jd, info):
        cleared["n"] += 1
        return (cleared["n"] > 1, "")

    w.custody = custody

    def lane_cmd(argv):
        w.lane_calls.append(list(argv))
        if "recover-result" in argv:
            jobp = Path(argv[argv.index("recover-result") + 1])
            jobp.mkdir(parents=True, exist_ok=True)
            (jobp / "lane_result.json").write_text(
                json.dumps(
                    {
                        "status": "FAILED",
                        "reason": "QUOTAEXCEEDEDEXCEPTION",
                        "late_result": {"at": "2026-12-07T00:00:00Z", "result_zip": "b_result.zip"},
                    }
                ),
                encoding="utf-8",
            )
            return 0, "{}"
        if "intake" in argv:
            w.report["failed_or_missing"] = []
            w.report["passed_clips"]["V1"] = "v1.mp4"
            (w.muse / "qc_audit_report.json").write_text(json.dumps(w.report), encoding="utf-8")
            return 0, "{}"
        return 0, "{}"

    out, code = w.go(lane_cmd=lane_cmd)
    assert not out["held"]
    assert all("reclassify" not in c for c in w.lane_calls)

