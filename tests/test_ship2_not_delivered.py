"""WP ship2-readiness W1: a batch proven NOT delivered closes as NOT_SENT in every book (jobs DB, film ledger, broker at
spent 0) and costs no attempt. Receipt shapes are the ones real VMs returned (ship1e D28, D29, D32). Fixtures only: no
Muse process, no network."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import zipfile
from types import SimpleNamespace

import pytest

from film_pipeline.agentic import lane_autopilot as AP
from film_pipeline.agentic import lane_intake as LI
from s2_lite_support import make_world
from test_s1_autopilot import World as APWorld
from test_s2_lite_intake import attempt_of, intake, states

SENT_EPOCH = 1_700_000_000.0
LATER = SENT_EPOCH + 3 * 3600


def _flag(muse, on=True):
    (muse / "story_bible.json").write_text(json.dumps({"world_rules": {"lane_stability_v1": on}}), encoding="utf-8")


def _sent(tmp_path, *, n=2, flag=True, card=None):
    """The lane passed the pre-Enter check, sent, and recorded every child AMBIGUOUS (REQUEST_ID_MISMATCH, D25)."""
    w = make_world(tmp_path, n=n, slot_ids=[f"S{i}" for i in range(1, n + 1)])
    _flag(w.muse, flag)
    assert w.check(*range(n))["go"]
    w.write_ledger([w.attempt(i, "PENDING_SEND") for i in range(n)])
    w.write_lane_result([w.lane_child(i, "AMBIGUOUS", reason="REQUEST_ID_MISMATCH") for i in range(n)],
                        status="INCOMPLETE", reason="SLOTS_NOT_ALL_RESULT", simulate=False)
    receipt = {"handoff_zip": f"{w.request['batch_id']}_handoff.zip", "submitted_epoch": SENT_EPOCH}
    if card is not None:
        receipt["user_attachment_card"] = card
    (w.batch_dir() / "dispatch_receipt.json").write_text(json.dumps(receipt), encoding="utf-8")
    (w.job_dir / "timings.jsonl").write_text(
        json.dumps({"stage": "producer.prompt_send", "status": "OK", "end": SENT_EPOCH}) + "\n", encoding="utf-8")
    return w


def _put(w, name, doc):
    d = w.batch_dir() / "verified_clips"
    d.mkdir(exist_ok=True)
    (d / name).write_text(json.dumps(doc), encoding="utf-8")


def _zip(w, *names):
    with zipfile.ZipFile(w.batch_dir() / f"{w.request['batch_id']}_result.zip", "w") as z:
        for name in names:
            z.writestr(name, "{}" if name.endswith(".json") else "x")


def _shape_input_file_not_found(w, **slot_over):
    b = w.request["batch_id"]
    text = f"missing_input: {b}_handoff.zip was not attached / not found on the VM; prompt.txt and assets/00.png " \
           f"were unavailable. No video was generated."
    rows = []
    for s in w.slots:
        _put(w, f"{s['slot_id']}_receipt.json", {
            "batch_id": b, "shot_id": s["shot_id"], "status": "failed", "attempted": False, "reason": text,
            "error": "input_file_not_found", "prompt": None,
            "verification": {"ffprobe": None, "sha256": None, "file_exists": False}, **slot_over})
        rows.append({"shot_id": s["shot_id"], "status": "failed", "reason": text, "error": "input_file_not_found"})
    _put(w, "batch_receipt.json", {"batch_id": b, "status": "failed", "shots": [], "failed_shots": rows,
                                   "total_succeeded": 0,
                                   "input": {"handoff_zip": f"{b}_handoff.zip", "status": "not_found"}})


def _shape_handoff_found_false(w):
    b = w.request["batch_id"]
    text = f"Handoff archive {b}_handoff.zip not found on VM (searched workspace and tmp); nothing could be called."
    rows = []
    for s in w.slots:
        row = {"shot": s["shot_id"], "status": "failed", "attempts": 1, "error": text, "ffprobe": None,
               "ffprobe_error": "No MP4 produced", "sha256": None, "batch_id": b,
               "prompt_source": "prompt.txt (missing - handoff zip not delivered)"}
        _put(w, f"{s['slot_id']}_receipt.json", row)
        rows.append(row)
    _put(w, "batch_receipt.json", {"batch_id": b, "handoff_file": f"{b}_handoff.zip", "handoff_found": False,
                                   "shots": [], "failed_shots": rows})
    _zip(w, "batch_receipt.json", *[f"{s['slot_id']}_receipt.json" for s in w.slots])


def _shape_missing_input_prefix(w):
    b = w.request["batch_id"]
    text = f"missing_input: {b}_handoff.zip was not received / not found in workspace; no verbatim prompt"
    rows = []
    for s in w.slots:
        row = {"batch_id": b, "shot_id": s["shot_id"], "status": "failed", "error": text, "video_generated": False,
               "sha256": None, "ffprobe": None}
        _put(w, f"{s['slot_id']}_receipt.json", row)
        rows.append(row)
    _put(w, "batch_receipt.json", {"batch_id": b, "status": "failed", "shots": [], "failed_shots": rows})


def _shape_missing_handoff(w):
    b = w.request["batch_id"]
    rows = []
    for s in w.slots:
        row = {"shot_id": s["shot_id"], "status": "failed", "error": "missing_handoff",
               "detail": f"{b}_handoff.zip was not attached or found on the VM. No video was generated."}
        _put(w, f"{s['slot_id']}_receipt.json", {"batch_id": b, "output_exists": False, "prompt_used": None, **row})
        rows.append(row)
    _put(w, "batch_receipt.json", {"batch_id": b, "shots": [], "failed_shots": rows, "succeeded": 0, "failed": len(rows)})
    _zip(w, "batch_receipt.json")


SHAPES = [_shape_input_file_not_found, _shape_handoff_found_false, _shape_missing_input_prefix, _shape_missing_handoff]


def _audit(w):
    with sqlite3.connect(w.broker.db_path) as conn:
        return conn.execute("SELECT child_key FROM child_audit WHERE lease_key = ? AND action = "
                            "'RECONCILE_NOT_DELIVERED' ORDER BY child_key", (w.lease_key,)).fetchall()


def _frozen(w):
    return (w.store.find_job(w.job["job_key"])["state"], states(w), (w.muse / "film_send_ledger.json").read_bytes(),
            [w.child_row(i) for i in range(len(w.slots))], _audit(w))


def _assert_closed(w, kind="a"):
    n = len(w.slots)
    assert w.store.find_job(w.job["job_key"])["state"] == "NOT_SENT"
    assert set(states(w).values()) == {("NOT_SENT", LI.NOT_DELIVERED)}, states(w)
    for i in range(n):
        a = attempt_of(w, i)
        assert (a["status"], a["reason"], a["fenced"]) == ("RESOLVED", "NOT_SENT", True)
        assert f"evidence {kind}" in a["history"][-1]["note"]
        row = w.child_row(i)
        assert row["final"] == 1 and row["spent"] == 0
    assert w.store.find_job(w.job["job_key"])["broker_settled"] == 1


@pytest.mark.parametrize("shape", SHAPES)
def test_first_intake_closes_a_batch_the_vm_never_received(tmp_path, shape):
    w = _sent(tmp_path)
    shape(w)
    out = intake(w)
    assert out["ok"], out
    assert set(out["evidence"]) == {"S1", "S2"} and all(v.startswith("a: ") for v in out["evidence"].values())
    _assert_closed(w)
    assert len(_audit(w)) == 2


def test_flag_off_keeps_the_job_held(tmp_path):
    w = _sent(tmp_path, flag=False)
    _shape_input_file_not_found(w)
    out = intake(w)
    assert out["state"] == "AMBIGUOUS", out
    assert {r for _s, r in states(w).values()} == {"LANE_CUSTODY_AMBIGUOUS"}
    assert all(w.child_row(i)["final"] == 0 for i in range(2))
    assert attempt_of(w, 0)["status"] == "PENDING_SEND"


@pytest.mark.parametrize("shape", SHAPES)
def test_command_closes_an_older_held_job_and_dry_run_writes_nothing(tmp_path, shape):
    w = _sent(tmp_path, flag=False)
    shape(w)
    intake(w)
    before = _frozen(w)
    plan = intake(w, reconcile_not_delivered=True, dry_run=True)
    assert plan["code"] == "DRY_RUN" and plan["would_close"] and len(plan["plan"]) == 2 and plan["evidence"]
    assert _frozen(w) == before
    out = intake(w, reconcile_not_delivered=True)
    assert out["ok"], out
    _assert_closed(w)


def _break_ok_sibling(w):
    w.write_clip(1)
    w.write_receipt(1)


def _break_media_in_zip(w):
    _zip(w, "S1.mp4")


def _break_attempted(w):
    _shape_input_file_not_found(w, attempted=True)


def _break_foreign_shot(w):
    b = w.request["batch_id"]
    _put(w, "batch_receipt.json", {"batch_id": b, "shots": [], "handoff_found": False,
                                   "failed_shots": [{"shot": "S9", "status": "failed"}]})


def _break_other_failure(w):
    b = w.request["batch_id"]
    for p in (w.batch_dir() / "verified_clips").glob("*.json"):
        p.unlink()
    _put(w, "batch_receipt.json", {"batch_id": b, "shots": [], "failed_shots": [
        {"shot_id": s["shot_id"], "status": "failed", "error": "missing_input: assets/01.png not found"}
        for s in w.slots]})


def _break_handoff_found(w):
    _put(w, "batch_receipt.json", {"batch_id": w.request["batch_id"], "handoff_found": True, "shots": []})


def _break_one_slot_silent(w):
    b = w.request["batch_id"]
    for p in (w.batch_dir() / "verified_clips").glob("*.json"):
        p.unlink()
    _put(w, "S1_receipt.json", {"batch_id": b, "shot_id": "S1", "status": "failed", "error": "missing_handoff"})


@pytest.mark.parametrize("breaker", [_break_ok_sibling, _break_media_in_zip, _break_attempted, _break_foreign_shot,
                                     _break_other_failure, _break_handoff_found, _break_one_slot_silent])
def test_command_refuses_without_proof_and_writes_nothing(tmp_path, breaker):
    w = _sent(tmp_path, flag=False)
    _shape_input_file_not_found(w)
    intake(w)
    breaker(w)
    before = _frozen(w)
    out = intake(w, reconcile_not_delivered=True, now=LATER)
    assert out["code"] == "RECONCILE_NOT_APPLICABLE" and out["changed"] is False, out
    assert _frozen(w) == before


def test_a_result_child_is_never_closed(tmp_path):
    w = _sent(tmp_path, flag=False)
    _shape_input_file_not_found(w)
    w.write_lane_result([w.lane_child(0, "RESULT"), w.lane_child(1, "AMBIGUOUS")], simulate=False)
    intake(w)
    out = intake(w, reconcile_not_delivered=True)
    assert out["code"] == "RECONCILE_NOT_APPLICABLE", out


def test_a_child_already_hand_settled_at_zero_is_accepted_and_one_with_spend_is_refused(tmp_path):
    w = _sent(tmp_path, flag=False)
    _shape_input_file_not_found(w)
    intake(w)
    w.broker.settle_child(w.lease_key, spent=1.0, child_key=w.slot(0)["child_key"], note="test")
    out = intake(w, reconcile_not_delivered=True)
    assert out["code"] == "RECONCILE_REFUSED", out
    assert attempt_of(w, 0)["status"] == "PENDING_SEND"

    w = _sent(tmp_path / "b", flag=False)
    _shape_input_file_not_found(w)
    intake(w)
    for i in range(2):
        w.broker.settle_child(w.lease_key, spent=0.0, child_key=w.slot(i)["child_key"], note="test")
    out = intake(w, reconcile_not_delivered=True)
    assert out["ok"], out
    _assert_closed(w)
    assert _audit(w) == []


def test_a_disagreeing_book_falls_back_to_the_normal_decision_on_the_first_intake(tmp_path):
    w = _sent(tmp_path)
    _shape_input_file_not_found(w)
    w.write_ledger([w.attempt(0, "PENDING_SEND"), w.attempt(1, "UNCONFIRMED")])
    out = intake(w)
    assert out["state"] == "AMBIGUOUS", out
    assert attempt_of(w, 0)["status"] == "PENDING_SEND" and w.child_row(0)["final"] == 0


def test_a_media_file_arriving_under_the_locks_refuses_the_close(tmp_path, monkeypatch):
    w = _sent(tmp_path, flag=False)
    _shape_input_file_not_found(w)
    intake(w)
    real = LI._recheck_not_delivered

    def late(job, request, ctx, decisions):
        _zip(w, "S1.mp4")
        return real(job, request, ctx, decisions)

    monkeypatch.setattr(LI, "_recheck_not_delivered", late)
    out = intake(w, reconcile_not_delivered=True)
    assert out["code"] == "RECONCILE_REFUSED", out
    assert attempt_of(w, 0)["status"] == "PENDING_SEND" and w.child_row(0)["final"] == 0


# ---- evidence (b) -------------------------------------------------------------------------------------------------
def test_no_attachment_card_and_no_result_closes_only_by_the_command(tmp_path):
    w = _sent(tmp_path, card=False)
    first = intake(w, now=LATER)
    assert first["state"] == "AMBIGUOUS", first
    out = intake(w, reconcile_not_delivered=True, now=LATER)
    assert out["ok"], out
    assert all(v.startswith("b: ") for v in out["evidence"].values())
    _assert_closed(w, "b")


@pytest.mark.parametrize("case", ["absent_key", "card_true", "young", "download_row", "no_timings"])
def test_evidence_b_refuses(tmp_path, case):
    w = _sent(tmp_path, flag=False, card={"absent_key": None, "card_true": True}.get(case, False))
    intake(w)
    now = LATER
    if case == "young":
        now = SENT_EPOCH + 600
    if case == "download_row":
        with (w.job_dir / "timings.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({"stage": "producer.download", "status": "FAILED", "end": SENT_EPOCH}) + "\n")
    if case == "no_timings":
        (w.job_dir / "timings.jsonl").unlink()
    before = _frozen(w)
    out = intake(w, reconcile_not_delivered=True, now=now)
    assert out["code"] == "RECONCILE_NOT_APPLICABLE", out
    assert _frozen(w) == before


# ---- evidence (d) -------------------------------------------------------------------------------------------------
def _absent_world(tmp_path, *, card=None, flag=False, chat_url="", **over):
    """A sent batch plus a fresh ``stale_check.json`` showing the relay message absent from the account's thread."""
    w = _sent(tmp_path, flag=flag, card=card)
    batch_id, account = w.request["batch_id"], w.request["account_id"]
    path = w.batch_dir() / "dispatch_receipt.json"
    receipt = json.loads(path.read_text(encoding="utf-8"))
    receipt.update(account_id=account, chat_url=chat_url)
    path.write_text(json.dumps(receipt), encoding="utf-8")
    rec = {"schema": 1, "status": "STALE_CHECKED", "batch_id": batch_id, "account_id": account,
           "result_zip": f"{batch_id}_result.zip", "batch_ids_searched": [batch_id], "checked_epoch": LATER - 60,
           "send_epochs": [SENT_EPOCH], "page_utc_offset_min": 420, "host_utc_offset_min": 420,
           "thread": {"loaded": True, "top_reached": True, "request_seen": False, "history_seen": True,
                      "receipt_chat_scanned": False},
           "scan": {"items": 3, "loaded": True, "list_end": True, "read_errors": 0, "collapsed_remaining": 0,
                    "unparsed": 0, "named_items": 0},
           "inconclusive": {k: False for k in ("ambiguous", "unread", "unopened_named", "named_unresolved",
                                               "unfinished", "not_loaded")},
           "scanned": 1, "candidates_total": 1, "muse_failure": None,
           "matched": [{"opened": True, "names_batch": False, "other_batches": ["aaaaaaaaaaaa"]}]}
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(rec.get(key), dict):
            rec[key] = {**rec[key], **value}
        else:
            rec[key] = value
    (w.job_dir / "stale_check.json").write_text(json.dumps(rec), encoding="utf-8")
    return w


