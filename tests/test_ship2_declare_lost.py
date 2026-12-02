"""WP ship2-readiness W2: a held job on a removed account is declared lost: FAILED_TERMINAL / DECLARED_LOST in the jobs
DB, RESOLVED / LOST in the film ledger (not a paid render), broker children settled at spent 0. Fixtures only: the account
list is injected, no Muse process, no real account file."""
from __future__ import annotations

import json
import sqlite3
from types import SimpleNamespace

import pytest

from film_pipeline.agentic import lane_autopilot as AP
from film_pipeline.agentic import lane_intake as LI
from test_s1_autopilot import World as APWorld
from test_s2_lite_intake import attempt_of, intake, states
from test_ship2_not_delivered import _flag, _frozen, _put, _sent, _shape_handoff_found_false, _zip

WHY = "account removed on the owner's order, result unrecoverable"


def _others():
    return {"acct-other"}, ""


def _remove_account(w):
    with sqlite3.connect(w.broker.db_path) as conn:
        conn.execute("DELETE FROM accounts WHERE account_id = ?", (w.request["account_id"],))


def _held(tmp_path, *, lane=True, remove=True):
    """A sent batch the first intake left held (lane_stability_v1 off, so nothing closes by itself)."""
    w = _sent(tmp_path, flag=False)
    if not lane:
        (w.job_dir / "lane_result.json").unlink()
    first = intake(w)
    assert first["state"] == "AMBIGUOUS", first
    if remove:
        _remove_account(w)
    return w


def _lose(w, **kw):
    kw.setdefault("account_lister", _others)
    kw.setdefault("lost_reason", WHY)
    return intake(w, declare_lost=True, **kw)


def _audit(w):
    with sqlite3.connect(w.broker.db_path) as conn:
        return conn.execute("SELECT child_key, reason FROM child_audit WHERE lease_key = ? AND action = "
                            "'RECONCILE_DECLARED_LOST' ORDER BY child_key", (w.lease_key,)).fetchall()


def _assert_lost(w):
    assert w.store.find_job(w.job["job_key"])["state"] == "FAILED"
    assert set(states(w).values()) == {("FAILED_TERMINAL", LI.DECLARED_LOST)}, states(w)
    for i in range(len(w.slots)):
        a = attempt_of(w, i)
        assert (a["status"], a["reason"], a["fenced"]) == ("RESOLVED", "LOST", True)
        assert a["reason"] not in AP.PAID_RESOLVED
        assert WHY in a["history"][-1]["note"]
        row = w.child_row(i)
        assert row["final"] == 1 and row["spent"] == 0
    assert w.store.find_job(w.job["job_key"])["broker_settled"] == 1
    rows = _audit(w)
    assert len(rows) == len(w.slots) and all(WHY in r[1] for r in rows)


@pytest.mark.parametrize("lane", [True, False], ids=["custody_ambiguous", "lane_result_missing"])
def test_a_held_job_on_a_removed_account_is_closed_as_lost(tmp_path, lane):
    w = _held(tmp_path, lane=lane)
    before = _frozen(w)
    plan = _lose(w, dry_run=True)
    assert plan["code"] == "DRY_RUN" and len(plan["plan"]) == len(w.slots), plan
    assert _frozen(w) == before and _audit(w) == []
    out = _lose(w)
    assert out["ok"], out
    _assert_lost(w)


def test_handoff_missing_receipts_and_a_hand_resolved_attempt_do_not_block(tmp_path):
    w = _held(tmp_path)
    _shape_handoff_found_false(w)
    w.write_ledger([w.attempt(i, "RESOLVED", reason="NOT_SENT", fenced=True) for i in range(len(w.slots))])
    out = _lose(w)
    assert out["ok"], out
    _assert_lost(w)


@pytest.mark.parametrize("lister", [
    lambda w: ({w.request["account_id"], "acct-other"}, ""),
    lambda w: (None, "the account probe exited 1"),
    lambda w: (set(), ""),
], ids=["still_listed", "probe_failed", "empty_store"])
def test_an_account_not_proven_removed_keeps_the_job_held(tmp_path, lister):
    w = _held(tmp_path)
    before = _frozen(w)
    out = _lose(w, account_lister=lambda: lister(w))
    assert out["code"] == "RECONCILE_NOT_APPLICABLE", out
    assert w.request["account_id"] not in out["reason"]
    assert _frozen(w) == before


def test_an_account_still_in_the_lease_pool_keeps_the_job_held(tmp_path):
    w = _held(tmp_path, remove=False)
    out = _lose(w)
    assert out["code"] == "RECONCILE_NOT_APPLICABLE" and "lease pool" in out["reason"], out


def _clip(w):
    (w.batch_dir() / "verified_clips").mkdir(exist_ok=True)
    (w.batch_dir() / "verified_clips" / "S1.mp4").write_bytes(b"\x00" * 64)


def _zipped_media(w):
    _zip(w, "S1.mp4")


def _claimed_render(w):
    _put(w, "S1_receipt.json", {"batch_id": w.request["batch_id"], "shot_id": "S1", "status": "completed",
                                "video_generated": True})


def _result_child(w):
    w.write_lane_result([w.lane_child(0, "RESULT"), w.lane_child(1, "AMBIGUOUS")], simulate=False)


def _late_record(w):
    w.write_lane_result([w.lane_child(i, "AMBIGUOUS") for i in range(2)], simulate=False,
                        late_result={"status": "FETCHED"})


