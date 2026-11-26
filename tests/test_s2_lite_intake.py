"""S2-lite intake (contract sections 7 and 10) against fixture lane outputs: no Muse process, no network."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from film_pipeline.agentic import lane_intake as LI
from s2_lite_support import FILM_ID, make_world
from film_pipeline.production.takes import load_log


def list_takes(film):
    return load_log(film, FILM_ID).takes



class FakeMuse:
    """Stands in for Muse's CLI/API (s7.3): records each call; a successful qc-audit writes a fresh report."""

    def __init__(self, w, *, qc_code=0, ui_code=0, ui_out=LI.UI_PROJECTED, write_report=True, raises=None):
        self.w, self.qc_code, self.ui_code, self.ui_out = w, qc_code, ui_code, ui_out
        self.write_report, self.raises = write_report, raises
        self.calls: list[tuple[str, Path]] = []

    def __call__(self, op, project):
        self.calls.append((op, Path(project)))
        if self.raises:
            raise self.raises
        if op == "qc-audit":
            if self.qc_code == 0 and self.write_report:
                (self.w.muse / "qc_audit_report.json").write_text(json.dumps(
                    {"per_shot_qc": {"S1": {"passed": True}}, "passed_clips": {"S1": "x"}, "failed_or_missing": []}),
                    encoding="utf-8")
            return self.qc_code, "qc-audit done"
        return self.ui_code, self.ui_out

    def ops(self):
        return [op for op, _ in self.calls]


def intake(w, **kw):
    kw.setdefault("broker_db", w.broker.db_path)
    if "muse_runner" not in kw and kw.get("run_muse_steps", True):
        kw["muse_runner"] = FakeMuse(w)
    return LI.intake_job(w.job["job_key"], store=w.store, **kw)


def states(w):
    return {c["slot_id"]: (c["state"], c["reason"]) for c in w.store.children(w.job["job_key"])}


def kinds(w, **flt):
    return [e["kind"] for e in w.store.events(job_key=w.job["job_key"])]


def alarm_codes(w):
    return [e["state"] for e in w.store.events(job_key=w.job["job_key"]) if e["kind"] == "ALARM"]


def take_files(w):
    d = w.film / "takes"
    return sorted(p.name for p in d.glob("*.mp4")) if d.is_dir() else []


def attempt_of(w, i):
    for entry in w.read_ledger()["entries"]:
        for a in entry["attempts"]:
            if a["slot_id"] == w.slot(i)["slot_id"]:
                return a
    raise AssertionError("no attempt")


# ---- happy path -----------------------------------------------------------------------------------------------------
def test_clean_run_registers_every_slot_and_settles_everything(tmp_path):
    w = make_world(tmp_path)
    w.clean_run()
    out = intake(w)
    assert out["ok"] and out["state"] == "REGISTERED" and not out["attention"], out
    assert states(w) == {"shot_01": ("REGISTERED", "RESULT_EXACT_EVIDENCE"),
                         "shot_02": ("REGISTERED", "RESULT_EXACT_EVIDENCE")}
    assert take_files(w) == ["S1_v1_t1.mp4", "S2_v1_t1.mp4"]
    assert (w.film / "takes" / "S1_v1_t1.mp4").read_bytes() == w.clips["shot_01"]
    takes = list_takes(w.film)
    assert {t.provider_job_id for t in takes} == {f"{w.job['job_dir']}:{w.slot(i)['slot_id']}:{w.slot(i)['request_id']}"
                                                   for i in (0, 1)}
    assert all(t.provider == "muse" for t in takes)
    for i in (0, 1):
        a = attempt_of(w, i)
        assert (a["status"], a["reason"]) == ("RESOLVED", "RESULT_RECEIVED")
        assert w.child_row(i)["final"] == 1 and w.child_row(i)["outcome"] != "NOT_SENT"
    row = w.store.find_job(w.job["job_key"])
    assert row["state"] == "REGISTERED" and row["broker_settled"] == 1 and row["qc_pending"] == 0
    ks = kinds(w)
    assert ks.count("CHILD_REGISTERED") == 2 and "JOB_REGISTERED" in ks and "BROKER_SETTLED" in ks
    # the lane's own files are untouched (copies only), staging is gone
    assert (w.job_dir / "lane_result.json").is_file() and (w.batch_dir() / "shot_01.mp4").is_file()
    assert not (w.film / ".staging" / w.job["job_dir"]).exists()
    # evidence copied into the film package
    assert (w.film / "takes" / "jobs" / w.job["job_dir"] / "intake" / "lane_result.json").is_file()


def test_reintake_is_idempotent(tmp_path):
    w = make_world(tmp_path)
    w.clean_run()
    intake(w)
    before = (len(w.store.events(job_key=w.job["job_key"])), take_files(w), len(list_takes(w.film)),
              w.read_ledger())
    again = intake(w)
    assert again["ok"] and again["state"] == "REGISTERED" and again["changed"] is False
    after = (len(w.store.events(job_key=w.job["job_key"])), take_files(w), len(list_takes(w.film)), w.read_ledger())
    assert before == after


def test_a_decided_job_is_never_redecided_even_if_the_lane_files_change_later(tmp_path):
    w = make_world(tmp_path)
    w.clean_run()
    intake(w)
    (w.batch_dir() / "shot_01.mp4").write_bytes(b"different now")
    again = intake(w)
    assert again["state"] == "REGISTERED" and states(w)["shot_01"][0] == "REGISTERED"
    assert (w.film / "takes" / "S1_v1_t1.mp4").read_bytes() == w.clips["shot_01"]


# ---- partial / missing / mismatch / duplicate ------------------------------------------------------------------------
def test_partial_zip_only_the_proven_slot_is_registered_the_other_is_held(tmp_path):
    w = make_world(tmp_path)
    assert w.check(0, 1)["go"]
    a0 = w.good_slot(0)
    w.write_ledger([a0, w.attempt(1)])
    w.write_lane_result([w.lane_child(0), w.lane_child(1)])   # lane claims both, only slot 1's clip + receipt exist
    out = intake(w)
    assert out["state"] == "AMBIGUOUS" and out["attention"]
    assert states(w)["shot_01"][0] == "REGISTERED"
    assert states(w)["shot_02"] == ("AMBIGUOUS", "RECEIPT_MISSING")
    assert take_files(w) == ["S1_v1_t1.mp4"]
    assert (attempt_of(w, 1)["status"]) == "UNCONFIRMED"   # status unchanged: held
    assert w.child_row(1)["final"] == 0                      # never settled
    assert w.child_row(0)["final"] == 1


def test_missing_slot_in_the_lane_result_is_ambiguous_never_not_sent(tmp_path):
    w = make_world(tmp_path)
    assert w.check(0, 1)["go"]
    a0 = w.good_slot(0)
    w.write_ledger([a0, w.attempt(1)])
    w.write_lane_result([w.lane_child(0)])
    intake(w)
    assert states(w)["shot_02"] == ("AMBIGUOUS", "NO_RESULT_IN_BATCH")
    assert w.child_row(1)["outcome"] != "NOT_SENT"


def test_no_lane_result_at_all_holds_every_child(tmp_path):
    w = make_world(tmp_path)
    assert w.check(0, 1)["go"]
    w.write_ledger([w.attempt(0), w.attempt(1)])
    out = intake(w)
    assert out["state"] == "AMBIGUOUS"
    assert {r for _, r in states(w).values()} == {"LANE_RESULT_MISSING"}
    assert take_files(w) == []


def test_sha_mismatch_quarantines_the_clip_and_registers_nothing(tmp_path):
    w = make_world(tmp_path, n=1)
    assert w.check(0)["go"]
    w.write_clip(0)
    w.write_receipt(0, digest="0" * 64)
    w.write_ledger([w.attempt(0)])
    w.write_lane_result([w.lane_child(0)])
    out = intake(w)
    assert out["state"] == "AMBIGUOUS"
    assert states(w)["shot_01"][1] == "INTEGRITY_FAILED"
    assert take_files(w) == [] and list_takes(w.film) == []
    q = w.film / "takes" / "quarantine" / w.job["job_dir"]
    assert [p.name for p in q.iterdir()] == ["shot_01.mp4"] and (q / "shot_01.mp4").read_bytes() == w.clips["shot_01"]
    assert (w.batch_dir() / "shot_01.mp4").is_file()          # the original is never deleted
    assert "INTEGRITY_FAILED" in alarm_codes(w)
    assert attempt_of(w, 0)["status"] == "UNCONFIRMED" and w.child_row(0)["final"] == 0


def test_clip_listed_in_integrity_failed_is_quarantined_not_registered(tmp_path):
    w = make_world(tmp_path, n=1)
    assert w.check(0)["go"]
    w.write_clip(0)
    w.write_receipt(0)
    (w.batch_dir() / "integrity_failed.json").write_text(json.dumps({"clips": ["shot_01.mp4"]}), encoding="utf-8")
    w.write_ledger([w.attempt(0)])
    w.write_lane_result([w.lane_child(0)])
    intake(w)
    assert states(w)["shot_01"][1] == "INTEGRITY_FAILED" and take_files(w) == []
    assert (w.film / "takes" / "quarantine" / w.job["job_dir"] / "shot_01.mp4").is_file()


@pytest.mark.parametrize("what, reason", [
    ("two_clips", "CLIP_DUPLICATE_SLOT"),
    ("two_receipts", "RECEIPT_DUPLICATE_SLOT"),
    ("two_lane_entries", "LANE_RESULT_DUPLICATE_SLOT"),
    ("two_ledger_attempts", "LEDGER_ATTEMPT_DUPLICATE"),
])
def test_duplicate_slot_is_ambiguous(tmp_path, what, reason):
    w = make_world(tmp_path, n=1)
    assert w.check(0)["go"]
    att = w.good_slot(0)
    lane = [w.lane_child(0)]
    attempts = [att]
    if what == "two_clips":
        w.write_clip(0, w.clips["shot_01"], sub="copy")
    elif what == "two_receipts":
        (w.batch_dir() / "dup").mkdir()
        w.write_receipt(0, name="dup/shot_01_receipt.json")   # a second receipt for the same slot, other directory
    elif what == "two_lane_entries":
        lane.append(w.lane_child(0))
    else:
        attempts.append(dict(att))
    # two attempts for one slot: the writer puts them in one entry
    w.write_ledger(attempts)
    w.write_lane_result(lane)
    out = intake(w)
    assert out["state"] == "AMBIGUOUS" and states(w)["shot_01"][1] == reason, states(w)
    assert take_files(w) == [] and w.child_row(0)["final"] == 0


@pytest.mark.parametrize("over, reason_prefix", [
    ({"request_id": "11111111-1111-1111-1111-111111111111"}, "RECEIPT_IDENTITY_MISMATCH:request_id"),
    ({"batch_id": "ffffffffffff"}, "RECEIPT_IDENTITY_MISMATCH:batch_id"),
    ({"slot_id": "shot_99"}, "RECEIPT_IDENTITY_MISMATCH:slot_id"),
    ({"status": "weird"}, "RECEIPT_STATUS_UNKNOWN"),
])
def test_receipt_with_wrong_identity_or_status_is_ambiguous(tmp_path, over, reason_prefix):
    w = make_world(tmp_path, n=1)
    assert w.check(0)["go"]
    w.write_clip(0)
    w.write_receipt(0, **over)
    w.write_ledger([w.attempt(0)])
    w.write_lane_result([w.lane_child(0)])
    intake(w)
    assert states(w)["shot_01"][1].startswith(reason_prefix) and take_files(w) == []


def test_receipt_without_sha_or_malformed_is_ambiguous(tmp_path):
    w = make_world(tmp_path, n=2)
    assert w.check(0, 1)["go"]
    for i in (0, 1):
        w.write_clip(i)
    w.write_receipt(0, drop=("sha256",))
    (w.batch_dir() / "shot_02_receipt.json").write_text("{not json", encoding="utf-8")
    w.write_ledger([w.attempt(0), w.attempt(1)])
    w.write_lane_result([w.lane_child(0), w.lane_child(1)])
    intake(w)
    assert states(w)["shot_01"][1] == "RECEIPT_SHA_MISSING" and states(w)["shot_02"][1] == "RECEIPT_MALFORMED"
    assert take_files(w) == []


def test_lane_and_ledger_identity_contradictions_are_ambiguous(tmp_path):
    w = make_world(tmp_path, n=2)
    assert w.check(0, 1)["go"]
    a0, a1 = w.good_slot(0), w.good_slot(1)
    a1["input_digest"] = "f" * 64
    w.write_ledger([a0, a1])
    w.write_lane_result([w.lane_child(0, request_id="22222222-2222-2222-2222-222222222222"), w.lane_child(1)])
    intake(w)
    assert states(w)["shot_01"][1] == "LANE_IDENTITY_MISMATCH"
    assert states(w)["shot_02"][1] == "LEDGER_IDENTITY_MISMATCH"
    assert take_files(w) == []


# ---- the film ledger -------------------------------------------------------------------------------------------------
def test_missing_ledger_entry_is_ambiguous_with_an_alarm(tmp_path):
    w = make_world(tmp_path, n=2)
    assert w.check(0, 1)["go"]
    a0, _ = w.good_slot(0), w.good_slot(1)
    w.write_ledger([a0])   # slot 2 has clip + receipt + lane claim but no ledger attempt
    w.write_lane_result([w.lane_child(0), w.lane_child(1)])
    out = intake(w)
    assert out["state"] == "AMBIGUOUS" and out["attention"]
    assert states(w)["shot_02"] == ("AMBIGUOUS", "LEDGER_ATTEMPT_MISSING")
    assert "LEDGER_ATTEMPT_MISSING" in alarm_codes(w)
    assert take_files(w) == ["S1_v1_t1.mp4"]
    # intake never creates an attempt
    assert [a["slot_id"] for e in w.read_ledger()["entries"] for a in e["attempts"]] == ["shot_01"]
    assert w.child_row(1)["final"] == 0


@pytest.mark.parametrize("ledger", ["absent", "garbage", "wrong_shape"])
def test_absent_or_unreadable_ledger_holds_everything_and_never_settles_not_sent(tmp_path, ledger):
    w = make_world(tmp_path, n=2)
    w.clean_run(1)   # slot 1 checked + received; slot 2 never entered (PREPARING)
    if ledger == "garbage":
        w.write_ledger(None, raw="{nope")
    elif ledger == "wrong_shape":
        w.write_ledger(None, raw=json.dumps({"entries": "x"}))
    else:
        (w.muse / "film_send_ledger.json").unlink()
    out = intake(w)
    assert out["state"] == "AMBIGUOUS"
    assert {r for _, r in states(w).values()} == {"FILM_LEDGER_UNREADABLE_OR_INVALID"}
    assert w.child_row(1)["final"] == 0 and w.child_row(1)["outcome"] != "NOT_SENT"   # no settle_not_sent without a ledger
    assert take_files(w) == []


def test_ledger_attempt_marked_fenced_or_ineligible_is_ambiguous(tmp_path):
    w = make_world(tmp_path, n=1)
    assert w.check(0)["go"]
    a = w.good_slot(0)
    a["result_eligible"] = False
    w.write_ledger([a])
    w.write_lane_result([w.lane_child(0)])
    intake(w)
    assert states(w)["shot_01"][1] == "LEDGER_ATTEMPT_FENCED_OR_INELIGIBLE"


# ---- NOT_SENT ---------------------------------------------------------------------------------------------------------
def test_not_sent_only_when_the_broker_committed_it(tmp_path):
    w = make_world(tmp_path, n=2)
    assert w.check(0)["go"]                       # slot 1 entered, slot 2 still PREPARING
    a0 = w.good_slot(0)
    w.write_ledger([a0])
    w.write_lane_result([w.lane_child(0)])        # the lane says nothing about slot 2
    out = intake(w)
    # slot 2: PREPARING, no attempt, no lane entry, no files, valid ledger read -> settle_not_sent commits -> NOT_SENT
    assert states(w)["shot_02"] == ("NOT_SENT", "SETTLE_NOT_SENT_COMMITTED")
    assert w.child_row(1)["final"] == 1 and w.child_row(1)["outcome"] == "NOT_SENT"
    assert out["state"] == "REGISTERED"


def test_not_sent_proven_by_a_broker_commit_before_intake(tmp_path):
    w = make_world(tmp_path, n=1)
    assert w.settle_not_sent(0)["ok"]
    w.write_ledger([w.attempt(0, "PENDING_SEND")])
    w.write_lane_result([w.lane_child(0, "NOT_SENT_PROVEN")])
    out = intake(w)
    assert out["state"] == "NOT_SENT" and states(w)["shot_01"] == ("NOT_SENT", "BROKER_COMMITTED_NOT_SENT")
    a = attempt_of(w, 0)
    assert (a["status"], a["reason"], a["fenced"]) == ("RESOLVED", "NOT_SENT", True)


def test_lane_claim_of_not_sent_is_not_proof(tmp_path):
    w = make_world(tmp_path, n=1)
    assert w.check(0)["go"]                       # the child entered: the broker did not commit NOT_SENT
    w.write_ledger([w.attempt(0)])
    w.write_lane_result([w.lane_child(0, "NOT_SENT_PROVEN")])
    out = intake(w)
    assert out["state"] == "AMBIGUOUS" and states(w)["shot_01"][1] == "LANE_CUSTODY_NOT_SENT_PROVEN"
    assert w.child_row(0)["outcome"] != "NOT_SENT"


