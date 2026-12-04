"""Tests for `--reconcile-prepared` closing interrupted pre-send jobs after `broker settle-not-sent`."""
from __future__ import annotations

import json

from test_s2_lite_intake import _frozen, _lease_state, attempt_of, intake, states
from s2_lite_support import make_world


def _crashed_presend_world(tmp_path, *, stage_rows=None, ledger_entries=None, simulate=False, settle_broker=True):
    w = make_world(tmp_path, n=2)
    w.write_ledger([w.attempt(0, "PENDING_SEND"), w.attempt(1, "PENDING_SEND")])
    (w.job_dir / "render_fingerprints.json").write_text(json.dumps({
        "batch_id": w.job["job_dir"], "simulate": simulate, "shots": {},
    }), encoding="utf-8")
    (w.batch_dir()).mkdir(parents=True, exist_ok=True)
    if ledger_entries is None:
        ledger_entries = [
            {"batch_id": w.job["job_dir"], "slot_id": w.slot(i)["slot_id"], "status": "PENDING_SEND",
             "result_eligible": False}
            for i in (0, 1)
        ]
    (w.job_dir / "unconfirmed_submissions.json").write_text(json.dumps({"entries": ledger_entries}), encoding="utf-8")
    if stage_rows is None:
        stage_rows = [{"job_dir": w.job["job_dir"], "stage": s} for s in ("producer.record_attempt", "producer.browser_start")]
    (w.job_dir / "timings.jsonl").write_text("\n".join(json.dumps(r) for r in stage_rows) + "\n", encoding="utf-8")
    assert intake(w)["state"] == "AMBIGUOUS"
    assert {r for _s, r in states(w).values()} == {"CHILD_PREPARING_WITH_EVIDENCE"}
    if settle_broker:
        for i in (0, 1):
            assert w.settle_not_sent(i)["ok"]
    return w


def test_reconcile_prepared_closes_crashed_presend_job_after_broker_settle_not_sent(tmp_path):
    w = _crashed_presend_world(tmp_path / "ok")
    out = intake(w, reconcile_prepared=True)
    assert out["ok"] and out["state"] == "NOT_SENT", out
    assert set(states(w).values()) == {("NOT_SENT", "BROKER_COMMITTED_NOT_SENT")}
    assert all(attempt_of(w, i)["status"] == "RESOLVED" and attempt_of(w, i)["reason"] == "NOT_SENT"
               and attempt_of(w, i)["fenced"] is True for i in (0, 1))
    assert out["post"].get("broker_settled") is True and _lease_state(w) == "RELEASED"


def test_reconcile_prepared_refuses_crashed_job_with_send_stage_or_unsettled_broker(tmp_path):
    for label, kw in (
        ("upload_stage", {"stage_rows": [{"job_dir": "x", "stage": "producer.upload"}]}),
        ("prompt_send_stage", {"stage_rows": [{"job_dir": "x", "stage": "producer.prompt_send"}]}),
        ("result_eligible_true", {"ledger_entries": [{"slot_id": "shot_01", "status": "PENDING_SEND", "result_eligible": True}]}),
        ("unconfirmed", {"ledger_entries": [{"slot_id": "shot_01", "status": "UNCONFIRMED", "result_eligible": False}]}),
        ("simulated", {"simulate": True}),
        ("broker_not_settled", {"settle_broker": False}),
    ):
        w = _crashed_presend_world(tmp_path / label, **kw)
        if "stage" in label:
            (w.job_dir / "timings.jsonl").write_text(
                json.dumps({"job_dir": w.job["job_dir"], "stage": kw["stage_rows"][0]["stage"]}) + "\n",
                encoding="utf-8",
            )
        before = _frozen(w)
        out = intake(w, reconcile_prepared=True)
        assert not out["ok"] and out["code"] == "RECONCILE_NOT_APPLICABLE" and out["changed"] is False, (label, out)
        assert _frozen(w) == before, label