@pytest.mark.parametrize("card, flag", [(None, False), (False, False), (None, True)])
def test_a_request_absent_from_the_thread_closes_only_by_the_command(tmp_path, card, flag):
    w = _absent_world(tmp_path, card=card, flag=flag)
    if card is False:       # (b) already proves this one; (d) is what a receipt without the key needs
        (w.job_dir / "stale_check.json").unlink()
    first = intake(w, now=LATER)
    assert first["state"] == "AMBIGUOUS", first
    out = intake(w, reconcile_not_delivered=True, now=LATER)
    assert out["ok"], out
    kind = "b" if card is False else "d"
    assert all(v.startswith(kind + ": ") for v in out["evidence"].values()), out
    _assert_closed(w, kind)


def test_the_recorded_chat_must_have_been_read(tmp_path):
    w = _absent_world(tmp_path, chat_url="https://muse.example/c/abc", thread={"receipt_chat_scanned": True})
    intake(w)
    assert intake(w, reconcile_not_delivered=True, now=LATER)["ok"]


@pytest.mark.parametrize("over", [
    {"card": True},
    {"thread": None},
    {"thread": {"loaded": False}},
    {"thread": {"top_reached": False}},
    {"thread": {"request_seen": True}},
    {"thread": {"history_seen": False}},
    {"chat_url": "https://muse.example/c/abc"},
    {"scan": {"loaded": False}},
    {"scan": {"items": 0}},
    {"scan": {"list_end": False}},
    {"scan": {"named_items": 1}},
    {"inconclusive": {"not_loaded": True}},
    {"matched": [{"opened": True, "names_batch": False, "other_batches": []}]},
    {"matched": [{"opened": True, "names_batch": True, "other_batches": ["aaaaaaaaaaaa"]}]},
    {"candidates_total": 2},
    {"muse_failure": {"reason": "task_error", "items": 1}},
    {"page_utc_offset_min": 0},
    {"send_epochs": []},
    {"account_id": "another"},
    {"batch_id": "another"},
    {"checked_epoch": SENT_EPOCH + 600},
    {"checked_epoch": LATER - 3 * 3600},
])
def test_evidence_d_refuses(tmp_path, over):
    w = _absent_world(tmp_path, **over)
    intake(w)
    before = _frozen(w)
    out = intake(w, reconcile_not_delivered=True, now=LATER)
    assert out["code"] == "RECONCILE_NOT_APPLICABLE", out
    assert _frozen(w) == before