def test_preparing_child_with_a_ledger_attempt_is_ambiguous_not_settled(tmp_path):
    w = make_world(tmp_path, n=1)                 # never passed the pre-Enter check, but the lane wrote an attempt
    w.write_ledger([w.attempt(0)])
    w.write_lane_result([])
    intake(w)
    assert states(w)["shot_01"][1] == "CHILD_PREPARING_WITH_EVIDENCE"
    assert w.child_row(0)["final"] == 0


def test_no_settle_not_sent_flag_keeps_the_child_held(tmp_path):
    w = make_world(tmp_path, n=1)
    w.write_ledger([])
    w.write_lane_result([])
    intake(w, settle_unsent=False)
    assert states(w)["shot_01"][1] == "NO_ATTEMPT_NOT_SETTLED" and w.child_row(0)["final"] == 0


def test_broker_not_readable_holds_every_child(tmp_path):
    w = make_world(tmp_path, n=1)
    w.clean_run()
    out = intake(w, broker_db=tmp_path / "nope.sqlite3")
    assert states(w)["shot_01"][1] == "BROKER_UNREADABLE" and out["state"] == "AMBIGUOUS" and take_files(w) == []


# ---- FAILED_TERMINAL, halt, request integrity -------------------------------------------------------------------------
def test_explicit_failure_receipt_with_lane_agreement_is_failed_terminal(tmp_path):
    w = make_world(tmp_path, n=1)
    assert w.check(0)["go"]
    w.write_receipt(0, digest="0" * 64, status="failed")   # no clip
    w.write_ledger([w.attempt(0)])
    w.write_lane_result([w.lane_child(0, "FAILED_TERMINAL")])
    out = intake(w)
    assert states(w)["shot_01"] == ("FAILED_TERMINAL", "RECEIPT_EXPLICIT_FAILURE") and out["state"] == "FAILED"
    a = attempt_of(w, 0)
    assert (a["status"], a["reason"]) == ("RESOLVED", "FAILED_TERMINAL") and take_files(w) == []


def test_failure_claim_without_a_failure_receipt_is_ambiguous(tmp_path):
    w = make_world(tmp_path, n=1)
    assert w.check(0)["go"]
    w.write_ledger([w.attempt(0)])
    w.write_lane_result([w.lane_child(0, "FAILED_TERMINAL")])
    intake(w)
    assert states(w)["shot_01"][1] == "RECEIPT_MISSING"


def test_lane_exit_code_4_sets_the_afp_halt_once(tmp_path):
    from film_pipeline.production import halt as H
    w = make_world(tmp_path, n=1)
    w.clean_run()
    out = intake(w, lane_exit_code=4)
    assert out["post"].get("halt_set") is True
    assert w.store.find_job(w.job["job_key"])["halt_set"] == 1
    assert H.is_halted() and "lane" in H.halt_reason()
    intake(w, lane_exit_code=4)
    assert kinds(w).count("HALT_SET") == 1


def test_lane_exit_code_8_parks_the_account_with_a_backoff_and_does_not_halt(tmp_path):
    import sqlite3
    import time
    from film_pipeline.production import halt as H
    w = make_world(tmp_path, n=1)
    w.clean_run()
    aid = w.store.find_job(w.job["job_key"])["account_id"]
    out = intake(w, lane_exit_code=8)
    assert out["post"].get("quota_out_parked") is True and not H.is_halted()
    assert w.store.find_job(w.job["job_key"])["halt_set"] == 0
    with sqlite3.connect(w.broker.db_path) as conn:
        until, strikes = conn.execute("SELECT quota_out_until, quota_out_strikes FROM accounts WHERE account_id = ?",
                                      (aid,)).fetchone()
    assert 2 * 3600 - 120 <= until - time.time() <= 2 * 3600 + 5 and strikes == 1   # a 2 h backoff, not the midnight
    again = intake(w, lane_exit_code=8)   # idempotent while parked: no second strike, the park is not extended
    assert again["post"].get("quota_out_parked") is True
    with sqlite3.connect(w.broker.db_path) as conn:
        assert conn.execute("SELECT quota_out_until, quota_out_strikes FROM accounts WHERE account_id = ?",
                            (aid,)).fetchone() == (until, 1)


def test_modified_batch_request_holds_every_child(tmp_path):
    w = make_world(tmp_path, n=2)
    w.clean_run()
    p = w.job_dir / "batch_request.json"
    p.write_text(p.read_text(encoding="utf-8").replace("max", "fast"), encoding="utf-8")
    out = intake(w)
    assert out["state"] == "AMBIGUOUS"
    assert {r for _, r in states(w).values()} == {"REQUEST_MODIFIED_OR_MISSING"} and take_files(w) == []


def test_d26_a_batch_whose_slots_are_not_sorted_is_not_flagged_modified(tmp_path):
    """The request lists slots in plan order, the job store returns children ORDER BY slot_id: that is not a change."""
    w = make_world(tmp_path, n=3, slot_ids=["S523", "S508", "S510"])
    assert [s["slot_id"] for s in w.request["slots"]] != sorted(s["slot_id"] for s in w.request["slots"])
    w.clean_run()
    out = intake(w)
    assert "REQUEST_MODIFIED_OR_MISSING" not in {r for _, r in states(w).values()}
    assert out["state"] == "REGISTERED" and {s for s, _ in states(w).values()} == {"REGISTERED"}


def test_d26_a_removed_or_duplicated_slot_is_still_a_modified_request(tmp_path):
    from film_pipeline.agentic.lane_intake import _same_slot_set
    kids = [{"slot_id": "A"}, {"slot_id": "B"}]
    assert _same_slot_set([{"slot_id": "B"}, {"slot_id": "A"}], kids) is True
    assert _same_slot_set([{"slot_id": "A"}], kids) is False
    assert _same_slot_set([{"slot_id": "A"}, {"slot_id": "A"}], kids) is False
    assert _same_slot_set([{"slot_id": "A"}, {"slot_id": "B"}, {"slot_id": "C"}], kids) is False
    assert _same_slot_set(None, kids) is False and _same_slot_set(["A", "B"], kids) is False


def test_a_take_file_conflict_is_ambiguous_and_nothing_is_overwritten(tmp_path):
    w = make_world(tmp_path, n=1)
    w.clean_run()
    (w.film / "takes").mkdir(exist_ok=True)
    (w.film / "takes" / "S1_v1_t1.mp4").write_bytes(b"someone else's file")
    intake(w)
    assert states(w)["shot_01"][1] == "TAKE_FILE_CONFLICT"
    assert (w.film / "takes" / "S1_v1_t1.mp4").read_bytes() == b"someone else's file"


def test_unknown_files_in_the_batch_are_reported_not_trusted(tmp_path):
    w = make_world(tmp_path, n=1)
    w.clean_run()
    (w.batch_dir() / "shot_77.mp4").write_bytes(b"stranger")
    out = intake(w)
    assert out["state"] == "REGISTERED" and "UNKNOWN_EVIDENCE" in alarm_codes(w) and out["attention"]
    assert take_files(w) == ["S1_v1_t1.mp4"]


def test_the_dispatch_receipt_is_send_metadata_not_unknown_evidence(tmp_path):
    # the Muse client writes dispatch_receipt.json into the batch dir (late-result recovery); intake of -19 called it
    # UNKNOWN_EVIDENCE, so every real batch ended in attention and the V5 keyframe auto-resend never fired
    w = make_world(tmp_path, n=1)
    w.clean_run()
    (w.batch_dir() / "dispatch_receipt.json").write_text(
        '{"schema": "muse_dispatch_receipt/v1", "account_id": "acc", "chat_url": ""}', encoding="utf-8")
    out = intake(w)
    assert out["state"] == "REGISTERED" and "UNKNOWN_EVIDENCE" not in alarm_codes(w) and not out["attention"], out
    assert take_files(w) == ["S1_v1_t1.mp4"]


def test_intake_of_an_unknown_or_unprepared_job(tmp_path):
    w = make_world(tmp_path, n=1)
    assert LI.intake_job("nope", store=w.store, broker_db=w.broker.db_path)["code"] == "NOT_FOUND"


# ---- regressions from the Codex review (round 1) ------------------------------------------------------------------------
def test_broker_committed_not_sent_with_an_unreadable_ledger_is_held(tmp_path):
    w = make_world(tmp_path, n=1)
    assert w.settle_not_sent(0)["ok"]
    w.write_ledger(None, raw="{nope")
    w.write_lane_result([])
    out = intake(w)
    assert out["state"] == "AMBIGUOUS" and states(w)["shot_01"][1] == "FILM_LEDGER_UNREADABLE_OR_INVALID"
    assert "LEDGER_UNREADABLE_NOT_SENT" in alarm_codes(w)


def test_batch_receipt_that_says_failed_contradicts_an_ok_slot_receipt(tmp_path):
    w = make_world(tmp_path, n=1)
    w.clean_run()
    s = w.slot(0)
    (w.batch_dir() / "batch_receipt.json").write_text(json.dumps(
        {"batch_id": w.job["job_dir"], "shots": [{"slot_id": s["slot_id"], "request_id": s["request_id"],
                                                   "status": "failed"}]}), encoding="utf-8")
    intake(w)
    assert states(w)["shot_01"][1] == "BATCH_RECEIPT_CONTRADICTS_SLOT_RECEIPT" and take_files(w) == []


@pytest.mark.parametrize("slot_over, batch_top, entry_over, want", [
    # D18: no batch_id on the slot receipt, the batch receipt names this batch -> attributable, registered
    ({"drop": ("batch_id",)}, "JOB", {}, "RESULT_EXACT_EVIDENCE"),
    ({"batch_id": None}, "JOB", {}, "RESULT_EXACT_EVIDENCE"),
    ({"drop": ("batch_id",)}, None, {"batch_id": "JOB"}, "RESULT_EXACT_EVIDENCE"),   # the entry's own batch_id
    # not attributable: nothing names the batch / another batch / the entry is for another request
    ({"drop": ("batch_id",)}, None, {}, "RECEIPT_IDENTITY_MISMATCH:batch_id"),
    ({"drop": ("batch_id",)}, "ffffffffffff", {}, "BATCH_RECEIPT_MALFORMED"),
    ({"batch_id": "ffffffffffff"}, "JOB", {}, "RECEIPT_IDENTITY_MISMATCH:batch_id"),   # a WRONG id never falls back
    ({"drop": ("batch_id",)}, "JOB", {"request_id": "11111111-1111-1111-1111-111111111111", "slot_id": "shot_01"},
     "RECEIPT_IDENTITY_MISMATCH:batch_id"),
])
def test_d18_slot_receipt_without_batch_id_needs_the_batch_receipt_to_name_the_batch(tmp_path, slot_over, batch_top,
                                                                                    entry_over, want):
    w = make_world(tmp_path, n=1)
    assert w.check(0)["go"]
    w.write_clip(0)
    w.write_receipt(0, **slot_over)
    s = w.slot(0)
    job = w.job["job_dir"]
    entry = {"slot_id": s["slot_id"], "request_id": s["request_id"], "status": "ok",
             **{k: (job if v == "JOB" else v) for k, v in entry_over.items()}}
    top = {"batch_id": job if batch_top == "JOB" else batch_top} if batch_top else {}
    (w.batch_dir() / "batch_receipt.json").write_text(json.dumps({**top, "shots": [entry]}), encoding="utf-8")
    w.write_ledger([w.attempt(0)])
    w.write_lane_result([w.lane_child(0)])
    intake(w)
    state, reason = states(w)["shot_01"]
    assert reason == want, (state, reason)
    assert (state == "REGISTERED") == (want == "RESULT_EXACT_EVIDENCE")
    assert bool(take_files(w)) == (want == "RESULT_EXACT_EVIDENCE")


def test_lane_entry_without_the_exact_identity_is_not_a_result(tmp_path):
    w = make_world(tmp_path, n=1)
    assert w.check(0)["go"]
    a = w.good_slot(0)
    w.write_ledger([a])
    child = w.lane_child(0)
    child.pop("request_id")
    w.write_lane_result([child])
    intake(w)
    assert states(w)["shot_01"][1] == "LANE_IDENTITY_INCOMPLETE" and take_files(w) == []


def test_a_broker_child_that_failed_elsewhere_cannot_be_a_result(tmp_path):
    import sqlite3
    w = make_world(tmp_path, n=1)
    w.clean_run()
    with sqlite3.connect(w.broker.db_path) as conn:
        conn.execute("UPDATE lease_children SET outcome = 'PROVIDER_FAILED', final = 1 WHERE child_key = ?",
                     (w.slot(0)["child_key"],))
    intake(w, settle_broker=False)
    assert states(w)["shot_01"][1] == "BROKER_STATE_CONTRADICTS_LANE" and take_files(w) == []


def test_verified_clips_are_promoted_only_for_registered_shots(tmp_path):
    w = make_world(tmp_path, n=2)
    assert w.check(0, 1)["go"]
    a0 = w.good_slot(0)
    w.write_clip(1)                                  # slot 2: clip but no receipt -> held
    w.write_ledger([a0, w.attempt(1)])
    w.write_lane_result([w.lane_child(0), w.lane_child(1)])
    vc = w.job_dir / "verified_clips"
    vc.mkdir()
    (vc / "S1.mp4").write_bytes(w.clips[w.slot(0)["slot_id"]])   # the receipt-verified bytes
    (vc / "S2.mp4").write_bytes(w.clips[w.slot(1)["slot_id"]])
    intake(w)
    assert states(w)["shot_02"][0] == "AMBIGUOUS"
    assert sorted(p.name for p in (w.muse / "verified_clips").iterdir()) == ["S1.mp4"]
    assert (w.film / "takes" / "jobs" / w.job["job_dir"] / "intake" / "verified_clips" / "S2.mp4").is_file()


def test_a_verified_clip_with_other_bytes_than_the_receipt_is_never_promoted(tmp_path):
    w = make_world(tmp_path, n=1)
    w.clean_run()
    vc = w.job_dir / "verified_clips"
    vc.mkdir()
    (vc / "S1.mp4").write_bytes(b"not the receipt-verified bytes")
    intake(w)
    assert states(w)["shot_01"][0] == "REGISTERED"
    assert not (w.muse / "verified_clips").exists() or list((w.muse / "verified_clips").iterdir()) == []
    assert "VERIFIED_CLIP_SHA_MISMATCH" in alarm_codes(w)


def test_an_agreeing_broker_failure_keeps_failed_terminal(tmp_path):
    import sqlite3
    w = make_world(tmp_path, n=1)
    assert w.check(0)["go"]
    w.write_receipt(0, digest="0" * 64, status="failed")
    w.write_ledger([w.attempt(0)])
    w.write_lane_result([w.lane_child(0, "FAILED_TERMINAL")])
    with sqlite3.connect(w.broker.db_path) as conn:
        conn.execute("UPDATE lease_children SET outcome = 'PROVIDER_FAILED', final = 1 WHERE child_key = ?",
                     (w.slot(0)["child_key"],))
    intake(w)
    assert states(w)["shot_01"] == ("FAILED_TERMINAL", "RECEIPT_EXPLICIT_FAILURE")


def test_a_broker_not_sent_over_a_result_corrupt_attempt_is_held(tmp_path):
    w = make_world(tmp_path, n=1)
    assert w.settle_not_sent(0)["ok"]
    w.write_ledger([w.attempt(0, "RESULT_CORRUPT")])
    w.write_lane_result([])
    intake(w)
    assert states(w)["shot_01"][1] == "LEDGER_CONTRADICTS_NOT_SENT"
    a = attempt_of(w, 0)
    assert a["status"] == "RESULT_CORRUPT" and a["fenced"] is False


def test_a_failure_receipt_over_a_result_received_ledger_is_held(tmp_path):
    w = make_world(tmp_path, n=1)
    assert w.check(0)["go"]
    w.write_receipt(0, digest="0" * 64, status="failed")
    w.write_ledger([w.attempt(0, "RESOLVED", reason="RESULT_RECEIVED")])
    w.write_lane_result([w.lane_child(0, "FAILED_TERMINAL")])
    intake(w)
    assert states(w)["shot_01"][1] == "LEDGER_CONTRADICTS_RECEIPT"
    assert attempt_of(w, 0)["reason"] == "RESULT_RECEIVED"


def test_lane_exit_code_4_halts_even_when_the_request_is_modified(tmp_path):
    from film_pipeline.production import halt as H
    w = make_world(tmp_path, n=1)
    w.clean_run()
    p = w.job_dir / "batch_request.json"
    p.write_text(p.read_text(encoding="utf-8").replace("max", "fast"), encoding="utf-8")
    out = intake(w, lane_exit_code=4)
    assert out["state"] == "AMBIGUOUS" and out["post"].get("halt_set") is True
    assert w.store.find_job(w.job["job_key"])["halt_set"] == 1 and H.is_halted()


def test_a_non_string_slot_id_in_the_lane_result_does_not_crash_intake(tmp_path):
    w = make_world(tmp_path, n=1)
    w.clean_run()
    w.write_lane_result([{"slot_id": [], "custody": "RESULT"}])
    intake(w)
    assert states(w)["shot_01"][0] == "AMBIGUOUS" and take_files(w) == []


def test_a_structured_lane_status_never_reaches_the_event_payload(tmp_path):
    w = make_world(tmp_path, n=1)
    assert w.check(0)["go"]
    w.write_ledger([w.attempt(0)])
    w.write_lane_result([], status={"lease_token": "SYNTHETIC_CANARY"})
    intake(w)
    dump = json.dumps(w.store.events(job_key=w.job["job_key"]), default=str)
    assert "SYNTHETIC_CANARY" not in dump and "TOKEN_FIELD_IN_LANE_RESULT" in alarm_codes(w)


