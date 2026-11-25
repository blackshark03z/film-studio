"""I2: the Muse session id on the job-dir ledger and the dispatch receipt is informational only. Every intake verdict
for a job dir is identical with and without it (docs/muse/I2_NOTES.md s2.3)."""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest

from film_pipeline.agentic import lane_intake as LI
from s2_lite_support import make_world
from test_s2_lite_intake import intake, kinds, states

SID = "sess_0123abcd"


def job_ledger(w: Any, status: str, *, sid: bool, conflict: bool = False) -> None:
    now = time.time() - 30.0
    entries = []
    for i, s in enumerate(w.slots):
        e = {"batch_id": w.request["batch_id"], "slot_id": s["slot_id"], "shot_id": s["shot_id"],
             "child_key": s["child_key"], "submitted_at": "2026-11-26T00:00:00Z", "submitted_epoch": now,
             "status": status, "result_eligible": status == "RESOLVED"}
        if sid:
            e["muse_session_id"] = SID
            if conflict and i == 0:
                e["muse_session_id_conflict"] = True
        entries.append(e)
    (w.job_dir / "unconfirmed_submissions.json").write_text(json.dumps({"ttl_min": 60, "entries": entries}),
                                                             encoding="utf-8")


def receipt(w: Any, *, sid: bool) -> None:
    bid = w.request["batch_id"]
    rec = {"schema": 1, "account_id": w.request["account_id"], "handoff_zip": f"{bid}_handoff.zip",
           "expected_result_zip": f"{bid}_result.zip", "submitted_at": "", "submitted_epoch": time.time() - 30.0,
           "chat_url": ""}
    if sid:
        rec.update({"muse_session_id": SID, "muse_session_source": "sessions.list"})
    (w.batch_dir() / "dispatch_receipt.json").write_text(json.dumps(rec), encoding="utf-8")


def build(tmp_path: Path, name: str, scenario: str, *, sid: bool) -> Any:
    w = make_world(tmp_path / name)
    if scenario == "clean":
        w.clean_run()
        job_ledger(w, "RESOLVED", sid=sid)
    elif scenario in ("ambiguous", "ambiguous_no_receipt"):   # sent, no result, no lane_result: every child held
        assert w.check(0, 1)["go"]
        w.write_ledger([w.attempt(0), w.attempt(1)])
        job_ledger(w, "UNCONFIRMED", sid=sid, conflict=True)
    elif scenario == "unconfirmed_lane":    # a lane result that names the session in its unconfirmed list
        assert w.check(0, 1)["go"]
        w.write_ledger([w.attempt(0), w.attempt(1)])
        job_ledger(w, "UNCONFIRMED", sid=sid)
        extra = json.loads((w.job_dir / "unconfirmed_submissions.json").read_text(encoding="utf-8"))["entries"]
        w.write_lane_result([w.lane_child(i, "AMBIGUOUS", reason="SUBMITTED_NO_RESULT") for i in range(2)],
                            unconfirmed_submissions=extra)
    if scenario != "ambiguous_no_receipt":   # without a receipt the ledger entries are the only send trace
        receipt(w, sid=sid)
    return w


def verdicts(w: Any) -> dict[str, Any]:
    job, bd = w.job_dir, w.batch_dir()
    lane = json.loads((job / "lane_result.json").read_text(encoding="utf-8")) if (job / "lane_result.json").exists() \
        else None
    return {
        "marks": LI.read_job_marks(job),
        "entries_problem": LI._job_ledger_entries(job)[1],
        "traces": [LI._send_traces(job, bd, w.request, s) for s in w.request["slots"]],
        "epochs": sorted(src for _, src in LI._send_epochs(job, bd, lane)),
    }


EXPECTED = {"clean": ("REGISTERED", "RESULT_EXACT_EVIDENCE"),
            "ambiguous": ("AMBIGUOUS", "LANE_RESULT_MISSING"),
            "ambiguous_no_receipt": ("AMBIGUOUS", "LANE_RESULT_MISSING"),
            "unconfirmed_lane": ("AMBIGUOUS", "LANE_CUSTODY_AMBIGUOUS")}


@pytest.mark.parametrize("scenario", sorted(EXPECTED))
def test_session_id_changes_no_intake_verdict(tmp_path: Path, scenario: str) -> None:
    a = build(tmp_path, "without", scenario, sid=False)
    b = build(tmp_path, "with", scenario, sid=True)
    assert verdicts(a) == verdicts(b)
    assert all(verdicts(b)["traces"])                     # the scenario really has send traces to compare
    out_a, out_b = intake(a), intake(b)
    assert out_a["state"] == out_b["state"] == EXPECTED[scenario][0]
    assert {r for _, r in states(b).values()} == {EXPECTED[scenario][1]}
    assert sorted(states(a).values()) == sorted(states(b).values())
    assert kinds(a) == kinds(b)


def test_session_id_stages_the_same_file_set(tmp_path: Path) -> None:
    a = build(tmp_path, "without", "clean", sid=False)
    b = build(tmp_path, "with", "clean", sid=True)
    staged = []
    for w, tag in ((a, "a"), (b, "b")):
        roots = (tmp_path / f"stage_{tag}1", tmp_path / f"stage_{tag}2")
        staged.append(LI.stage(w.job_dir, LI.discover(w.job_dir, w.request), roots))
    assert set(staged[0]) == set(staged[1])
    assert "unconfirmed_submissions.json" in staged[0]