def test_the_flag_is_exclusive_and_needs_a_held_job(tmp_path):
    w = _sent(tmp_path, flag=False)
    _shape_input_file_not_found(w)
    assert intake(w, reconcile_not_delivered=True)["code"] == "RECONCILE_NOT_APPLICABLE"   # still ADMITTED
    assert intake(w, reconcile_not_delivered=True, reconcile_no_result=True)["code"] == "RECONCILE_NOT_APPLICABLE"
    assert intake(w, dry_run=True)["code"] == "RECONCILE_NOT_APPLICABLE"


# ---- review round 1 -----------------------------------------------------------------------------------------------
@pytest.mark.parametrize("matches", [True, False])
def test_a_recorded_recovery_counts_for_evidence_a_only_with_its_receipts_only_zip(tmp_path, matches):
    w = _sent(tmp_path, flag=False)
    _shape_handoff_found_false(w)
    intake(w)
    zpath = w.batch_dir() / f"{w.request['batch_id']}_result.zip"
    digest = hashlib.sha256(zpath.read_bytes()).hexdigest() if matches else "0" * 64
    path = w.job_dir / "lane_result.json"
    lane = json.loads(path.read_text(encoding="utf-8"))
    lane["late_result"] = {"result_zip": zpath.name, "result_zip_sha256": digest}
    path.write_text(json.dumps(lane), encoding="utf-8")
    before = _frozen(w)
    out = intake(w, reconcile_not_delivered=True)
    if matches:
        assert out["ok"], out
        _assert_closed(w)
    else:
        assert out["code"] == "RECONCILE_NOT_APPLICABLE" and "recovered result" in out["reason"], out
        assert _frozen(w) == before