# ---- s7.3: qc-audit, then the UI projection, once the takes are committed ---------------------------------------------
def job_row(w):
    return w.store.find_job(w.job["job_key"])


def alarm_reasons(w):
    return " ".join(e["reason"] for e in w.store.events(job_key=w.job["job_key"]) if e["kind"] == "ALARM")


def test_qc_audit_then_ui_projection_run_once_after_the_commit(tmp_path):
    w = make_world(tmp_path, n=2)
    w.clean_run()
    fake = FakeMuse(w)
    out = intake(w, muse_runner=fake)
    assert fake.ops() == ["qc-audit", "ui-projection"] and {p for _, p in fake.calls} == {w.muse}
    assert (out["qc_state"], out["ui_state"]) == ("DONE", "DONE") and out["attention"] is False
    row = job_row(w)
    assert (row["qc_state"], row["ui_state"], row["qc_pending"]) == ("DONE", "DONE", 0)
    assert kinds(w).count("QC_AUDIT_DONE") == 1 and kinds(w).count("UI_PROJECTION_DONE") == 1
    assert kinds(w).index("QC_AUDIT_DONE") > kinds(w).index("JOB_REGISTERED")


def test_a_decided_job_is_not_qc_audited_twice(tmp_path):
    w = make_world(tmp_path, n=2)
    w.clean_run()
    fake = FakeMuse(w)
    intake(w, muse_runner=fake)
    before = (take_files(w), states(w), len(list_takes(w.film)))
    intake(w, muse_runner=fake)
    assert fake.ops() == ["qc-audit", "ui-projection"]
    assert (take_files(w), states(w), len(list_takes(w.film))) == before
    assert kinds(w).count("QC_AUDIT_DONE") == 1


@pytest.mark.parametrize("fake_kw, why", [
    ({"qc_code": 1}, "exit 1"),
    ({"write_report": False}, "not rewritten"),
    ({"raises": RuntimeError("boom")}, "boom"),
])
def test_a_failed_qc_audit_fails_closed_and_the_next_intake_retries_only_qc(tmp_path, fake_kw, why):
    w = make_world(tmp_path, n=2)
    w.clean_run()
    bad = FakeMuse(w, **fake_kw)
    out = intake(w, muse_runner=bad)
    assert bad.ops() == ["qc-audit"] and out["post"]["qc"] == "FAILED" and out["attention"] is True
    row = job_row(w)
    assert (row["qc_state"], row["ui_state"], row["qc_pending"]) == ("FAILED", "PENDING", 1)
    assert row["state"] == "REGISTERED" and "QC_AUDIT_FAILED" in alarm_codes(w) and why in alarm_reasons(w)
    before = (take_files(w), states(w))
    good = FakeMuse(w)
    out = intake(w, muse_runner=good)
    assert good.ops() == ["qc-audit", "ui-projection"] and (out["qc_state"], out["ui_state"]) == ("DONE", "DONE")
    assert (take_files(w), states(w)) == before and job_row(w)["qc_pending"] == 0


def test_qc_audit_behind_the_project_lock_is_deferred_not_failed(tmp_path):
    """T4: exit 3 (Muse project lock held by another writer) queues the step: PENDING, no ALARM, no attention; the next
    intake runs it and the result is recorded."""
    w = make_world(tmp_path, n=2)
    w.clean_run()
    busy = FakeMuse(w, qc_code=LI.QC_LOCK_BUSY_EXIT)
    out = intake(w, muse_runner=busy)
    assert busy.ops() == ["qc-audit"] and out["post"]["qc"] == "DEFERRED" and out["attention"] is False
    row = job_row(w)
    assert (row["qc_state"], row["ui_state"], row["qc_pending"]) == ("PENDING", "PENDING", 1)
    assert "QC_AUDIT_DEFERRED" in kinds(w) and not alarm_codes(w)
    good = FakeMuse(w)
    out = intake(w, muse_runner=good)
    assert good.ops() == ["qc-audit", "ui-projection"] and (out["qc_state"], out["ui_state"]) == ("DONE", "DONE")
    row = job_row(w)
    assert row["qc_pending"] == 0 and kinds(w).count("QC_AUDIT_DONE") == 1


def _clone_job(w, suffix, qc_state, qc_at):
    """A second job row of the same Muse film (fixture helper: only the columns the qc step reads matter)."""
    row = w.store.find_job(w.job["job_key"])
    row = {**row, "job_key": row["job_key"] + suffix, "job_dir": row["job_dir"] + suffix,
           "qc_state": qc_state, "qc_at": qc_at}
    cols = ", ".join(row)
    with w.store.transaction() as conn:
        conn.execute(f"INSERT INTO jobs ({cols}) VALUES ({', '.join('?' for _ in row)})", tuple(row.values()))
    return row["job_key"]


def test_a_project_wide_audit_closes_the_deferred_qc_of_a_sibling_job(tmp_path):
    w = make_world(tmp_path, n=2)
    w.clean_run()
    old = _clone_job(w, "-old", "PENDING", "2020-01-01T00:00:00.000000Z")       # deferred long before this audit
    never = _clone_job(w, "-never", "PENDING", "")                               # never claimed: not ours to close
    failed = _clone_job(w, "-failed", "FAILED", "2020-01-01T00:00:00.000000Z")   # a real failure stays open
    out = intake(w, muse_runner=FakeMuse(w))
    assert out["post"]["qc"] == "DONE" and out["post"]["qc_covered_siblings"] == 1
    got = {k: w.store.find_job(k)["qc_state"] for k in (old, never, failed)}
    assert got == {old: "DONE", never: "PENDING", failed: "FAILED"}
    assert any(e["kind"] == "QC_AUDIT_DONE" and "covered by" in e["reason"] for e in w.store.events(job_key=old))


def test_a_stale_audit_report_is_not_success(tmp_path):
    import os
    w = make_world(tmp_path, n=1)
    w.clean_run()
    report = w.muse / "qc_audit_report.json"
    report.write_text(json.dumps({"per_shot_qc": {}}), encoding="utf-8")
    os.utime(report, (1_000_000, 1_000_000))
    out = intake(w, muse_runner=FakeMuse(w, write_report=False))
    assert out["post"]["qc"] == "FAILED" and "not rewritten" in alarm_reasons(w)


def test_a_failed_ui_projection_retries_only_the_projection(tmp_path):
    w = make_world(tmp_path, n=1)
    w.clean_run()
    bad = FakeMuse(w, ui_code=1, ui_out="Traceback")
    out = intake(w, muse_runner=bad)
    assert bad.ops() == ["qc-audit", "ui-projection"] and (out["post"]["qc"], out["post"]["ui"]) == ("DONE", "FAILED")
    row = job_row(w)
    assert (row["qc_state"], row["ui_state"], row["qc_pending"]) == ("DONE", "FAILED", 1)
    assert out["attention"] is True and "UI_PROJECTION_FAILED" in alarm_codes(w)
    good = FakeMuse(w)
    intake(w, muse_runner=good)
    assert good.ops() == ["ui-projection"] and (job_row(w)["ui_state"], job_row(w)["qc_pending"]) == ("DONE", 0)


def test_a_skipped_ui_projection_is_recorded_not_failed(tmp_path):
    w = make_world(tmp_path, n=1)
    w.clean_run()
    out = intake(w, muse_runner=FakeMuse(w, ui_out=LI.UI_SKIPPED))
    assert (out["qc_state"], out["ui_state"], out["attention"]) == ("DONE", "SKIPPED", False)
    assert "UI_PROJECTION_SKIPPED" in kinds(w) and job_row(w)["qc_pending"] == 0


def test_no_qc_audit_when_no_take_was_registered(tmp_path):
    w = make_world(tmp_path, n=1)
    assert w.check(0)["go"]
    w.write_ledger([w.attempt(0)])
    w.write_lane_result([], status={})
    fake = FakeMuse(w)
    intake(w, muse_runner=fake)
    assert states(w)["shot_01"][0] != "REGISTERED" and fake.calls == []
    row = job_row(w)
    assert (row["qc_state"], row["ui_state"], row["qc_pending"]) == ("", "", 0)


def test_run_muse_steps_false_leaves_the_steps_pending(tmp_path):
    w = make_world(tmp_path, n=1)
    w.clean_run()
    out = intake(w, run_muse_steps=False)
    row = job_row(w)
    assert (row["qc_state"], row["ui_state"], row["qc_pending"]) == ("PENDING", "PENDING", 1)
    assert out["attention"] is True and "QC_AUDIT_DONE" not in kinds(w)


def _force_qc(w, state, at):
    with w.store.transaction() as conn:
        conn.execute("UPDATE jobs SET qc_state = ?, qc_at = ? WHERE job_key = ?", (state, at, w.job["job_key"]))


def test_a_fresh_running_step_is_busy_and_a_stale_one_is_reclaimed(tmp_path):
    from datetime import datetime, timedelta, timezone
    w = make_world(tmp_path, n=1)
    w.clean_run()
    intake(w, run_muse_steps=False)
    fmt = "%Y-%m-%dT%H:%M:%S.%fZ"
    _force_qc(w, "RUNNING", datetime.now(timezone.utc).strftime(fmt))
    busy = FakeMuse(w)
    out = intake(w, muse_runner=busy)
    assert busy.calls == [] and out["post"]["qc"] == "BUSY" and job_row(w)["qc_state"] == "RUNNING"
    _force_qc(w, "RUNNING", (datetime.now(timezone.utc) - timedelta(hours=3)).strftime(fmt))
    ok = FakeMuse(w)
    intake(w, muse_runner=ok)
    assert ok.ops() == ["qc-audit", "ui-projection"] and job_row(w)["qc_state"] == "DONE"


def test_a_v1_job_store_is_migrated_and_its_owed_qc_stays_owed(tmp_path):
    import sqlite3
    from film_pipeline.agentic import lane_jobs as LJ
    db = tmp_path / "v1.sqlite3"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE jobs (job_key TEXT PRIMARY KEY, qc_pending INTEGER NOT NULL DEFAULT 0)")
        conn.execute("INSERT INTO jobs (job_key, qc_pending) VALUES ('owed', 1), ('clean', 0)")
        conn.execute("PRAGMA user_version = 1")
    LJ.JobStore(db)
    with sqlite3.connect(db) as conn:
        rows = {k: (q, u) for k, q, u in conn.execute("SELECT job_key, qc_state, ui_state FROM jobs")}
        assert conn.execute("PRAGMA user_version").fetchone()[0] == LJ.SCHEMA_VERSION
    assert rows == {"owed": ("PENDING", "PENDING"), "clean": ("", "")}


def test_a_recent_unchanged_audit_report_is_not_success(tmp_path):
    w = make_world(tmp_path, n=1)
    w.clean_run()
    (w.muse / "qc_audit_report.json").write_text(json.dumps({"per_shot_qc": {}}), encoding="utf-8")   # just written
    out = intake(w, muse_runner=FakeMuse(w, write_report=False))
    assert out["post"]["qc"] == "FAILED" and "not rewritten" in alarm_reasons(w)