def _download_row(w):
    with (w.job_dir / "timings.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps({"stage": "producer.download", "status": "FAILED", "end": 1.0}) + "\n")


def _broken_lane(w):
    (w.job_dir / "lane_result.json").write_text("{", encoding="utf-8")


def _integrity_failed(w):
    (w.batch_dir() / "integrity_failed.json").write_text(json.dumps({"clips": ["S1.mp4"]}), encoding="utf-8")


@pytest.mark.parametrize("breaker", [_clip, _zipped_media, _claimed_render, _result_child, _late_record, _download_row,
                                     _broken_lane, _integrity_failed])
def test_any_trace_of_a_render_refuses_and_writes_nothing(tmp_path, breaker):
    w = _held(tmp_path)
    breaker(w)
    before = _frozen(w)
    out = _lose(w)
    assert out["code"] == "RECONCILE_NOT_APPLICABLE", out
    assert _frozen(w) == before and _audit(w) == []


def test_a_held_batch_lock_refuses(tmp_path):
    import os
    w = _held(tmp_path)
    path = w.job_dir.parent / f".{w.request['batch_id']}.lock"
    fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o644)
    try:
        LI._os_byte_lock(fd, True)
        out = _lose(w)
        assert out["code"] == "RECONCILE_NOT_APPLICABLE" and "lock" in out["reason"], out
    finally:
        LI._os_byte_lock(fd, False)
        os.close(fd)


def test_a_result_arriving_under_the_locks_refuses(tmp_path, monkeypatch):
    w = _held(tmp_path)
    real = LI._recheck_lost

    def late(job, request):
        _zip(w, "S1.mp4")
        return real(job, request)

    monkeypatch.setattr(LI, "_recheck_lost", late)
    out = _lose(w)
    assert out["code"] == "RECONCILE_REFUSED", out
    assert attempt_of(w, 0)["status"] == "PENDING_SEND" and w.child_row(0)["final"] == 0


def test_a_charged_broker_child_refuses(tmp_path):
    w = _held(tmp_path)
    w.broker.settle_child(w.lease_key, spent=1.0, child_key=w.slot(0)["child_key"], note="test")
    out = _lose(w)
    assert out["code"] == "RECONCILE_REFUSED", out
    assert attempt_of(w, 0)["status"] == "PENDING_SEND" and w.child_row(1)["final"] == 0


def test_the_flag_needs_a_reason_a_held_job_and_stands_alone(tmp_path):
    w = _sent(tmp_path, flag=False)
    _remove_account(w)
    assert _lose(w)["code"] == "RECONCILE_NOT_APPLICABLE"                         # still ADMITTED
    intake(w)
    assert _lose(w, lost_reason="  ")["code"] == "RECONCILE_NOT_APPLICABLE"
    assert intake(w, lost_reason=WHY)["code"] == "RECONCILE_NOT_APPLICABLE"      # a reason without the flag
    assert _lose(w, reconcile_no_result=True)["code"] == "RECONCILE_NOT_APPLICABLE"
    assert w.store.find_job(w.job["job_key"])["state"] == "AMBIGUOUS"


def test_the_account_list_fails_closed(monkeypatch):
    def run(rc, out):
        monkeypatch.setattr(LI.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=rc, stdout=out, stderr=""))
        return LI.list_muse_accounts()[0]

    assert run(1, "") is None
    assert run(0, "not json") is None
    assert run(0, '{"account_id": "a"}') is None
    assert run(0, '[{"id": "a"}]') is None
    assert run(0, '[{"account_id": "a"}, {"account_id": "b"}]') == {"a", "b"}


# ---- the autopilot side ---------------------------------------------------------------------------------------------
def test_the_autopilot_counts_a_lost_job_as_no_attempt(tmp_path):
    w = _held(tmp_path)
    assert _lose(w)["ok"]
    ctx = SimpleNamespace(_job_children=None, cfg={"jobs_db": str(w.tmp / "jobs.sqlite3")})
    assert AP.Ctx._uncounted_shots(ctx, w.job["job_dir"]) == {"S1": LI.DECLARED_LOST, "S2": LI.DECLARED_LOST}


def test_a_held_job_declared_lost_is_released_refunded_and_sent_again(tmp_path, monkeypatch):
    w = APWorld(tmp_path)
    _flag(w.muse)
    w.video_script["V1"] = ["LANE_CUSTODY_AMBIGUOUS", "PASS"]
    first: list = []

    def uncounted(self, jd):
        return {"V1": LI.DECLARED_LOST} if first and jd == first[0] else {}

    def custody(jd, info):
        if "V1" in info.get("slots", []) and not first:
            first.append(jd)
        return True, ""

    monkeypatch.setattr(AP.Ctx, "_uncounted_shots", uncounted)
    monkeypatch.setattr(AP.Ctx, "_children_states", lambda self, jd: [("V1", "FAILED_TERMINAL")])
    w.custody = custody
    w.go()
    item = w.state()["video"]["V1"]
    assert item["status"] == "PASS" and item["attempts"] == 1, item
    assert len([s for s in w.sent if s["wave"]["kind"] == "video"]) == 2
    assert not w.state()["held"]


def test_a_refunded_still_takes_a_fresh_take_number(tmp_path):
    item = {"attempts": 1, "take_index": 2, "status": "PENDING"}
    ctx = SimpleNamespace(st={"stills": {"S1": item}})
    AP.Ctx._undelivered(ctx, "stills", "S1", LI.DECLARED_LOST)
    assert (item["attempts"], item["take_index"]) == (0, 3)
    assert item["reason"].startswith("DECLARED_LOST")