@pytest.mark.parametrize("receipt", ['{"total_succeeded": 1}', '{"shots": [{"shot_id": "S1"}]}',
                                     '{"failed_shots": [{"shot_id": "S1", "video_generated": true}]}', "not json"])
def test_a_result_zip_that_says_more_than_the_loose_receipts_refuses(tmp_path, receipt):
    w = _sent(tmp_path)
    _shape_handoff_found_false(w)
    with zipfile.ZipFile(w.batch_dir() / f"{w.request['batch_id']}_result.zip", "w") as z:
        z.writestr("batch_receipt.json", receipt)
    out = intake(w)
    assert out["state"] == "AMBIGUOUS", out
    before = _frozen(w)
    out = intake(w, reconcile_not_delivered=True)
    assert out["code"] == "RECONCILE_NOT_APPLICABLE", out
    assert _frozen(w) == before


def test_a_reclassified_record_without_its_zip_refuses(tmp_path):
    w = _sent(tmp_path, flag=False)
    _shape_input_file_not_found(w)
    intake(w)
    path = w.job_dir / "lane_result.json"
    lane = json.loads(path.read_text(encoding="utf-8"))
    lane["reclassified"] = {"result_zip": f"{w.request['batch_id']}_result.zip", "result_zip_sha256": "0" * 64}
    path.write_text(json.dumps(lane), encoding="utf-8")
    before = _frozen(w)
    out = intake(w, reconcile_not_delivered=True)
    assert out["code"] == "RECONCILE_NOT_APPLICABLE" and "recovered result" in out["reason"], out
    assert _frozen(w) == before