def test_an_expired_claim_cannot_complete_over_its_successor(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    w = make_world(tmp_path, n=1)
    w.clean_run()
    fmt = "%Y-%m-%dT%H:%M:%S.%fZ"

    class Takeover(FakeMuse):
        """While the first claimant is inside Muse, its claim expires and a second intake takes the step over."""

        def __call__(self, op, project):
            if op == "qc-audit" and not self.calls:
                _force_qc(w, "RUNNING", (datetime.now(timezone.utc) - timedelta(hours=3)).strftime(fmt))
                # A real successor claims only after the TTL, so its stamp is always later than the first one. The
                # forced expiry above skips that wait, so give the successor a later clock; otherwise both stamps can
                # fall in one Windows clock tick and be equal (B7 flake, 1 in 5).
                later = (datetime.now(timezone.utc) + timedelta(seconds=1)).strftime(fmt)
                with monkeypatch.context() as m:
                    m.setattr(LI, "_now", lambda: later)
                    LI._claim_step(w.store, w.job["job_key"], "qc_state", "qc_at")   # the successor's claim
            return super().__call__(op, project)   # ... and the first claimant's run still succeeds

    out = intake(w, muse_runner=Takeover(w))
    row = job_row(w)
    assert out["post"]["qc"] == "FENCED" and row["qc_state"] == "RUNNING"   # still the successor's
    assert "QC_AUDIT_DONE" not in kinds(w) and "UI_PROJECTION_DONE" not in kinds(w)


def test_default_muse_runner_runs_qc_audit_without_its_own_ui_sync(tmp_path, monkeypatch):
    seen: list[list[str]] = []

    def fake_run(argv, **_kw):
        seen.append(list(argv))
        return type("P", (), {"returncode": 0, "stdout": "ok", "stderr": ""})()

    monkeypatch.setattr(LI.subprocess, "run", fake_run)
    assert LI.run_muse_cli("qc-audit", tmp_path) == (0, "ok")
    assert seen[0][1:] == ["-m", "muse_studio.cli", "qc-audit", str(tmp_path), "--no-ui-sync",
                           "--lock-wait-s", f"{LI.QC_INTAKE_LOCK_WAIT_S:.0f}"]


# ---- A6-H1: the design may move between lane completion and intake ----------------------------------------------------
def _finished_lane(tmp_path, n=2):
    w = make_world(tmp_path, n=n)
    w.clean_run()
    return w


@pytest.mark.parametrize("how, reason", [("redesign", "SLOT_INELIGIBLE_DESIGN_CHANGED"),
                                         ("remove", "SLOT_INELIGIBLE_SHOT_REMOVED")])
def test_a_shot_changed_after_the_lane_finished_is_not_registered(tmp_path, how, reason):
    """The lane finished RESULT for both slots, then shot S1 was redesigned (or removed): its take is AMBIGUOUS with
    nothing registered, nothing settled and nothing fenced; the untouched slot is registered as usual."""
    w = _finished_lane(tmp_path)
    w.redesign(0) if how == "redesign" else w.remove_shot(0)
    out = intake(w)
    assert states(w) == {"shot_01": ("AMBIGUOUS", reason), "shot_02": ("REGISTERED", "RESULT_EXACT_EVIDENCE")}, out
    assert len(take_files(w)) == 1                                  # only the untouched slot became a take
    a = attempt_of(w, 0)
    assert (a["status"], a["fenced"]) == ("UNCONFIRMED", False)    # untouched: only intake settles, and it did not
    assert attempt_of(w, 1)["status"] == "RESOLVED"


def test_a_design_that_cannot_be_read_holds_the_result_fail_closed(tmp_path):
    w = _finished_lane(tmp_path, n=1)
    (w.muse / "shots_manifest.json").write_text("{not json", encoding="utf-8")
    out = intake(w)
    assert states(w) == {"shot_01": ("AMBIGUOUS", "DESIGN_UNREADABLE")}, out
    assert not take_files(w)


def test_a_design_check_that_cannot_run_holds_the_result_fail_closed(tmp_path):
    w = _finished_lane(tmp_path, n=1)
    intake(w, design_checker=lambda film, slots: ({}, "design check did not run: OSError"))
    assert states(w) == {"shot_01": ("AMBIGUOUS", "DESIGN_UNREADABLE")}
    assert not take_files(w)


def test_the_design_check_is_only_asked_about_result_children(tmp_path):
    """A NOT_SENT child is not a result: the checker sees only the RESULT slot (and is not run when there is none)."""
    w = make_world(tmp_path, n=2)
    assert w.check(0, 1)["go"]
    w.write_ledger([w.good_slot(0)])
    w.settle_not_sent(1)
    w.write_lane_result([w.lane_child(0), w.lane_child(1, "NOT_SENT_PROVEN")])
    seen: list = []

    def checker(film, slots):
        seen.append([s["slot_id"] for s in slots])
        return {}, ""

    intake(w, design_checker=checker)
    assert seen == [["shot_01"], ["shot_01"]]   # before the locks, and again under them


@pytest.mark.parametrize("how, reason", [("redesign", "SLOT_INELIGIBLE_DESIGN_CHANGED"),
                                         ("remove", "SLOT_INELIGIBLE_SHOT_REMOVED"),
                                         ("unreadable", "DESIGN_UNREADABLE")])
def test_a_design_that_moves_while_intake_waits_for_the_lock_is_not_registered(tmp_path, how, reason):
    """A6-H1 round 2 (TOCTOU): the design check before the lock said "unchanged", then shot S1 was redesigned/removed (or
    the manifest broke) before intake got the film locks. _commit re-checks under the film-ledger lock, right before
    register_take: shot_01 is AMBIGUOUS, no take, the broker is not settled for it; shot_02 is registered as usual."""
    w = _finished_lane(tmp_path)
    calls: list[int] = []

    def checker(film, slots):
        if calls:                                 # second call = the one under the lock: the world moved after the first
            if how == "redesign":
                w.redesign(0)
            elif how == "remove":
                w.remove_shot(0)
            else:
                (w.muse / "shots_manifest.json").write_text("{not json", encoding="utf-8")
        calls.append(len(slots))
        return LI.run_design_check(film, slots)

    out = intake(w, design_checker=checker)
    assert calls == [2, 2], calls                 # both RESULT slots are re-checked under the lock
    held = {"shot_01": ("AMBIGUOUS", reason)}
    held["shot_02"] = ("AMBIGUOUS", reason) if how == "unreadable" else ("REGISTERED", "RESULT_EXACT_EVIDENCE")
    assert states(w) == held, out
    assert len(take_files(w)) == (0 if how == "unreadable" else 1)
    assert w.child_row(0)["final"] == 0 and w.child_row(0)["outcome"] != "PASSED"   # nothing settled for the held slot
    assert (attempt_of(w, 0)["status"], attempt_of(w, 0)["fenced"]) == ("UNCONFIRMED", False)


# ---- a lane that REFUSED the whole request before it wrote the film ledger (LANE_REFUSED_BEFORE_LEDGER) -------------------
def _refused(tmp_path, *, n=1, code="REQUEST_INVALID", settle=True):
    """The pilot-1 shape: the lane refused the request, so the film ledger was never written and the broker child was
    settled NOT_SENT without ever passing the pre-Enter check."""
    w = make_world(tmp_path, n=n)
    if settle:
        for i in range(n):
            assert w.settle_not_sent(i)["ok"]
    w.write_lane_result([w.lane_child(i, "NOT_SENT_PROVEN", reason=code) for i in range(n)], status="REFUSED",
                        reason=f"{code}: refused before any send")
    assert not (w.muse / "film_send_ledger.json").exists()
    return w


def _held(w, out, reason="FILM_LEDGER_UNREADABLE_OR_INVALID"):
    assert out["state"] == "AMBIGUOUS", out
    assert {r for _, r in states(w).values()} == {reason}, states(w)
    assert "LEDGER_ABSENT_LANE_REFUSED" not in alarm_codes(w)


def _new_wave_spec(w):
    return {"film_root": str(w.film), "muse_film": str(w.muse), "wave_id": "w9", "kind": "video", "account_id": "acc_1",
            "lease_key": "L-w9", "epoch": 1, "muse_tag": "muse-v1.0-r15",
            "slots": [{"slot_id": "shot_01", "child_key": "k9", "shot_id": "S1", "shot_version": 1, "take_index": 1,
                       "input_digest": w.slot(0)["input_digest"], "prompt_text": "p",
                       "inputs": [{"role": "first_frame", "path": str(w.tmp / "first_frame.png")}]}]}


def test_a_lane_that_refused_before_the_ledger_resolves_not_sent_and_frees_the_shot_version(tmp_path):
    import copy

    from film_pipeline.agentic import lane_jobs as LJ
    w = _refused(tmp_path)
    spec = _new_wave_spec(w)
    busy = LJ.prepare_job(copy.deepcopy(spec), store=w.store)
    assert not busy["ok"] and busy["code"] == "SHOT_VERSION_BUSY", busy   # the unresolved child holds S1 v1
    out = intake(w)
    assert out["state"] == "NOT_SENT", out
    assert states(w)["shot_01"] == ("NOT_SENT", "LANE_REFUSED_BEFORE_LEDGER")
    assert "LEDGER_ABSENT_LANE_REFUSED" in alarm_codes(w)
    assert not (w.muse / "film_send_ledger.json").exists()   # intake never creates the film ledger
    assert take_files(w) == [] and list_takes(w.film) == []
    assert w.child_row(0)["final"] == 1 and w.child_row(0)["outcome"] == "NOT_SENT"
    # the shot version is free again: a NEW wave is no longer SHOT_VERSION_BUSY (it needs the usual rebind)
    plain = LJ.prepare_job(copy.deepcopy(spec), store=w.store)
    assert not plain["ok"] and plain["code"] == "TAKE_IDENTITY_EXISTS", plain
    spec["slots"][0]["rebind_of"] = {"batch_id": w.job["job_dir"], "request_id": w.slot(0)["request_id"]}
    again = LJ.prepare_job(spec, store=w.store)
    assert again["ok"], again


def test_the_pre_ledger_refusal_codes_are_the_allowlist():
    assert LI.LANE_REFUSED_PRE_LEDGER_CODES == {
        "REQUEST_INVALID", "REQUEST_HAS_SECRET", "REQUEST_UNREADABLE", "FILM_PROJECT_MISSING", "MANIFEST_MISSING",
        "MANIFEST_INVALID", "MANIFEST_UNREADABLE", "SHOT_NOT_IN_MANIFEST", "FIRST_FRAME_MISSING", "FREEZE_MISMATCH",
        "JOB_DIR_EXISTS_DIFFERENT"}


@pytest.mark.parametrize("code", sorted(LI.LANE_REFUSED_PRE_LEDGER_CODES))
def test_every_allowlisted_pre_ledger_refusal_resolves_not_sent(tmp_path, code):
    w = _refused(tmp_path, n=2, code=code)
    out = intake(w)
    assert out["state"] == "NOT_SENT", out
    assert {r for _, r in states(w).values()} == {"LANE_REFUSED_BEFORE_LEDGER"}


@pytest.mark.parametrize("code", ["RECORD_REFUSED_PENDING_SEND", "BATCH_ALREADY_STARTED", "STALE_INPUT", "HALTED",
                                  "BLOCKED", "A_NEW_REFUSAL", ""])
def test_a_refusal_outside_the_allowlist_stays_ambiguous(tmp_path, code):
    w = _refused(tmp_path, code=code)
    _held(w, intake(w))


def test_a_top_level_reason_that_does_not_name_the_child_code_stays_ambiguous(tmp_path):
    w = _refused(tmp_path)
    w.write_lane_result([w.lane_child(0, "NOT_SENT_PROVEN", reason="REQUEST_INVALID")], status="REFUSED",
                        reason="STALE_INPUT: another refusal")
    _held(w, intake(w))


@pytest.mark.parametrize("ledger", ["garbage", "wrong_shape", "unreadable"])
def test_an_unreadable_or_invalid_ledger_never_takes_the_refusal_path(tmp_path, ledger):
    w = _refused(tmp_path)
    if ledger == "garbage":
        w.write_ledger(None, raw="{nope")
    elif ledger == "wrong_shape":
        w.write_ledger(None, raw=json.dumps({"entries": "x"}))
    else:
        (w.muse / "film_send_ledger.json").mkdir()   # exists but is not a readable file: LedgerError, not LedgerAbsent
    _held(w, intake(w))


def test_a_readable_ledger_without_the_attempt_is_not_the_refusal_path(tmp_path):
    w = _refused(tmp_path)
    w.write_ledger([])
    out = intake(w)
    assert out["state"] != "NOT_SENT" or states(w)["shot_01"][1] != "LANE_REFUSED_BEFORE_LEDGER"
    assert "LEDGER_ABSENT_LANE_REFUSED" not in alarm_codes(w)
    assert states(w)["shot_01"][1] != "LANE_REFUSED_BEFORE_LEDGER"


@pytest.mark.parametrize("flip", ["status_completed", "status_missing", "custody_ambiguous", "custody_result",
                                  "no_lane_result", "no_lane_entry", "lane_result_invalid"])
def test_a_flipped_lane_condition_stays_ambiguous(tmp_path, flip):
    w = _refused(tmp_path)
    lane = w.job_dir / "lane_result.json"
    body = json.loads(lane.read_text(encoding="utf-8"))
    if flip == "status_completed":
        body["status"] = "COMPLETED"
    elif flip == "status_missing":
        body.pop("status")
    elif flip == "custody_ambiguous":
        body["children"][0]["custody"] = "AMBIGUOUS"
    elif flip == "custody_result":
        body["children"][0]["custody"] = "RESULT"
    elif flip == "no_lane_entry":
        body["children"] = []
    if flip == "no_lane_result":
        lane.unlink()
    elif flip == "lane_result_invalid":
        lane.write_text("{nope", encoding="utf-8")
    else:
        lane.write_text(json.dumps(body), encoding="utf-8")
    out = intake(w)
    assert out["state"] == "AMBIGUOUS", out
    assert states(w)["shot_01"][1] != "LANE_REFUSED_BEFORE_LEDGER"
    assert "LEDGER_ABSENT_LANE_REFUSED" not in alarm_codes(w)


def test_a_child_that_passed_the_pre_enter_check_never_takes_the_refusal_path(tmp_path):
    w = _refused(tmp_path, settle=False)
    assert w.check(0)["go"]   # CHECK_GO audited: the child reached SUBMITTING ...
    assert w.broker.enter_not_issued(w.lease_key, lease_token=w.token, child_key=w.slot(0)["child_key"],
                                     incarnation="inc-1", epoch=1, reason="test: the Enter was not issued")["ok"]
    assert w.child_row(0)["final"] == 1 and w.child_row(0)["outcome"] == "NOT_SENT"   # ... then closed NOT_SENT
    _held(w, intake(w))


def test_a_broker_child_that_is_not_final_never_takes_the_refusal_path(tmp_path):
    w = _refused(tmp_path, settle=False)   # PREPARING, still open
    _held(w, intake(w))
    assert w.child_row(0)["final"] == 0


@pytest.mark.parametrize("what", ["clip", "receipt"])
def test_files_for_the_slot_keep_a_refused_lane_ambiguous(tmp_path, what):
    w = _refused(tmp_path)
    digest = w.write_clip(0)
    if what == "receipt":
        w.write_receipt(0, digest)
    out = intake(w)
    assert out["state"] == "AMBIGUOUS", out
    assert states(w)["shot_01"][1] != "LANE_REFUSED_BEFORE_LEDGER"
    assert "LEDGER_ABSENT_LANE_REFUSED" not in alarm_codes(w)


def test_a_broker_database_that_cannot_show_the_audit_trail_counts_as_checked(tmp_path):
    import sqlite3
    w = _refused(tmp_path)
    with sqlite3.connect(w.broker.db_path) as conn:
        conn.execute("DROP TABLE child_audit")
    out = intake(w)
    assert out["state"] != "NOT_SENT" and "LEDGER_ABSENT_LANE_REFUSED" not in alarm_codes(w)


def test_a_ledger_that_appears_while_intake_waits_for_the_locks_holds_the_child(tmp_path, monkeypatch):
    w = _refused(tmp_path)
    real, calls = LI.read_ledger, []

    def read_ledger(muse_film):
        calls.append(1)
        if len(calls) > 1:   # the second read is the one under the film locks: a ledger shows up in between
            w.write_ledger([w.attempt(0, "UNCONFIRMED")])
        return real(muse_film)

    monkeypatch.setattr(LI, "read_ledger", read_ledger)
    out = intake(w)
    assert len(calls) == 2
    assert out["state"] == "AMBIGUOUS" and states(w)["shot_01"] == ("AMBIGUOUS", "LEDGER_APPEARED_DURING_INTAKE")


def test_the_refusal_path_is_decided_once_and_never_redecided(tmp_path):
    w = _refused(tmp_path)
    assert intake(w)["state"] == "NOT_SENT"
    w.write_ledger([w.attempt(0, "UNCONFIRMED")])   # a ledger appearing later changes nothing for a decided job
    again = intake(w)
    assert again["state"] == "NOT_SENT" and states(w)["shot_01"] == ("NOT_SENT", "LANE_REFUSED_BEFORE_LEDGER")


# ---- D1: the VM named the clips by index (shot_01.mp4) while the slots are S15/S16 ------------------------------------
def _index_named_world(tmp_path, *, n=2, lane_from=True, mutate=None):
    """Slots S15/S16..; the clips and per-slot receipts are named shot_01.. (the receipt still carries the real slot_id,
    request_id and sha256, and ``output_file`` is the index name). ``mutate(w)`` may break the evidence."""
    ids = ["S15", "S16", "S20"][:n]
    w = make_world(tmp_path, n=n, slot_ids=ids)
    assert w.check(*range(n))["go"]
    attempts = []
    for i in range(n):
        name = f"shot_{i + 1:02d}"
        w.write_clip(i, name=f"{name}.mp4")
        w.write_receipt(i, name=f"{name}_receipt.json", output_file=f"{name}.mp4")
        attempts.append(w.attempt(i))
    w.write_ledger(attempts)
    w.write_lane_result([w.lane_child(i, evidence={"mapped_from": f"shot_{i + 1:02d}.mp4"} if lane_from else {})
                         for i in range(n)])
    if mutate:
        mutate(w)
    return w


def test_index_named_clips_are_registered_from_the_evidence_path(tmp_path):
    w = _index_named_world(tmp_path)
    out = intake(w)
    assert out["ok"] and out["state"] == "REGISTERED", out
    assert states(w) == {"S15": ("REGISTERED", "RESULT_EXACT_EVIDENCE"), "S16": ("REGISTERED", "RESULT_EXACT_EVIDENCE")}
    assert take_files(w) == ["S1_v1_t1.mp4", "S2_v1_t1.mp4"]
    assert (w.film / "takes" / "S1_v1_t1.mp4").read_bytes() == w.clips["S15"]   # the bytes of shot_01.mp4
    assert (w.film / "takes" / "S2_v1_t1.mp4").read_bytes() == w.clips["S16"]
    assert "UNKNOWN_EVIDENCE" not in alarm_codes(w)
    for i in (0, 1):
        assert (attempt_of(w, i)["status"], attempt_of(w, i)["reason"]) == ("RESOLVED", "RESULT_RECEIVED")
        assert w.child_row(i)["final"] == 1 and w.child_row(i)["outcome"] != "NOT_SENT"
    # the lane's own files are untouched: nothing was renamed or moved
    assert sorted(p.name for p in w.batch_dir().iterdir()) == ["shot_01.mp4", "shot_01_receipt.json", "shot_02.mp4",
                                                                "shot_02_receipt.json"]


def test_an_index_named_clip_the_lane_did_not_map_stays_held(tmp_path):
    w = _index_named_world(tmp_path, lane_from=False)   # the lane says nothing about a mapping: files and lane disagree
    out = intake(w)
    assert out["state"] == "AMBIGUOUS", out
    assert {r for _, r in states(w).values()} == {"MAPPED_CLIP_DISAGREE"}, states(w)
    assert take_files(w) == [] and list_takes(w.film) == []


def test_an_orphan_index_named_clip_without_a_receipt_stays_held(tmp_path):
    w = _index_named_world(tmp_path, mutate=lambda w: (w.batch_dir() / "shot_01_receipt.json").unlink())
    out = intake(w)
    assert out["state"] == "AMBIGUOUS", out
    assert states(w)["S15"][0] == "AMBIGUOUS" and "UNKNOWN_EVIDENCE" in alarm_codes(w)
    assert "S1_v1_t1.mp4" not in take_files(w)


@pytest.mark.parametrize("change", [{"sha256": "0" * 64}, {"request_id": "rid-other"}, {"batch_id": "elsewhere"},
                                    {"slot_id": "S99"}])
def test_an_index_named_receipt_that_does_not_match_never_maps(tmp_path, change):
    def mutate(w):
        path = w.batch_dir() / "shot_01_receipt.json"
        path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), **change}), encoding="utf-8")
    w = _index_named_world(tmp_path, mutate=mutate)
    out = intake(w)
    assert out["state"] == "AMBIGUOUS", out
    assert states(w)["S15"][0] == "AMBIGUOUS" and "S1_v1_t1.mp4" not in take_files(w)
    assert "UNKNOWN_EVIDENCE" in alarm_codes(w)


def test_two_index_named_clips_claiming_one_slot_map_neither(tmp_path):
    def mutate(w):
        path = w.batch_dir() / "shot_02_receipt.json"
        rec = json.loads(path.read_text(encoding="utf-8"))
        rec.update(slot_id="S15", request_id=w.slot(0)["request_id"], shot_id="S1")
        path.write_text(json.dumps(rec), encoding="utf-8")
    w = _index_named_world(tmp_path, mutate=mutate)
    out = intake(w)
    assert out["state"] == "AMBIGUOUS", out
    assert {s for s, _ in states(w).values()} == {"AMBIGUOUS"} and take_files(w) == []


def test_an_own_named_receipt_blocks_an_index_named_mapping_for_the_same_slot(tmp_path):
    def mutate(w):
        w.write_receipt(0)   # an own-named S15_receipt.json also exists for S15
    w = _index_named_world(tmp_path, mutate=mutate)
    out = intake(w)
    assert out["state"] == "AMBIGUOUS", out
    assert states(w)["S15"][0] == "AMBIGUOUS" and "S1_v1_t1.mp4" not in take_files(w)


def test_a_mixed_batch_own_named_and_index_named_registers_both(tmp_path):
    w = make_world(tmp_path, n=2, slot_ids=["S15", "S16"])
    assert w.check(0, 1)["go"]
    a0 = w.good_slot(0)                                          # S15 keeps its own names
    w.write_clip(1, name="shot_02.mp4")                          # S16 is index named
    w.write_receipt(1, name="shot_02_receipt.json", output_file="shot_02.mp4")
    w.write_ledger([a0, w.attempt(1)])
    w.write_lane_result([w.lane_child(0), w.lane_child(1, evidence={"mapped_from": "shot_02.mp4"})])
    out = intake(w)
    assert out["ok"] and out["state"] == "REGISTERED", out
    assert take_files(w) == ["S1_v1_t1.mp4", "S2_v1_t1.mp4"]


# ---- backlog R1: audited reconcile of an already-sent job whose broker child never left PREPARING (D2) ------------------
def _sha_of(data: bytes) -> str:
    import hashlib
    return hashlib.sha256(data).hexdigest()


def _d2_world(tmp_path, *, n=2, status="PENDING_SEND", slot_ids=None, decide=True, lane_extra=None):
    """What the pilot-2b lane left: clips + receipts + ledger attempts + a lane result, but NO pre-Enter check, so the
    broker children are still PREPARING. A normal intake holds the job AMBIGUOUS / CHILD_PREPARING_WITH_EVIDENCE.
    The lane result carries ``simulate: false`` (a real run) unless ``lane_extra`` overrides it."""
    w = make_world(tmp_path, n=n, slot_ids=slot_ids)
    attempts = [w.good_slot(i, status) for i in range(n)]
    w.write_ledger(attempts)
    w.write_lane_result([w.lane_child(i) for i in range(n)], **({"simulate": False} if lane_extra is None else lane_extra))
    if decide:
        first = intake(w)
        assert first["state"] == "AMBIGUOUS", first
        assert {r for _s, r in states(w).values()} == {"CHILD_PREPARING_WITH_EVIDENCE"}
    return w