def test_evidence_b_yields_to_a_listed_task_of_this_batch_that_was_never_opened(tmp_path):
    w = _sent(tmp_path, flag=False, card=False)
    intake(w)
    (w.job_dir / "stale_check.json").write_text(json.dumps({
        "batch_id": w.request["batch_id"], "matched": [], "inconclusive": {"unopened_named": True}}), encoding="utf-8")
    out = intake(w, reconcile_not_delivered=True, now=LATER)
    assert out["code"] == "RECONCILE_NOT_APPLICABLE" and "has not failed" in out["reason"], out


@pytest.mark.parametrize("failure", ["", "handoff_not_in_user_files"])
def test_evidence_b_yields_to_a_task_of_this_batch_that_has_not_failed(tmp_path, failure):
    w = _sent(tmp_path, flag=False, card=False)
    intake(w)
    (w.job_dir / "stale_check.json").write_text(json.dumps({
        "batch_id": w.request["batch_id"], "matched": [{"names_batch": True, "failure": failure}]}), encoding="utf-8")
    out = intake(w, reconcile_not_delivered=True, now=LATER)
    if failure:
        assert out["ok"], out
    else:
        assert out["code"] == "RECONCILE_NOT_APPLICABLE" and "has not failed" in out["reason"], out


def test_the_vm_receipt_only_command_never_takes_evidence_b(tmp_path):
    w = _sent(tmp_path, flag=False, card=False)
    intake(w)
    before = _frozen(w)
    out = intake(w, reconcile_not_delivered=True, vm_receipt_only=True, now=LATER)
    assert out["code"] == "RECONCILE_NOT_APPLICABLE", out
    assert _frozen(w) == before
    _shape_input_file_not_found(w)
    assert intake(w, reconcile_not_delivered=True, vm_receipt_only=True, now=LATER)["ok"]


def test_a_held_batch_lock_refuses_a_not_delivered_close(tmp_path):
    w = _sent(tmp_path, flag=False)
    _shape_input_file_not_found(w)
    intake(w)
    before = _frozen(w)
    fd = os.open(str(w.job_dir.parent / f".{w.request['batch_id']}.lock"), os.O_RDWR | os.O_CREAT, 0o644)
    try:
        LI._os_byte_lock(fd, True)
        out = intake(w, reconcile_not_delivered=True)
        assert out["code"] == "RECONCILE_REFUSED" and "batch lock" in out["reason"], out
    finally:
        LI._os_byte_lock(fd, False)
        os.close(fd)
    assert _frozen(w) == before


# ---- the autopilot side ---------------------------------------------------------------------------------------------
def test_the_autopilot_reads_which_shots_cost_nothing(tmp_path):
    w = _sent(tmp_path)
    _shape_input_file_not_found(w)
    assert intake(w)["ok"]
    ctx = SimpleNamespace(_job_children=None, cfg={"jobs_db": str(w.tmp / "jobs.sqlite3")})
    assert AP.Ctx._uncounted_shots(ctx, w.job["job_dir"]) == {"S1": LI.NOT_DELIVERED, "S2": LI.NOT_DELIVERED}
    assert AP.Ctx._uncounted_shots(ctx, "no-such-job") == {}