def _audit_rows(w, action="RECONCILE_RESULT"):
    import sqlite3
    with sqlite3.connect(w.broker.db_path) as conn:   # explicit columns: never the lease token
        return conn.execute("SELECT child_key, action, reason FROM child_audit WHERE lease_key = ? AND action = ? "
                            "ORDER BY id", (w.lease_key, action)).fetchall()


def _frozen(w):
    """Everything a refused reconcile must leave alone."""
    return (states(w), take_files(w), json.dumps(w.read_ledger(), sort_keys=True),
            [w.child_row(i) for i in range(len(w.slots))], len(_audit_rows(w)))


def test_a_normal_intake_never_releases_a_preparing_child(tmp_path):
    w = _d2_world(tmp_path)
    assert take_files(w) == [] and all(w.child_row(i)["final"] == 0 for i in (0, 1))
    again = intake(w)                              # decided jobs are never re-decided without the explicit flag
    assert again["state"] == "AMBIGUOUS" and take_files(w) == []
    assert all(w.child_row(i)["final"] == 0 for i in (0, 1)) and _audit_rows(w) == []


def test_reconcile_registers_exact_results_and_settles_the_preparing_children_with_an_audit(tmp_path):
    w = _d2_world(tmp_path)
    out = intake(w, reconcile_prepared=True)
    assert out["ok"] and out["state"] == "REGISTERED", out
    assert states(w) == {"shot_01": ("REGISTERED", "RESULT_EXACT_EVIDENCE_RECONCILED"),
                         "shot_02": ("REGISTERED", "RESULT_EXACT_EVIDENCE_RECONCILED")}
    assert take_files(w) == ["S1_v1_t1.mp4", "S2_v1_t1.mp4"]
    for i in (0, 1):
        a = attempt_of(w, i)
        assert (a["status"], a["reason"]) == ("RESOLVED", "RESULT_RECEIVED")
        row = w.child_row(i)
        assert row["final"] == 1 and row["outcome"] != "NOT_SENT" and row["phase"] != "PREPARING"
    assert w.store.find_job(w.job["job_key"])["broker_settled"] == 1
    rows = _audit_rows(w)
    assert [r[0] for r in rows] == [w.slot(0)["child_key"], w.slot(1)["child_key"]]
    for i, (_ck, action, reason) in enumerate(rows):   # request id + sha + receipt path are in the audit row
        assert action == "RECONCILE_RESULT"
        assert f"request_id={w.slot(i)['request_id']}" in reason
        assert f"sha256={_sha_of(w.clips[w.slot(i)['slot_id']])}" in reason
        assert f"{w.slot(i)['slot_id']}_receipt.json" in reason
    ks = kinds(w)
    assert ks.count("RECONCILE_REOPEN") == 2 and ks.count("CHILD_REGISTERED") == 2 and "BROKER_SETTLED" in ks
    assert "lease_token" not in json.dumps(w.store.events(job_key=w.job["job_key"]), default=str)


@pytest.mark.parametrize("lane_extra", [{"simulate": True}, {}, {"simulate": None}, {"simulate": "false"}])
def test_reconcile_refuses_a_simulated_or_unmarked_lane_result_and_settles_nothing(tmp_path, lane_extra):
    w = _d2_world(tmp_path, lane_extra=lane_extra)
    before, settled = _frozen(w), w.store.find_job(w.job["job_key"])["broker_settled"]
    out = intake(w, reconcile_prepared=True)
    assert not out["ok"] and out["code"] == "RECONCILE_NOT_APPLICABLE" and out["changed"] is False, out
    assert _frozen(w) == before and take_files(w) == [] and _audit_rows(w) == []
    assert all(w.child_row(i)["final"] == 0 and w.child_row(i)["phase"] == "PREPARING" for i in (0, 1))
    assert "REGISTERED" not in {s for s, _r in states(w).values()}
    assert w.store.find_job(w.job["job_key"])["broker_settled"] == settled


def test_reconcile_refuses_a_missing_lane_result_before_any_write(tmp_path):
    w = _d2_world(tmp_path)
    (w.job_dir / "lane_result.json").unlink()
    before = _frozen(w)
    out = intake(w, reconcile_prepared=True)
    assert not out["ok"] and out["code"] == "RECONCILE_NOT_APPLICABLE" and out["changed"] is False, out
    assert _frozen(w) == before and _audit_rows(w) == []


def _staging_dirs(w):
    return [w.muse / ".staging" / w.job["job_dir"], w.film / ".staging" / w.job["job_dir"]]


def _tree(root):
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


@pytest.mark.parametrize("where", ["batch", "job"])
def test_reconcile_refuses_a_simulation_sidecar_before_touching_staging(tmp_path, where):
    w = _d2_world(tmp_path, n=1)                               # lane result says simulate=false ...
    side = (w.batch_dir() if where == "batch" else w.job_dir) / "render_fingerprints.json"
    side.write_text(json.dumps({"batch_id": w.request["batch_id"], "take": 1, "simulate": True, "shots": {}}),
                    encoding="utf-8")                          # ... but the engine's own sidecar says simulated
    for root in _staging_dirs(w):
        root.mkdir(parents=True, exist_ok=True)
        (root / "old_copy.bin").write_bytes(b"keep me")
    staged = [_tree(r) for r in _staging_dirs(w)]
    before, events = _frozen(w), w.store.events(job_key=w.job["job_key"])
    out = intake(w, reconcile_prepared=True)
    assert not out["ok"] and out["code"] == "RECONCILE_NOT_APPLICABLE" and out["changed"] is False, out
    assert [_tree(r) for r in _staging_dirs(w)] == staged      # byte-identical: no rmtree, no re-stage
    assert _frozen(w) == before and w.store.events(job_key=w.job["job_key"]) == events
    assert take_files(w) == [] and _audit_rows(w) == []


def test_reconcile_child_level_check_is_a_second_line(tmp_path):
    from film_pipeline.agentic import lane_intake as LI
    w = _d2_world(tmp_path, n=1)
    (w.batch_dir() / "render_fingerprints.json").write_text(json.dumps({"simulate": True}), encoding="utf-8")
    assert LI._simulation_evidence({"simulate": False}, [w.batch_dir() / "render_fingerprints.json"])
    assert not LI._simulation_evidence({"simulate": False}, [w.batch_dir() / "no_such.json"])
    (w.batch_dir() / "render_fingerprints.json").write_text("{not json", encoding="utf-8")   # exists, unreadable
    assert "cannot be read" in LI._simulation_evidence({"simulate": False}, [w.batch_dir() / "render_fingerprints.json"])
    assert not LI._simulation_evidence({"simulate": False}, [w.batch_dir() / "no_such.json"])
    out = intake(w, reconcile_prepared=True)                   # fail closed at the job level too
    assert not out["ok"] and out["code"] == "RECONCILE_NOT_APPLICABLE" and out["changed"] is False, out


@pytest.mark.parametrize("break_request", ["missing", "hash_mismatch"])
def test_reconcile_with_a_broken_request_is_write_free_but_normal_intake_still_holds(tmp_path, break_request):
    w = make_world(tmp_path, n=1)
    w.write_ledger([w.good_slot(0, "PENDING_SEND")])
    w.write_lane_result([w.lane_child(0)], simulate=False)
    req = w.job_dir / "batch_request.json"
    if break_request == "missing":
        req.unlink()
    else:
        req.write_text(req.read_text(encoding="utf-8") + " ", encoding="utf-8")
    jk = w.job["job_key"]
    before, events, job = _frozen(w), w.store.events(job_key=jk), w.store.find_job(jk)
    out = intake(w, reconcile_prepared=True)
    assert not out["ok"] and out["code"] == "RECONCILE_NOT_APPLICABLE" and out["changed"] is False, out
    assert "batch_request.json" in out["reason"]
    assert _frozen(w) == before and w.store.events(job_key=jk) == events and w.store.find_job(jk) == job
    assert w.child_row(0)["final"] == 0 and w.child_row(0)["phase"] == "PREPARING" and _audit_rows(w) == []
    normal = intake(w)                                         # normal intake keeps the writing ambiguous branch
    assert normal["state"] == "AMBIGUOUS", normal
    assert "REQUEST_MODIFIED_OR_MISSING" in {r for _s, r in states(w).values()}


def test_reconcile_is_idempotent_a_second_run_changes_nothing(tmp_path):
    w = _d2_world(tmp_path)
    assert intake(w, reconcile_prepared=True)["state"] == "REGISTERED"
    before = _frozen(w)
    again = intake(w, reconcile_prepared=True)
    assert not again["ok"] and again["code"] == "RECONCILE_NOT_APPLICABLE", again
    assert _frozen(w) == before and len(_audit_rows(w)) == 2


def test_reconcile_refuses_a_partial_job_and_writes_nothing(tmp_path):
    w = make_world(tmp_path, n=2)
    a0 = w.good_slot(0, "PENDING_SEND")                       # slot 0 is an exact RESULT, slot 1 never produced a clip
    w.write_ledger([a0, w.attempt(1, "PENDING_SEND")])
    w.write_lane_result([w.lane_child(0), w.lane_child(1, "FAILED_TERMINAL")])
    assert intake(w)["state"] == "AMBIGUOUS"
    before = _frozen(w)
    out = intake(w, reconcile_prepared=True)
    assert not out["ok"] and out["code"] in ("RECONCILE_REFUSED", "RECONCILE_NOT_APPLICABLE"), out
    assert _frozen(w) == before and take_files(w) == []
    assert w.store.find_job(w.job["job_key"])["state"] == "AMBIGUOUS"


def test_reconcile_refuses_ambiguous_custody(tmp_path):
    w = make_world(tmp_path, n=1)
    w.write_ledger([w.good_slot(0, "PENDING_SEND")])
    w.write_lane_result([w.lane_child(0, "AMBIGUOUS", reason="LANE_UNSURE")])
    assert intake(w)["state"] == "AMBIGUOUS"
    before = _frozen(w)
    out = intake(w, reconcile_prepared=True)
    assert not out["ok"] and out["code"].startswith("RECONCILE_"), out
    assert _frozen(w) == before and _audit_rows(w) == []


def test_reconcile_refuses_when_a_slot_carries_an_ineligible_mark(tmp_path):
    w = _d2_world(tmp_path, n=1)                               # the mark lives in the job-dir ledger
    (w.job_dir / "unconfirmed_submissions.json").write_text(json.dumps({"entries": [
        {"slot_id": w.slot(0)["slot_id"], "ineligible_reason": "DESIGN_CHANGED"}]}), encoding="utf-8")
    before = _frozen(w)
    out = intake(w, reconcile_prepared=True)
    assert not out["ok"] and out["code"] == "RECONCILE_REFUSED", out
    assert _frozen(w) == before and take_files(w) == [] and _audit_rows(w) == []


@pytest.mark.parametrize("status", ["UNCONFIRMED", "RESOLVED", "FAILED_TERMINAL"])
def test_reconcile_requires_the_film_ledger_attempt_to_be_pending_send(tmp_path, status):
    w = _d2_world(tmp_path, n=1, status="PENDING_SEND")
    ledger = w.read_ledger()
    ledger["entries"][0]["attempts"][0]["status"] = status
    (w.muse / "film_send_ledger.json").write_text(json.dumps(ledger), encoding="utf-8")
    before = _frozen(w)
    out = intake(w, reconcile_prepared=True)
    assert not out["ok"] and out["code"] == "RECONCILE_REFUSED", out
    assert _frozen(w) == before and _audit_rows(w) == []


def test_reconcile_does_nothing_for_a_job_that_is_not_held_for_preparing(tmp_path):
    w = make_world(tmp_path, n=1)
    w.clean_run()
    assert intake(w)["state"] == "REGISTERED"
    before = _frozen(w)
    out = intake(w, reconcile_prepared=True)
    assert not out["ok"] and out["code"] == "RECONCILE_NOT_APPLICABLE", out
    assert _frozen(w) == before and _audit_rows(w) == []


def test_reconcile_refuses_a_broker_child_that_already_left_preparing(tmp_path):
    w = make_world(tmp_path, n=1)
    assert w.check(0)["go"]                                    # SUBMITTING, not PREPARING: not the D2 shape
    w.write_ledger([w.good_slot(0, "PENDING_SEND")])
    w.write_lane_result([w.lane_child(0)], simulate=False)
    out = intake(w, reconcile_prepared=True)                   # first intake of an ADMITTED job under the flag
    assert not out["ok"] and out["code"] == "RECONCILE_REFUSED", out
    assert w.child_row(0)["final"] == 0 and _audit_rows(w) == [] and take_files(w) == []


def test_reconcile_on_a_never_decided_job_registers_it_too(tmp_path):
    w = _d2_world(tmp_path, n=1, decide=False)                 # still ADMITTED: the flag works on the first intake too
    out = intake(w, reconcile_prepared=True)
    assert out["ok"] and out["state"] == "REGISTERED", out
    assert len(_audit_rows(w)) == 1 and w.child_row(0)["final"] == 1


def test_post_commit_refuses_to_close_a_preparing_child_without_reconcile_evidence(tmp_path):
    w = make_world(tmp_path, n=1)
    w.write_ledger([w.good_slot(0, "PENDING_SEND")])
    w.write_lane_result([w.lane_child(0)])
    assert intake(w)["state"] == "AMBIGUOUS"
    jk = w.job["job_key"]
    with w.store.transaction() as conn:                        # forge a REGISTERED child with no reconcile evidence
        conn.execute("UPDATE children SET state='REGISTERED', clip_sha256=? WHERE job_key=?",
                     (_sha_of(w.clips["shot_01"]), jk))
        conn.execute("UPDATE jobs SET state='REGISTERED', broker_settled=0 WHERE job_key=?", (jk,))
    intake(w)                                                  # decided job: only the post-commit steps run
    assert w.child_row(0)["final"] == 0 and _audit_rows(w) == []
    assert "BROKER_SETTLE_FAILED" in alarm_codes(w)
    assert w.store.find_job(jk)["broker_settled"] == 0



# ---- quota-out / NOT_SENT_PROVEN before the Enter: the PREPARING child is settled NOT_SENT, not held --------------------
_QUOTA_GATE = {"consulted": False, "check_ok": False, "enter_issued": False, "refusal": None, "marks": []}


def _quota_world(tmp_path, *, n=1, status="PENDING_SEND", lane_extra=None, custodies=None):
    """What a lane leaves after a quota-out before the Enter: every broker child still PREPARING (the lane never took the
    pre-Enter check), a NOT_SENT_PROVEN lane result, a PENDING_SEND film-ledger attempt per slot, no file at all."""
    w = make_world(tmp_path, n=n)
    w.write_ledger([w.attempt(i, status) for i in range(n)])
    kids = [w.lane_child(i, (custodies or {}).get(i, "NOT_SENT_PROVEN"), reason="QUOTAEXCEEDEDEXCEPTION")
            for i in range(n)]
    w.write_lane_result(kids, **{"status": "FAILED", "simulate": False, "broker": dict(_QUOTA_GATE),
                                 **(lane_extra or {})})
    return w


def _lease_state(w):
    import sqlite3
    with sqlite3.connect(w.broker.db_path) as conn:
        return conn.execute("SELECT state FROM leases WHERE lease_key = ?", (w.lease_key,)).fetchone()[0]


def _cooldown(w):
    import sqlite3
    with sqlite3.connect(w.broker.db_path) as conn:
        return conn.execute("SELECT cooldown_until FROM accounts WHERE account_id = 'acc_1'").fetchone()[0]


def _quota_parked_until(w):
    import sqlite3
    with sqlite3.connect(w.broker.db_path) as conn:
        return conn.execute("SELECT quota_out_until FROM accounts WHERE account_id = 'acc_1'").fetchone()[0] or 0.0


def test_a_quota_out_before_the_enter_settles_not_sent_releases_the_lease_and_frees_the_shot_version(tmp_path):
    import copy

    from film_pipeline.agentic import lane_jobs as LJ
    w = _quota_world(tmp_path, n=1)
    w.broker.cooldown_s = 60.0                       # a NOT_SENT settle must set no cooldown whatever the default is
    spec = _new_wave_spec(w)
    assert LJ.prepare_job(copy.deepcopy(spec), store=w.store)["code"] == "SHOT_VERSION_BUSY"
    out = intake(w)
    assert out["state"] == "NOT_SENT", out
    assert states(w) == {"shot_01": ("NOT_SENT", LI.LANE_NOT_SENT_SETTLED)}
    row = w.child_row(0)
    assert row["final"] == 1 and row["outcome"] == "NOT_SENT" and row["phase"] == "DONE", row
    a = attempt_of(w, 0)
    assert (a["status"], a["reason"], a["fenced"]) == ("RESOLVED", "NOT_SENT", True)
    assert _lease_state(w) == "RELEASED" and _cooldown(w) == 0
    assert take_files(w) == [] and list_takes(w.film) == []
    # the same shot version is free again for the next send of the same take (the usual rebind), nothing is burned
    assert LJ.prepare_job(copy.deepcopy(spec), store=w.store)["code"] == "TAKE_IDENTITY_EXISTS"
    spec["slots"][0]["rebind_of"] = {"batch_id": w.job["job_dir"], "request_id": w.slot(0)["request_id"]}
    assert LJ.prepare_job(spec, store=w.store)["ok"]