class UndeliveredWorld(APWorld):
    """Every video wave comes back already closed NOT_SENT by its own intake (not held)."""

    def exec_wave(self, wd, prefix="j-"):
        if wd["kind"] != "video":
            return super().exec_wave(wd, prefix)
        self.sent.append({"wave": wd})
        return {"state": "DONE", "account": "A", "job_dir": f"{prefix}{wd['wave_id']}",
                "children": [(i, "NOT_SENT") for i in wd["ids"]]}


def test_an_undelivered_send_costs_no_attempt_and_is_not_resent_without_end(tmp_path, monkeypatch):
    w = UndeliveredWorld(tmp_path)
    _flag(w.muse)
    monkeypatch.setattr(AP.Ctx, "_uncounted_shots", lambda self, jd: {"V1": LI.NOT_DELIVERED} if "video" in jd else {})
    w.go()
    item = w.state()["video"]["V1"]
    assert item["status"] == "FLAGGED" and item["reason"].startswith("NOT_DELIVERED_REPEATED"), item
    assert item["attempts"] == 0 and item["undelivered"] == AP.UNDELIVERED_MAX + 1
    assert len([s for s in w.sent if s["wave"]["kind"] == "video"]) == AP.UNDELIVERED_MAX + 1


@pytest.mark.parametrize("flag", [True, False])
def test_a_held_job_closed_by_the_command_is_released_and_refunded(tmp_path, monkeypatch, flag):
    w = APWorld(tmp_path)
    _flag(w.muse, flag)
    w.video_script["V1"] = ["LANE_CUSTODY_AMBIGUOUS", "PASS"]
    first: list = []

    def uncounted(self, jd):
        return {"V1": LI.NOT_DELIVERED} if first and jd == first[0] else {}

    def custody(jd, info):
        if "V1" in info.get("slots", []) and not first:
            first.append(jd)
        return True, ""

    monkeypatch.setattr(AP.Ctx, "_uncounted_shots", uncounted)
    monkeypatch.setattr(AP.Ctx, "_children_states", lambda self, jd: [("V1", "NOT_SENT")])
    w.custody = custody
    w.go()
    st = w.state()
    assert st["held"] == {} and st["video"]["V1"]["status"] == "PASS", st["video"]["V1"]
    item = st["video"]["V1"]
    # flag off: the old counting (no give-back)
    assert (item.get("undelivered"), item["attempts"]) == ((1, 1) if flag else (None, 2)), item
    auto = [c for c in w.lane_calls if "--reconcile-not-delivered" in c]
    assert all("--vm-receipt-only" in c for c in auto)       # by itself: a VM receipt only


def test_a_start_names_pending_attempts_nobody_holds(tmp_path):
    w = APWorld(tmp_path)
    (w.muse / "film_send_ledger.json").write_text(json.dumps({"entries": [{
        "take_identity": {"shot_id": "V1", "shot_version": 1, "take_index": 1},
        "attempts": [{"film_id": "f", "batch_id": "deadjob00001", "shot_id": "V1", "shot_version": 1, "take_index": 1,
                      "status": "PENDING_SEND"}]}]}), encoding="utf-8")
    w.go()
    text = w.attention()
    assert "ORPHAN_ATTEMPT" in text and "deadjob00001" in text and "--reconcile-not-delivered" in text