def test_a_two_slot_quota_out_settles_both_children(tmp_path):
    w = _quota_world(tmp_path, n=2)
    out = intake(w)
    assert out["state"] == "NOT_SENT", out
    assert set(states(w).values()) == {("NOT_SENT", LI.LANE_NOT_SENT_SETTLED)}
    assert all(w.child_row(i)["final"] == 1 and w.child_row(i)["outcome"] == "NOT_SENT" for i in (0, 1))
    assert _lease_state(w) == "RELEASED"


def test_a_quota_out_exit_code_8_still_parks_the_account_after_the_settle(tmp_path):
    w = _quota_world(tmp_path)
    out = intake(w, lane_exit_code=LI.LANE_EXIT_QUOTA_OUT)
    assert out["state"] == "NOT_SENT" and w.child_row(0)["outcome"] == "NOT_SENT"
    assert _lease_state(w) == "RELEASED" and _cooldown(w) == 0
    assert _quota_parked_until(w) > 0                              # the quota backoff is the quota-out's, not the settle's


def test_the_ledger_attempt_may_already_be_resolved_not_sent(tmp_path):
    w = _quota_world(tmp_path)
    w.write_ledger([w.attempt(0, "RESOLVED", reason="NOT_SENT")])
    assert intake(w)["state"] == "NOT_SENT" and w.child_row(0)["outcome"] == "NOT_SENT"


def _dispatch_receipt(w):
    (w.batch_dir() / "dispatch_receipt.json").write_text(json.dumps({"chat_url": "https://example.invalid/c/1"}),
                                                          encoding="utf-8")


def _job_ledger(w, status, reason=""):
    s = w.slot(0)
    (w.job_dir / "unconfirmed_submissions.json").write_text(json.dumps({"entries": [
        {"shot_id": s["shot_id"], "slot_id": s["slot_id"], "batch_id": w.request["batch_id"], "status": status,
         "reason": reason}]}), encoding="utf-8")


def _break(w, what):
    kid = w.lane_child(0, "NOT_SENT_PROVEN")
    if what == "dispatch_receipt":
        _dispatch_receipt(w)
    elif what == "clip":
        w.write_clip(0)
    elif what == "slot_receipt":
        w.write_clip(0)
        w.write_receipt(0)
    elif what == "batch_receipt":
        (w.batch_dir() / "batch_receipt.json").write_text(json.dumps({"shots": []}), encoding="utf-8")
    elif what == "unknown_file":
        (w.batch_dir() / "stray.mp4").write_bytes(b"x" * 100)
    elif what == "job_ledger_pending":
        _job_ledger(w, "PENDING_SEND")
    elif what == "job_ledger_unconfirmed":
        _job_ledger(w, "UNCONFIRMED", "TimeoutError")
    elif what == "job_ledger_unreadable":
        (w.job_dir / "unconfirmed_submissions.json").write_text("{not json", encoding="utf-8")
    elif what == "late_result":
        w.write_lane_result([kid], status="FAILED", simulate=False, broker=dict(_QUOTA_GATE),
                            late_result={"result_zip": "r.zip", "result_zip_sha256": "0" * 64})
    elif what == "gate_enter_issued":
        w.write_lane_result([kid], status="FAILED", simulate=False,
                            broker={**_QUOTA_GATE, "consulted": True, "check_ok": True, "enter_issued": True})
    elif what == "gate_check_ok":
        w.write_lane_result([kid], status="FAILED", simulate=False,
                            broker={**_QUOTA_GATE, "consulted": True, "check_ok": True})
    elif what == "gate_malformed":
        w.write_lane_result([kid], status="FAILED", simulate=False, broker="ok")
    elif what == "attempt_unconfirmed":
        w.write_ledger([w.attempt(0, "UNCONFIRMED")])
    elif what == "attempt_missing":
        w.write_ledger([])
    elif what == "ineligible_mark":
        w.write_lane_result([w.lane_child(0, "NOT_SENT_PROVEN", ineligible_reason="DESIGN_CHANGED")], status="FAILED",
                            simulate=False, broker=dict(_QUOTA_GATE))
    else:
        raise AssertionError(what)


SEND_EVIDENCE = ["dispatch_receipt", "clip", "slot_receipt", "batch_receipt", "unknown_file", "job_ledger_pending",
                 "job_ledger_unconfirmed", "job_ledger_unreadable", "late_result", "gate_enter_issued", "gate_check_ok",
                 "gate_malformed", "attempt_unconfirmed", "attempt_missing", "ineligible_mark"]


@pytest.mark.parametrize("what", SEND_EVIDENCE)
def test_any_trace_of_a_possible_send_keeps_a_preparing_child_held(tmp_path, what):
    w = _quota_world(tmp_path)
    _break(w, what)
    out = intake(w)
    assert out["state"] == "AMBIGUOUS", out
    assert states(w)["shot_01"][0] == "AMBIGUOUS" and states(w)["shot_01"][1] != LI.LANE_NOT_SENT_SETTLED
    row = w.child_row(0)
    assert row["final"] == 0 and row["phase"] == "PREPARING"        # nothing settled, the lease stays ACTIVE
    assert _lease_state(w) == "ACTIVE" and _audit_rows(w, "SETTLE_NOT_SENT") == []


def test_a_batch_with_one_slot_that_is_not_proven_unsent_is_held_whole(tmp_path):
    w = _quota_world(tmp_path, n=2, custodies={1: "AMBIGUOUS"})
    out = intake(w)
    assert out["state"] == "AMBIGUOUS"
    assert all(w.child_row(i)["final"] == 0 for i in (0, 1)) and _audit_rows(w, "SETTLE_NOT_SENT") == []


def test_a_child_that_passed_the_pre_enter_check_is_never_settled_by_a_lane_claim(tmp_path):
    w = _quota_world(tmp_path)
    assert w.check(0)["go"]                                          # SUBMITTING: possibly sent
    out = intake(w)
    assert out["state"] == "AMBIGUOUS" and w.child_row(0)["final"] == 0 and w.child_row(0)["outcome"] != "NOT_SENT"


def test_without_settle_unsent_the_proven_child_is_held_not_settled(tmp_path):
    w = _quota_world(tmp_path)
    intake(w, settle_unsent=False)
    assert states(w)["shot_01"][1] == "LANE_NOT_SENT_NOT_SETTLED" and w.child_row(0)["final"] == 0


def test_a_broker_that_refuses_the_settle_holds_the_child(tmp_path, monkeypatch):
    from film_pipeline.agentic import broker_api
    w = _quota_world(tmp_path)
    monkeypatch.setattr(broker_api, "settle_not_sent", lambda *a, **k: {"ok": False, "code": "CHILD_PAST_ENTER"})
    intake(w)
    assert states(w)["shot_01"][1] == "SETTLE_NOT_SENT_REFUSED" and w.child_row(0)["final"] == 0


# ---- the audited reconcile settles the held ones (jobs an older intake already parked AMBIGUOUS) -----------------------
def _held_quota_world(tmp_path, *, n=1, lane_extra=None):
    """A job an older intake parked AMBIGUOUS / CHILD_PREPARING_WITH_EVIDENCE: a dispatch receipt made the first intake
    hold it; the receipt is removed afterwards (the batch is confirmed never sent)."""
    w = _quota_world(tmp_path, n=n, lane_extra=lane_extra)
    _dispatch_receipt(w)
    first = intake(w)
    assert first["state"] == "AMBIGUOUS", first
    assert {r for _s, r in states(w).values()} == {"CHILD_PREPARING_WITH_EVIDENCE"}
    (w.batch_dir() / "dispatch_receipt.json").unlink()
    return w


def test_reconcile_settles_a_held_not_sent_proven_job_not_sent_and_frees_the_lease(tmp_path):
    w = _held_quota_world(tmp_path, n=2)
    out = intake(w, reconcile_prepared=True)
    assert out["ok"] and out["state"] == "NOT_SENT", out
    assert set(states(w).values()) == {("NOT_SENT", LI.LANE_NOT_SENT_SETTLED)}
    assert all(w.child_row(i)["final"] == 1 and w.child_row(i)["outcome"] == "NOT_SENT" for i in (0, 1))
    assert _lease_state(w) == "RELEASED" and len(_audit_rows(w, "SETTLE_NOT_SENT")) == 2
    assert take_files(w) == [] and attempt_of(w, 0)["reason"] == "NOT_SENT"
    assert kinds(w).count("RECONCILE_REOPEN") == 2


def test_reconcile_still_refuses_a_not_sent_claim_with_a_trace_of_a_send(tmp_path):
    w = _held_quota_world(tmp_path, n=2)
    _dispatch_receipt(w)                                            # the receipt is still there: not proven
    before = _frozen(w)
    out = intake(w, reconcile_prepared=True)
    assert not out["ok"] and out["code"] == "RECONCILE_REFUSED", out
    assert "dispatch_receipt.json" in out["reason"], out
    assert _frozen(w) == before and _lease_state(w) == "ACTIVE" and _audit_rows(w, "SETTLE_NOT_SENT") == []


def test_reconcile_refuses_a_mixed_job_and_settles_nothing(tmp_path):
    w = make_world(tmp_path, n=2)
    w.write_ledger([w.attempt(0, "PENDING_SEND"), w.good_slot(1, "PENDING_SEND")])
    w.write_lane_result([w.lane_child(0, "NOT_SENT_PROVEN"), w.lane_child(1)], simulate=False)
    assert intake(w)["state"] == "AMBIGUOUS"
    before = _frozen(w)
    out = intake(w, reconcile_prepared=True)
    assert not out["ok"] and out["code"] == "RECONCILE_REFUSED", out
    assert _frozen(w) == before and all(w.child_row(i)["final"] == 0 for i in (0, 1))
    assert _audit_rows(w, "SETTLE_NOT_SENT") == [] and _lease_state(w) == "ACTIVE"


def test_reconcile_refuses_a_not_sent_claim_on_a_simulated_run(tmp_path):
    w = _held_quota_world(tmp_path, lane_extra={"simulate": True})
    out = intake(w, reconcile_prepared=True)
    assert not out["ok"] and out["code"] == "RECONCILE_NOT_APPLICABLE", out
    assert w.child_row(0)["final"] == 0 and _lease_state(w) == "ACTIVE"


def test_reconcile_finishes_a_job_whose_child_the_broker_already_closed_not_sent(tmp_path):
    w = _held_quota_world(tmp_path)
    assert w.settle_not_sent(0)["ok"]                                # the manual `broker settle-not-sent` of the old days
    out = intake(w, reconcile_prepared=True)
    assert out["ok"] and out["state"] == "NOT_SENT", out
    assert states(w)["shot_01"] == ("NOT_SENT", "BROKER_COMMITTED_NOT_SENT")


# ---- ADMITTED but never acquired: no lease, nothing sent ----------------------------------------------------------------
def _ghost_broker(tmp_path):
    from s2_lite_support import Broker, NO_CAPS
    return Broker(tmp_path / "empty.sqlite3", min_reserve_credits=0.0, cooldown_s=0.0, require_owner=False, **NO_CAPS)


def test_an_admitted_job_that_never_acquired_a_lease_settles_not_sent_under_the_reconcile(tmp_path):
    import copy

    from film_pipeline.agentic import lane_jobs as LJ
    w = make_world(tmp_path, n=1)
    ghost = _ghost_broker(tmp_path)                                  # a broker that never saw this job's lease key
    spec = _new_wave_spec(w)
    assert LJ.prepare_job(copy.deepcopy(spec), store=w.store)["code"] == "SHOT_VERSION_BUSY"   # the stale ADMITTED row
    out = intake(w, broker_db=ghost.db_path, reconcile_prepared=True)
    assert out["ok"] and out["state"] == "NOT_SENT", out
    assert states(w) == {"shot_01": ("NOT_SENT", LI.ADMITTED_NEVER_ACQUIRED)}
    assert LI.ADMITTED_NEVER_ACQUIRED in alarm_codes(w)
    assert w.child_row(0)["final"] == 0                              # the real broker (other db) was never touched
    assert LJ.prepare_job(copy.deepcopy(spec), store=w.store)["code"] == "TAKE_IDENTITY_EXISTS"
    spec["slots"][0]["rebind_of"] = {"batch_id": w.job["job_dir"], "request_id": w.slot(0)["request_id"]}
    assert LJ.prepare_job(spec, store=w.store)["ok"]


@pytest.mark.parametrize("what", ["lease_exists", "clip", "dispatch_receipt", "job_ledger", "film_attempt", "lane_result"])
def test_an_admitted_job_with_any_sign_of_a_run_is_not_settled_as_never_acquired(tmp_path, what):
    w = make_world(tmp_path, n=1)
    broker_db = w.broker.db_path if what == "lease_exists" else _ghost_broker(tmp_path).db_path
    if what == "clip":
        w.write_clip(0)
    elif what == "dispatch_receipt":
        _dispatch_receipt(w)
    elif what == "job_ledger":
        _job_ledger(w, "PENDING_SEND")
    elif what == "film_attempt":
        w.write_ledger([w.attempt(0, "PENDING_SEND")])
    elif what == "lane_result":
        w.write_lane_result([w.lane_child(0, "NOT_SENT_PROVEN")], simulate=False)
    out = intake(w, broker_db=broker_db, reconcile_prepared=True)
    assert not (out["ok"] and out["state"] == "NOT_SENT" and states(w)["shot_01"][1] == LI.ADMITTED_NEVER_ACQUIRED), out
    assert states(w)["shot_01"][1] != LI.ADMITTED_NEVER_ACQUIRED


# ---- the three never-started shapes (real stale rows: QUEUED + empty dir, ADMITTED + only batch_request.json, AMBIGUOUS
#      BROKER_CHILD_MISSING): the broker has no child row, the dir holds no lane output -> NOT_SENT, shot version free ----
def _never_started_world(tmp_path, shape, n=2):
    w = make_world(tmp_path, n=n)
    ghost = _ghost_broker(tmp_path)                                  # a broker that has no row for this job
    if shape == "queued":
        (w.job_dir / "batch_request.json").unlink()
        with w.store.transaction() as conn:
            conn.execute("UPDATE jobs SET state = 'QUEUED' WHERE job_key = ?", (w.job["job_key"],))
        assert list(w.job_dir.iterdir()) == []
    elif shape == "ambiguous":
        first = intake(w, broker_db=ghost.db_path)                   # what the real `lane intake` did to ab_b1
        assert first["state"] == "AMBIGUOUS", first
        assert {r for _s, r in states(w).values()} == {"BROKER_CHILD_MISSING"}, states(w)
    else:
        assert shape == "admitted" and [p.name for p in w.job_dir.iterdir()] == ["batch_request.json"]
    return w, ghost.db_path


@pytest.mark.parametrize("shape", ["queued", "admitted", "ambiguous"])
def test_a_job_that_never_started_closes_not_sent_and_frees_the_shot_version(tmp_path, shape):
    import copy

    from film_pipeline.agentic import lane_jobs as LJ
    w, db = _never_started_world(tmp_path, shape)
    spec = _new_wave_spec(w)
    assert LJ.prepare_job(copy.deepcopy(spec), store=w.store)["code"] == "SHOT_VERSION_BUSY"
    out = intake(w, broker_db=db, reconcile_prepared=True)
    assert out["ok"] and out["state"] == "NOT_SENT", out
    assert set(states(w).values()) == {("NOT_SENT", LI.ADMITTED_NEVER_ACQUIRED)}
    assert LI.ADMITTED_NEVER_ACQUIRED in alarm_codes(w)
    assert w.film.joinpath("takes").exists() is False or take_files(w) == []
    assert w.child_row(0)["final"] == 0 and _lease_state(w) == "ACTIVE"      # the other (real) broker is untouched
    assert LJ.prepare_job(copy.deepcopy(spec), store=w.store)["code"] == "TAKE_IDENTITY_EXISTS"
    spec["slots"][0]["rebind_of"] = {"batch_id": w.job["job_dir"], "request_id": w.slot(0)["request_id"]}
    assert LJ.prepare_job(spec, store=w.store)["ok"]
    again = intake(w, broker_db=db, reconcile_prepared=True)          # decided: nothing to reconcile twice
    assert not again["ok"] or again["changed"] is False


@pytest.mark.parametrize("shape", ["queued", "admitted", "ambiguous"])
@pytest.mark.parametrize("what", ["lane_result", "clip", "dispatch_receipt", "job_log", "film_attempt", "broker_child"])
def test_a_job_with_any_footprint_is_never_closed_as_never_started(tmp_path, shape, what):
    w, db = _never_started_world(tmp_path, shape, n=1)
    if what == "lane_result":
        w.write_lane_result([w.lane_child(0, "NOT_SENT_PROVEN")], simulate=False)
    elif what == "clip":
        w.write_clip(0)
    elif what == "dispatch_receipt":
        _dispatch_receipt(w)
    elif what == "job_log":
        (w.job_dir / "lane.log").write_text("started", encoding="utf-8")
    elif what == "film_attempt":
        w.write_ledger([w.attempt(0, "PENDING_SEND")])
    else:
        db = w.broker.db_path                                         # the broker does hold this job's child
    out = intake(w, broker_db=db, reconcile_prepared=True)
    assert LI.ADMITTED_NEVER_ACQUIRED not in {r for _s, r in states(w).values()}
    assert all(st != "NOT_SENT" for st, _r in states(w).values())
    assert not (out["ok"] and out.get("state") == "NOT_SENT"), out
    if shape in ("queued", "ambiguous"):
        assert not out["ok"] and out["code"] == "RECONCILE_REFUSED" and "never started" in out["reason"], out


def test_a_reconcile_of_a_live_active_lease_without_children_is_refused(tmp_path):
    w, db = _never_started_world(tmp_path, "admitted", n=1)
    import sqlite3
    with sqlite3.connect(db) as conn:                                 # an ACTIVE lease row with no child: not provably idle
        conn.execute("INSERT INTO leases (lease_key, film_id, generation_id, account_id, leased_at, state) "
                     "VALUES (?, 'f1', 'g', 'acc_1', 0, 'ACTIVE')", (w.lease_key,))
    out = intake(w, broker_db=db, reconcile_prepared=True)
    assert not (out["ok"] and out.get("state") == "NOT_SENT"), out
    assert {s for s, _r in states(w).values()} == {"PENDING"}


def test_a_normal_intake_never_closes_a_never_started_job(tmp_path):
    w, db = _never_started_world(tmp_path, "admitted", n=1)
    out = intake(w, broker_db=db)
    assert out["state"] != "NOT_SENT" and LI.ADMITTED_NEVER_ACQUIRED not in {r for _s, r in states(w).values()}


# ---- Codex round 1: the never-started close is fenced in the broker; the inline settle needs the whole batch ------------
def _never_started_reconciled(tmp_path, shape="admitted", n=2):
    w, db = _never_started_world(tmp_path, shape, n=n)
    out = intake(w, broker_db=db, reconcile_prepared=True)
    assert out["ok"] and out["state"] == "NOT_SENT", out
    return w, db


@pytest.mark.parametrize("shape", ["queued", "admitted", "ambiguous"])
def test_a_never_started_close_is_fenced_in_the_broker_so_a_later_acquire_and_check_are_refused(tmp_path, shape):
    import sqlite3

    from film_pipeline.agentic.broker import Broker
    w, db = _never_started_reconciled(tmp_path, shape)
    with sqlite3.connect(db) as conn:
        rows = conn.execute("SELECT child_key, phase, outcome, final FROM lease_children WHERE lease_key = ? "
                            "ORDER BY id", (w.lease_key,)).fetchall()
        lease = conn.execute("SELECT state FROM leases WHERE lease_key = ?", (w.lease_key,)).fetchone()
        audit = conn.execute("SELECT COUNT(*) FROM child_audit WHERE action = 'SETTLE_NEVER_STARTED'").fetchone()[0]
    assert rows == [(w.slot(i)["child_key"], "DONE", "NOT_SENT", 1) for i in range(2)], rows
    assert lease == ("RELEASED",) and audit == 2
    # the lane (or a retry) tries the same job's children again: acquire is refused, nothing sendable
    from film_pipeline.production import leases as L
    from s2_lite_support import AdmitRequest, Child
    kids = [Child(w.slot(i)["child_key"], 1.0, take_id=f"t_new{i}", shot_key=f"S{i}:v9") for i in range(2)]
    acq = Broker(db).admit(AdmitRequest(
        lease_key=w.lease_key, children=kids, unit="muse_requests", provider="muse", film_id=w.job["film_id"],
        film_key=L.film_scope(w.job["film_id"], Path(w.job["film_root"])), account_id="acc_1", epoch=1, holder="lane"))
    assert not acq["ok"] and acq["code"] == "CHILD_FENCED", acq
    try:   # no live lease under the key: the pre-Enter check cannot be granted
        go = Broker(db).before_enter(w.lease_key, lease_token="x" * 32, child_key=w.slot(0)["child_key"])
        assert not go["go"], go
    except (ValueError, KeyError):
        pass
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM lease_children WHERE phase != 'DONE'").fetchone()[0] == 0


def test_a_never_started_close_is_refused_when_the_broker_gained_a_child_before_the_fence(tmp_path):
    from film_pipeline.agentic import broker_api
    w, db = _never_started_world(tmp_path, "admitted", n=1)
    kids = [{"child_key": w.slot(0)["child_key"], "take_id": "", "shot_key": "shot_01:v1"}]
    first = broker_api.settle_never_started(w.lease_key, kids, "test evidence", film_id=w.job["film_id"],
                                            film_root=w.job["film_root"], db=db)
    assert first["ok"] and first["changed"] is True, first
    again = broker_api.settle_never_started(w.lease_key, kids, "test evidence", film_id=w.job["film_id"],
                                            film_root=w.job["film_root"], db=db)
    assert again["ok"] and again["changed"] is False, again                      # an exact replay is idempotent
    other = broker_api.settle_never_started(w.lease_key, [{**kids[0], "child_key": "other"}], "test evidence",
                                            film_id=w.job["film_id"], film_root=w.job["film_root"], db=db)
    assert not other["ok"] and other["code"] == "CHILD_EXISTS", other


def test_a_never_started_close_is_refused_when_a_live_lease_appears_in_the_broker(tmp_path):
    from film_pipeline.agentic import broker_api
    w, db = _never_started_world(tmp_path, "admitted", n=1)
    import sqlite3
    with sqlite3.connect(db) as conn:
        conn.execute("INSERT INTO leases (lease_key, film_id, generation_id, account_id, leased_at, state) "
                     "VALUES (?, 'f1', 'g', 'acc_1', 0, 'ACTIVE')", (w.lease_key,))
    out = broker_api.settle_never_started(w.lease_key, [{"child_key": "c"}], "test evidence",
                                          film_id=w.job["film_id"], film_root=w.job["film_root"], db=db)
    assert not out["ok"] and out["code"] == "LEASE_LIVE", out


def test_prepare_job_refuses_a_job_that_is_no_longer_open(tmp_path):
    import copy

    from film_pipeline.agentic import lane_jobs as LJ
    w, db = _never_started_reconciled(tmp_path, "admitted", n=1)
    spec = {"film_root": str(w.film), "muse_film": str(w.muse), "wave_id": "w1", "kind": "video", "account_id": "acc_1",
            "lease_key": w.lease_key, "epoch": 1, "muse_tag": "muse-v1.0-r15", "quality": "max",
            "slots": [{"slot_id": "shot_01", "child_key": "c1", "shot_id": "S1", "shot_version": 1, "take_index": 1,
                       "input_digest": w.slot(0)["input_digest"], "prompt_text": "prompt 1",
                       "inputs": [{"role": "first_frame", "path": str(w.tmp / "first_frame.png")}]}]}
    out = LJ.prepare_job(copy.deepcopy(spec), store=w.store)
    assert not out["ok"] and out["code"] == "JOB_NOT_OPEN", out


def test_the_inline_not_sent_settle_waits_for_the_whole_batch(tmp_path):
    """One child lane-proven unsent, its sibling has a clip on disk (possibly sent): nothing is settled in the broker."""
    w = _quota_world(tmp_path, n=2)
    w.write_clip(1)
    out = intake(w)
    assert out["state"] == "AMBIGUOUS", out
    assert all(w.child_row(i)["final"] == 0 and w.child_row(i)["phase"] == "PREPARING" for i in (0, 1))
    assert _audit_rows(w, "SETTLE_NOT_SENT") == [] and _lease_state(w) == "ACTIVE"
    assert states(w)["shot_01"] == ("AMBIGUOUS", "LANE_NOT_SENT_NOT_SETTLED"), states(w)   # tentative NOT_SENT demoted
    assert states(w)["shot_02"][0] == "AMBIGUOUS"


def test_the_inline_not_sent_settle_still_settles_a_wholly_proven_batch(tmp_path):
    w = _quota_world(tmp_path, n=2)
    out = intake(w)
    assert out["state"] == "NOT_SENT", out
    assert all(w.child_row(i)["final"] == 1 for i in (0, 1)) and _lease_state(w) == "RELEASED"
    assert len(_audit_rows(w, "SETTLE_NOT_SENT")) == 2


def test_a_reconcile_that_fails_half_way_reports_what_it_settled_and_a_rerun_finishes(tmp_path, monkeypatch):
    from film_pipeline.agentic import broker_api
    w = _held_quota_world(tmp_path, n=2)
    real, calls = broker_api.settle_not_sent, []

    def flaky(child_key, evidence, **kw):
        calls.append(child_key)
        if len(calls) == 2:
            return {"ok": False, "code": "CHILD_PAST_ENTER", "reason": "moved on"}
        return real(child_key, evidence, **kw)

    monkeypatch.setattr(broker_api, "settle_not_sent", flaky)
    out = intake(w, reconcile_prepared=True)
    assert not out["ok"] and out["code"] == "RECONCILE_REFUSED", out
    assert out["changed"] is True and out["settled_not_sent"] == ["shot_01"], out       # honest: one child is committed
    assert "ALREADY settled" in out["reason"] and "re-run" in out["reason"], out
    assert w.child_row(0)["final"] == 1 and w.child_row(1)["final"] == 0 and _lease_state(w) == "ACTIVE"
    assert {s for s, _r in states(w).values()} == {"AMBIGUOUS"}                         # the job write did not happen
    monkeypatch.setattr(broker_api, "settle_not_sent", real)
    again = intake(w, reconcile_prepared=True)                                           # idempotent re-run
    assert again["ok"] and again["state"] == "NOT_SENT", again
    assert all(w.child_row(i)["final"] == 1 for i in (0, 1)) and _lease_state(w) == "RELEASED"


# ---- Codex round 2: exact keys, a crash between the two stores, an all-or-nothing inline settle, honest failed commits -----
def _fence_only(w, db, *, n=None):
    """The broker half of ``--reconcile-prepared`` on a never-started job: the fence is committed, the job store untouched
    (the process died between the two)."""
    from film_pipeline.agentic import broker_api
    kids = w.store.children(w.job["job_key"])
    out = broker_api.settle_never_started(
        w.lease_key, [{"child_key": k["child_key"], "take_id": "", "shot_key": f"{k['shot_id']}:v{k['shot_version']}"}
                      for k in kids], "test: fence only", film_id=w.job["film_id"], film_root=w.job["film_root"], db=db)
    assert out["ok"] and out["changed"] is True, out
    assert w.store.find_job(w.job["job_key"])["state"] == "ADMITTED"
    return out


def test_a_key_with_surrounding_whitespace_is_refused_everywhere_never_trimmed(tmp_path):
    import copy
    import sqlite3

    from film_pipeline.agentic import broker_api, lane_jobs as LJ
    from film_pipeline.agentic.broker import Broker
    from film_pipeline.production import leases as L
    from s2_lite_support import AdmitRequest, Child
    w, db = _never_started_world(tmp_path, "admitted", n=1)
    spec = _new_wave_spec(w)
    spec["slots"][0]["child_key"] = " c_new "
    out = LJ.prepare_job(copy.deepcopy(spec), store=w.store)
    assert not out["ok"] and out["code"] == "SPEC_INVALID" and "whitespace" in out["reason"], out
    spec = _new_wave_spec(w)
    spec["lease_key"] = w.lease_key + " "
    out = LJ.prepare_job(copy.deepcopy(spec), store=w.store)
    assert not out["ok"] and out["code"] == "SPEC_INVALID" and "whitespace" in out["reason"], out
    key, film_key = w.slot(0)["child_key"], L.film_scope(w.job["film_id"], Path(w.job["film_root"]))
    out = broker_api.settle_never_started(w.lease_key, [{"child_key": f" {key} ", "shot_key": "S1:v1"}], "test evidence",
                                          film_id=w.job["film_id"], film_root=w.job["film_root"], db=db)
    assert not out["ok"] and "whitespace" in out["reason"], out
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM lease_children").fetchone()[0] == 0     # nothing was written
    _fence_only(w, db)
    b = Broker(db)
    for padded in (f" {key} ", f"{key}\n", f"\t{key}"):   # the real key is fenced; a padded one is not a way round it
        acq = b.admit(AdmitRequest(lease_key="L_other", children=[Child(padded, 1.0, take_id="t_x", shot_key="Sx:v9")],
                                   unit="muse_requests", provider="muse", film_id=w.job["film_id"], film_key=film_key,
                                   account_id="acc_1", epoch=1, holder="lane"))
        assert not acq["ok"] and acq["code"] == "BATCH_INVALID" and "whitespace" in acq["reason"], acq
    real = b.admit(AdmitRequest(lease_key="L_other", children=[Child(key, 1.0, take_id="t_x", shot_key="Sx:v9")],
                                unit="muse_requests", provider="muse", film_id=w.job["film_id"], film_key=film_key,
                                account_id="acc_1", epoch=1, holder="lane"))
    assert not real["ok"] and real["code"] == "CHILD_FENCED", real
    with pytest.raises(ValueError):
        b.before_enter(w.lease_key, lease_token="x" * 32, child_key=f" {key} ")
    with pytest.raises(ValueError):
        b.settle_not_sent(f" {key} ", evidence="test evidence")


def test_a_fence_committed_before_a_crash_closes_the_job_not_sent_on_a_normal_intake(tmp_path):
    w, db = _never_started_world(tmp_path, "admitted", n=2)
    _fence_only(w, db)                                               # the broker committed, the job store never closed
    out = intake(w, broker_db=db)                                    # the NEXT intake is a normal one
    assert out["ok"] and out["state"] == "NOT_SENT", out
    assert set(states(w).values()) == {("NOT_SENT", LI.ADMITTED_NEVER_ACQUIRED)}, states(w)
    assert LI.ADMITTED_NEVER_ACQUIRED in alarm_codes(w) and "LEDGER_UNREADABLE_NOT_SENT" not in alarm_codes(w)
    again = intake(w, broker_db=db, reconcile_prepared=True)         # either order afterwards: decided, nothing to redo
    assert not again["ok"] or again["changed"] is False, again


def test_a_fence_committed_before_a_crash_closes_the_job_not_sent_on_the_reconcile_too(tmp_path):
    w, db = _never_started_world(tmp_path, "admitted", n=2)
    _fence_only(w, db)
    out = intake(w, broker_db=db, reconcile_prepared=True)
    assert out["ok"] and out["state"] == "NOT_SENT", out
    assert set(states(w).values()) == {("NOT_SENT", LI.ADMITTED_NEVER_ACQUIRED)}, states(w)
    again = intake(w, broker_db=db)                                  # the reverse order: reconcile, then a normal intake
    assert again["ok"] and again["changed"] is False and again["state"] == "NOT_SENT", again


def test_a_job_with_a_lane_footprint_is_not_closed_by_a_lookalike_fence(tmp_path):
    """A fence in the broker never overrides evidence of a run: a clip on disk keeps the normal (held) path."""
    w, db = _never_started_world(tmp_path, "admitted", n=1)
    _fence_only(w, db)
    w.write_clip(0)
    out = intake(w, broker_db=db)
    assert LI.ADMITTED_NEVER_ACQUIRED not in {r for _s, r in states(w).values()}, (out, states(w))


def test_the_inline_settle_stops_at_the_first_refusal_and_holds_the_rest(tmp_path, monkeypatch):
    from film_pipeline.agentic import broker_api
    w = _quota_world(tmp_path, n=3)
    real, calls = broker_api.settle_not_sent, []

    def flaky(child_key, evidence, **kw):
        calls.append(child_key)
        if len(calls) == 1:
            return {"ok": False, "code": "ERROR", "reason": "database is locked"}
        return real(child_key, evidence, **kw)

    monkeypatch.setattr(broker_api, "settle_not_sent", flaky)
    out = intake(w)
    assert len(calls) == 1, calls                                    # the 2nd and 3rd children were never settled
    assert out["state"] == "AMBIGUOUS", out
    assert {s for s, _r in states(w).values()} == {"AMBIGUOUS"}, states(w)
    assert all(w.child_row(i)["final"] == 0 for i in range(3)) and _audit_rows(w, "SETTLE_NOT_SENT") == []
    assert _lease_state(w) == "ACTIVE"


@pytest.mark.parametrize("failure", ["refused", "timeout"])
def test_a_reconcile_whose_job_commit_fails_after_the_settles_reports_them_and_a_rerun_finishes(tmp_path, monkeypatch,
                                                                                               failure):
    w = _held_quota_world(tmp_path, n=2)
    real = LI._commit

    def boom(*a, **kw):
        if failure == "refused":
            raise LI.ReconcileRefused("the ledger moved")
        raise TimeoutError("film ledger lock busy")

    monkeypatch.setattr(LI, "_commit", boom)
    out = intake(w, reconcile_prepared=True)
    assert not out["ok"], out
    assert out["changed"] is True and out["settled_not_sent"] == ["shot_01", "shot_02"], out
    assert "ALREADY settled" in out["reason"] and "re-run" in out["reason"], out
    assert all(w.child_row(i)["final"] == 1 for i in (0, 1))        # the broker committed
    assert {s for s, _r in states(w).values()} == {"AMBIGUOUS"}      # the job store did not
    monkeypatch.setattr(LI, "_commit", real)
    again = intake(w, reconcile_prepared=True)
    assert again["ok"] and again["state"] == "NOT_SENT", again


# ---- Codex round 3: the fence belongs to one film; the normal intake reports its settles; padded keys in the API --------
def test_another_films_never_started_fence_is_not_this_jobs_proof(tmp_path):
    """Two films share a lease key and child keys (nothing makes them unique across films): film A's fence neither
    closes film B's job nor lets B's settle replay succeed, and B can still be acquired by nobody it was not fenced for."""
    import sqlite3

    from film_pipeline.agentic import broker_api
    wa, db = _never_started_world(tmp_path / "a", "admitted", n=2)
    wb = make_world(tmp_path / "b", n=2)
    assert wa.lease_key == wb.lease_key and wa.slot(0)["child_key"] == wb.slot(0)["child_key"]
    assert wa.job["film_root"] != wb.job["film_root"]
    _fence_only(wa, db)                                              # film A fenced L-w1 / c1, c2
    out = intake(wb, broker_db=db)                                   # film B's NORMAL intake: A's fence is not its proof
    assert LI.ADMITTED_NEVER_ACQUIRED not in {r for _s, r in states(wb).values()}, (out, states(wb))
    assert all(st != "NOT_SENT" for st, _r in states(wb).values()), states(wb)
    rec = intake(wb, broker_db=db, reconcile_prepared=True)          # nor does B's reconcile replay A's rows
    assert not (rec["ok"] and rec.get("state") == "NOT_SENT"), rec
    kids = [{"child_key": wb.slot(i)["child_key"], "take_id": "", "shot_key": f"S{i + 1}:v1"} for i in range(2)]
    direct = broker_api.settle_never_started(wb.lease_key, kids, "test evidence", film_id=wb.job["film_id"],
                                             film_root=wb.job["film_root"], db=db)
    assert not direct["ok"] and direct["code"] == "CHILD_EXISTS", direct
    with sqlite3.connect(db) as conn:                                # still only film A's two rows
        assert conn.execute("SELECT COUNT(*) FROM lease_children").fetchone()[0] == 2


def test_a_normal_intake_that_loses_the_job_commit_after_its_settles_reports_them(tmp_path, monkeypatch):
    w = _quota_world(tmp_path, n=2)
    monkeypatch.setattr(LI, "_commit", lambda *a, **kw: (_ for _ in ()).throw(TimeoutError("film ledger lock busy")))
    out = intake(w)
    assert not out["ok"], out
    assert out["changed"] is True and out["settled_not_sent"] == ["shot_01", "shot_02"], out
    assert "ALREADY settled" in out["reason"], out
    assert all(w.child_row(i)["final"] == 1 for i in (0, 1))
    monkeypatch.undo()
    again = intake(w)
    assert again["ok"] and again["state"] == "NOT_SENT", again


def test_the_api_settle_not_sent_refuses_a_padded_key(tmp_path):
    from film_pipeline.agentic import broker_api
    w = make_world(tmp_path, n=1)
    key = w.slot(0)["child_key"]
    for child, lease in ((f" {key} ", ""), (key, f" {w.lease_key} ")):
        out = broker_api.settle_not_sent(child, "test evidence", lease_key=lease, db=w.broker.db_path)
        assert not out["ok"] and "whitespace" in out["reason"], out
    assert w.child_row(0)["final"] == 0


def test_d29f_string_failed_shots_validates_slots_and_archives_before_reconcile(tmp_path, monkeypatch):
    # 1. Unknown, duplicate, non-str slot_id, or string+request_id duplicate failed_shots holds the whole job
    bad_cases = [
        ("unknown", ["UNKNOWN_SLOT"]),
        ("dup_str", ["shot_01", "shot_01"]),
        ("non_str_sid", [{"slot_id": 123}]),
        ("dup_req", None),  # built dynamically with s0["request_id"]
    ]
    for label, bad_failed in bad_cases:
        w = make_world(tmp_path / f"bad_{label}", n=1)
        w.clean_run()
        s0 = w.slot(0)
        failed_list = [s0["slot_id"], {"request_id": s0["request_id"]}] if bad_failed is None else bad_failed
        (w.batch_dir() / "batch_receipt.json").write_text(json.dumps({
            "batch_id": w.job["job_dir"],
            "shots": [{"slot_id": s0["slot_id"], "request_id": s0["request_id"], "status": "ok"}],
            "failed_shots": failed_list,
        }), encoding="utf-8")
        intake(w)
        assert states(w)["shot_01"] == ("AMBIGUOUS", "BATCH_RECEIPT_MALFORMED"), (label, states(w))
        assert w.child_row(0)["final"] == 0 and take_files(w) == []

    # 2. A BATCH_RECEIPT_MALFORMED hold cannot clear if the original batch_receipt.json disappears or is replaced
    w2 = make_world(tmp_path / "reconcile_guard", n=1)
    w2.clean_run()
    br = w2.batch_dir() / "batch_receipt.json"
    br.write_text("{not-json", encoding="utf-8")
    intake(w2)
    assert states(w2)["shot_01"] == ("AMBIGUOUS", "BATCH_RECEIPT_MALFORMED")
    assert w2.child_row(0)["final"] == 0

    # Replace live receipt with valid JSON -> refused (bytes changed since original hold)
    s0 = w2.slot(0)
    br.write_text(json.dumps({
        "batch_id": w2.job["job_dir"],
        "shots": [{"slot_id": s0["slot_id"], "request_id": s0["request_id"], "status": "ok"}],
        "failed_shots": [],
    }), encoding="utf-8")
    r_rep = intake(w2, reconcile_request_held=True)
    assert not r_rep["ok"] and r_rep["code"] == "RECONCILE_NOT_APPLICABLE", r_rep
    assert states(w2)["shot_01"] == ("AMBIGUOUS", "BATCH_RECEIPT_MALFORMED")
    assert w2.child_row(0)["final"] == 0

    # Delete live receipt -> refused (live batch receipt missing)
    br.unlink()
    r_del = intake(w2, reconcile_request_held=True)
    assert not r_del["ok"] and r_del["code"] == "RECONCILE_NOT_APPLICABLE", r_del
    assert states(w2)["shot_01"] == ("AMBIGUOUS", "BATCH_RECEIPT_MALFORMED")
    assert w2.child_row(0)["final"] == 0

    # 3. End-to-end TOCTOU guard: a valid archived string failed_shots hold reconciles cleanly from staged copies
    # even if live batch_receipt.json is overwritten right after stage(); mutating live BEFORE stage() refuses.
    w3 = make_world(tmp_path / "reconcile_toctou", n=2)
    assert w3.check(0)["go"] and w3.check(1)["go"]
    a0 = w3.good_slot(0, "UNCONFIRMED")
    s0, s1 = w3.slot(0), w3.slot(1)
    w3.write_receipt(1, digest="", drop=("sha256",), status="failed")
    w3.write_ledger([a0, w3.attempt(1, "UNCONFIRMED")])
    w3.write_lane_result([w3.lane_child(0, "RESULT"), w3.lane_child(1, "FAILED_TERMINAL")], simulate=False)
    br3 = w3.batch_dir() / "batch_receipt.json"
    br3_bytes = json.dumps({
        "batch_id": w3.job["job_dir"],
        "shots": [{"slot_id": s0["slot_id"], "request_id": s0["request_id"], "status": "ok"}],
        "failed_shots": [s1["slot_id"]],
    }).encode("utf-8")
    br3.write_bytes(br3_bytes)
    # Hold under simulated older parser that rejected string failed_shots, archiving the exact bytes
    real_norm = LI._normalize_batch_group
    monkeypatch.setattr(LI, "_normalize_batch_group", lambda *a, **kw: None)
    hold = intake(w3)
    assert hold["state"] == "AMBIGUOUS" and all(r == "BATCH_RECEIPT_MALFORMED" for _s, r in states(w3).values())
    monkeypatch.setattr(LI, "_normalize_batch_group", real_norm)

    # Mutate live br3 AFTER stage() copies it: archive check + decide_child read staged copies in isolated staging dir!
    real_stage = LI.stage
    seen_stage_dirs: list[Path] = []
    def stage_then_mutate_live(job_dir, ev, stage_roots):
        seen_stage_dirs.extend(stage_roots)
        shas = real_stage(job_dir, ev, stage_roots)
        br3.write_text("{tampered-after-stage", encoding="utf-8")
        return shas
    monkeypatch.setattr(LI, "stage", stage_then_mutate_live)
    rec = intake(w3, reconcile_request_held=True)
    monkeypatch.setattr(LI, "stage", real_stage)
    assert rec["ok"] and rec["state"] == "REGISTERED", rec
    assert states(w3)[s0["slot_id"]][0] == "REGISTERED"
    assert states(w3)[s1["slot_id"]][0] == "FAILED_TERMINAL"
    assert w3.child_row(0)["final"] == 1 and w3.child_row(1)["final"] == 1
    assert seen_stage_dirs and all(d.name.startswith(w3.job["job_dir"] + ".") and not d.exists() for d in seen_stage_dirs)

    # 4. Malformed or unattributable batch receipt on a PREPARING child MUST hold, never settle NOT_SENT
    for lbl, br_doc in (
        ("dup_failed", {"shots": [], "failed_shots": ["shot_01", "shot_01"]}),
        ("null_id_shot", {"shots": [{"slot_id": None, "request_id": None, "status": "ok", "output_file": "x.mp4"}]}),
    ):
        w4 = make_world(tmp_path / f"prep_{lbl}", n=1)
        w4.write_ledger([])
        (w4.batch_dir() / "batch_receipt.json").write_text(json.dumps({
            "batch_id": w4.job["job_dir"], **br_doc,
        }), encoding="utf-8")
        out4 = intake(w4)
        assert out4["state"] == "AMBIGUOUS", (lbl, out4)
        assert states(w4)["shot_01"] == ("AMBIGUOUS", "CHILD_PREPARING_WITH_EVIDENCE"), (lbl, states(w4))
        assert w4.child_row(0)["final"] == 0 and w4.child_row(0)["outcome"] != "NOT_SENT"

    # 5. Per-slot receipt TOCTOU guard: fixing live slot receipt AFTER stage() cannot register from corrupt staged bytes
    w5 = make_world(tmp_path / "slot_receipt_toctou", n=1)
    w5.clean_run()
    sr5 = w5.batch_dir() / "shot_01_receipt.json"
    good_sr5 = sr5.read_bytes()
    sr5.write_text("{corrupt-at-stage", encoding="utf-8")
    def stage_then_fix_slot_receipt(job_dir, ev, stage_roots):
        shas = real_stage(job_dir, ev, stage_roots)
        sr5.write_bytes(good_sr5)
        return shas
    monkeypatch.setattr(LI, "stage", stage_then_fix_slot_receipt)
    out5 = intake(w5)
    monkeypatch.setattr(LI, "stage", real_stage)
    assert out5["state"] == "AMBIGUOUS", out5
    assert states(w5)["shot_01"] == ("AMBIGUOUS", "RECEIPT_MALFORMED"), states(w5)
    assert w5.child_row(0)["final"] == 0 and take_files(w5) == []

    # 6. Foreign-clip output_file TOCTOU: mutating output_file between discover() and stage() holds MAPPED_CLIP_DISAGREE
    w6 = make_world(tmp_path / "foreign_toctou", n=1)
    assert w6.check(0)["go"]
    s6 = w6.slot(0)
    fclip = w6.batch_dir() / "foreign_01.mp4"
    fclip.write_bytes(b"foreign-clip-bytes" * 16)
    fsha = LI.sha256_file(fclip)
    frec = w6.batch_dir() / "foreign_01_receipt.json"
    fdoc = {"batch_id": w6.job["job_dir"], "shot_id": s6["shot_id"], "slot_id": s6["slot_id"],
            "request_id": s6["request_id"], "sha256": fsha, "output_file": "foreign_01.mp4", "status": "ok"}
    frec.write_text(json.dumps(fdoc), encoding="utf-8")
    w6.write_ledger([w6.attempt(0, "UNCONFIRMED")])
    w6.write_lane_result([{**w6.lane_child(0, "RESULT"), "evidence": {"mapped_from": "foreign_01.mp4"}}], simulate=False)
    def stage_after_mutating_output_file(job_dir, ev, stage_roots):
        frec.write_text(json.dumps({**fdoc, "output_file": "different_02.mp4"}), encoding="utf-8")
        return real_stage(job_dir, ev, stage_roots)
    monkeypatch.setattr(LI, "stage", stage_after_mutating_output_file)
    out6 = intake(w6)
    monkeypatch.setattr(LI, "stage", real_stage)
    assert out6["state"] == "AMBIGUOUS" and states(w6)["shot_01"] == ("AMBIGUOUS", "MAPPED_CLIP_DISAGREE"), states(w6)
    assert take_files(w6) == []

    # 6b. Batch receipt contradicting output_file OR reassigning A's mapped clip to B holds BATCH_RECEIPT_CONTRADICTS_SLOT_RECEIPT
    for lbl6, mutate_fn in (
        ("other_file", lambda d, s_other: [{**d, "output_file": "wrong.mp4"}]),
        ("other_shot_id", lambda d, s_other: [{**d, "shot_id": s_other["shot_id"]}]),
        ("reassigned", lambda d, s_other: [{**d, "slot_id": s_other["slot_id"], "request_id": s_other["request_id"]}]),
        ("reassigned_case", lambda d, s_other: [{**d, "slot_id": s_other["slot_id"], "request_id": s_other["request_id"],
                                                 "output_file": "FOREIGN_01.MP4"}]),
    ):
        w6b = make_world(tmp_path / f"foreign_batch_{lbl6}", n=2)
        assert w6b.check(0)["go"] and w6b.check(1)["go"]
        s6a, s6b = w6b.slot(0), w6b.slot(1)
        fclip_b = w6b.batch_dir() / "foreign_01.mp4"
        fclip_b.write_bytes(b"foreign-clip-bytes" * 16)
        fsha_b = LI.sha256_file(fclip_b)
        fdoc_b = {"batch_id": w6b.job["job_dir"], "shot_id": s6a["shot_id"], "slot_id": s6a["slot_id"],
                  "request_id": s6a["request_id"], "sha256": fsha_b, "output_file": "foreign_01.mp4", "status": "ok"}
        (w6b.batch_dir() / "foreign_01_receipt.json").write_text(json.dumps(fdoc_b), encoding="utf-8")
        br6b = w6b.batch_dir() / "batch_receipt.json"
        br6b.write_text(json.dumps({"batch_id": w6b.job["job_dir"], "shots": [fdoc_b]}), encoding="utf-8")
        w6b.write_ledger([w6b.attempt(0, "UNCONFIRMED"), w6b.attempt(1, "UNCONFIRMED")])
        w6b.write_lane_result([
            {**w6b.lane_child(0, "RESULT"), "evidence": {"mapped_from": "foreign_01.mp4"}},
            w6b.lane_child(1, "AMBIGUOUS"),
        ], simulate=False)
        def stage_after_mutating_batch(job_dir, ev, stage_roots, _br=br6b, _w=w6b, _d=fdoc_b, _s2=s6b, _fn=mutate_fn):
            _br.write_text(json.dumps({"batch_id": _w.job["job_dir"], "shots": _fn(_d, _s2)}), encoding="utf-8")
            return real_stage(job_dir, ev, stage_roots)
        monkeypatch.setattr(LI, "stage", stage_after_mutating_batch)
        out6b = intake(w6b)
        monkeypatch.setattr(LI, "stage", real_stage)
        assert out6b["state"] == "AMBIGUOUS" and states(w6b)["shot_01"] == ("AMBIGUOUS", "BATCH_RECEIPT_CONTRADICTS_SLOT_RECEIPT"), (lbl6, states(w6b))
        assert take_files(w6b) == []

    # 6c. Two per-slot receipts claiming the same foreign clip with different casing are rejected as unmapped
    w6c = make_world(tmp_path / "foreign_case_dual_claimer", n=2)
    assert w6c.check(0)["go"] and w6c.check(1)["go"]
    s6c0, s6c1 = w6c.slot(0), w6c.slot(1)
    fclip_c = w6c.batch_dir() / "foreign_01.mp4"
    fclip_c.write_bytes(b"foreign-clip-bytes" * 16)
    fsha_c = LI.sha256_file(fclip_c)
    (w6c.batch_dir() / "foreign_01_receipt.json").write_text(json.dumps({
        "batch_id": w6c.job["job_dir"], "shot_id": s6c0["shot_id"], "slot_id": s6c0["slot_id"],
        "request_id": s6c0["request_id"], "sha256": fsha_c, "output_file": "foreign_01.mp4", "status": "ok",
    }), encoding="utf-8")
    (w6c.batch_dir() / "foreign_02_receipt.json").write_text(json.dumps({
        "batch_id": w6c.job["job_dir"], "shot_id": s6c1["shot_id"], "slot_id": s6c1["slot_id"],
        "request_id": s6c1["request_id"], "sha256": fsha_c, "output_file": "FOREIGN_01.MP4", "status": "ok",
    }), encoding="utf-8")
    w6c.write_ledger([w6c.attempt(0, "UNCONFIRMED"), w6c.attempt(1, "UNCONFIRMED")])
    w6c.write_lane_result([
        {**w6c.lane_child(0, "RESULT"), "evidence": {"mapped_from": "foreign_01.mp4"}},
        w6c.lane_child(1, "AMBIGUOUS"),
    ], simulate=False)
    out6c = intake(w6c)
    assert out6c["state"] == "AMBIGUOUS" and states(w6c)["shot_01"][0] == "AMBIGUOUS" and take_files(w6c) == []

    # 7. OSError during decide_child or _commit cleans up per-invocation staging directories (no disk leak)
    for label, target_attr in (("commit", "_commit"), ("decide", "decide_child")):
        w7 = make_world(tmp_path / f"oserror_cleanup_{label}", n=1)
        w7.clean_run()
        seen7: list[Path] = []
        def track_stage(job_dir, ev, stage_roots):
            seen7.extend(stage_roots)
            return real_stage(job_dir, ev, stage_roots)
        real_target = getattr(LI, target_attr)
        monkeypatch.setattr(LI, "stage", track_stage)
        monkeypatch.setattr(LI, target_attr, lambda *a, **kw: (_ for _ in ()).throw(OSError("io fail")))
        with pytest.raises(OSError, match="io fail"):
            intake(w7)
        monkeypatch.setattr(LI, target_attr, real_target)
        monkeypatch.setattr(LI, "stage", real_stage)
        assert seen7 and all(not d.exists() for d in seen7), (label, seen7)

