"""D29d: a verified-clip slot receipt written WITHOUT a slot_id key (the in-chat agent left it out; the video-lane prompt did
not list the receipt fields) held the job AMBIGUOUS / RECEIPT_IDENTITY_MISMATCH:slot_id. ``_receipt_problem`` now
attributes such a receipt by its exact request_id + batch_id + shot_id, and ``intake --reconcile-request-held`` re-opens a
job held for that reason. Fixtures only (tmp dirs and databases): no real job state, broker or provider."""
from __future__ import annotations

import json

import pytest

from film_pipeline.agentic import broker as B
from film_pipeline.agentic import lane_intake as LI
from film_pipeline.agentic.lane_intake import _receipt_problem
from test_request_held_reconcile import _audit_rows, _frozen, _lease_state
from test_s2_lite_intake import intake, states, take_files, attempt_of
from s2_lite_support import make_world

SLOT = {"slot_id": "shot_01", "shot_id": "S1", "request_id": "req-1"}
REQUEST = {"batch_id": "b1"}
GOOD = {"batch_id": "b1", "slot_id": "shot_01", "shot_id": "S1", "request_id": "req-1"}
MISMATCH = "RECEIPT_IDENTITY_MISMATCH:slot_id"


def _problem(**over):
    rec = {**GOOD, **over}
    for k in [k for k, v in over.items() if v == "__drop__"]:
        rec.pop(k)
    return _receipt_problem(rec, SLOT, REQUEST)


# ---- 1. _receipt_problem ---------------------------------------------------------------------------------------------

def test_a_receipt_with_every_identity_field_passes():
    assert _problem() == ""


def test_an_absent_slot_id_passes_when_request_batch_and_shot_are_exact():
    assert _problem(slot_id="__drop__") == ""


def test_an_explicit_none_slot_id_passes_like_an_absent_one():
    assert _problem(slot_id=None) == ""


def test_a_present_but_different_slot_id_still_mismatches():
    assert _problem(slot_id="shot_99") == MISMATCH
    assert _problem(slot_id="") == MISMATCH   # present and empty is a value, not an absence


def test_an_absent_slot_id_needs_the_shot_id():
    assert _problem(slot_id="__drop__", shot_id="__drop__") == MISMATCH
    assert _problem(slot_id="__drop__", shot_id=None) == MISMATCH


def test_an_absent_slot_id_with_another_shot_id_is_refused():
    assert _problem(slot_id="__drop__", shot_id="S2") == MISMATCH


def test_an_absent_slot_id_does_not_loosen_the_request_or_batch_checks():
    assert _problem(slot_id="__drop__", request_id="other") == "RECEIPT_IDENTITY_MISMATCH:request_id"
    assert _problem(slot_id="__drop__", request_id="__drop__") == "RECEIPT_IDENTITY_MISMATCH:request_id"
    assert _problem(slot_id="__drop__", batch_id="other") == "RECEIPT_IDENTITY_MISMATCH:batch_id"


# ---- a plain intake -------------------------------------------------------------------------------------------------

def _lane_world(tmp_path, n=2, *, receipt_over=None, drop_after=False):
    """A finished lane: clips + receipts + ledger + lane_result. ``receipt_over(i)`` -> kwargs for ``write_receipt``."""
    w = make_world(tmp_path, n=n)
    assert w.check(*range(n))["go"]
    attempts = []
    for i in range(n):
        w.write_clip(i)
        w.write_receipt(i, **((receipt_over or (lambda _i: {}))(i)))
        attempts.append(w.attempt(i))
    w.write_ledger(attempts)
    w.write_lane_result([w.lane_child(i) for i in range(n)], simulate=False)
    return w


def test_a_plain_intake_registers_slot_id_less_receipts(tmp_path):
    w = _lane_world(tmp_path, receipt_over=lambda i: {"drop": ("slot_id",)})
    out = intake(w)
    assert out["state"] == "REGISTERED", out
    assert take_files(w) == ["S1_v1_t1.mp4", "S2_v1_t1.mp4"]


def test_a_plain_intake_still_holds_a_wrong_slot_id(tmp_path):
    w = _lane_world(tmp_path, receipt_over=lambda i: {"slot_id": "shot_99"})
    assert intake(w)["state"] == "AMBIGUOUS"
    assert {r for _s, r in states(w).values()} == {MISMATCH} and take_files(w) == []


def test_a_plain_intake_holds_a_slot_id_less_receipt_with_another_shot_id(tmp_path):
    w = _lane_world(tmp_path, n=1, receipt_over=lambda i: {"drop": ("slot_id",), "shot_id": "S9"})
    assert intake(w)["state"] == "AMBIGUOUS" and states(w)["shot_01"][1] == MISMATCH and take_files(w) == []


# ---- 2. the audited reconcile ---------------------------------------------------------------------------------------

def _identity_held_world(tmp_path, n=2):
    """The real 475a shape: the lane finished, the receipts carry no slot_id, and the OLD strict check held the job
    AMBIGUOUS / RECEIPT_IDENTITY_MISMATCH:slot_id (reproduced by patching ``_receipt_problem`` for the first intake only; the
    receipt files never change afterwards, as on the real job), and the broker children are held open."""
    w = _lane_world(tmp_path, n=n, receipt_over=lambda i: {"drop": ("slot_id",)})
    new_check = LI._receipt_problem

    def old_check(rec, slot, request, batch_entries=None):
        return MISMATCH if rec.get("slot_id") is None else new_check(rec, slot, request, batch_entries)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(LI, "_receipt_problem", old_check)
        first = intake(w)
    assert first["state"] == "AMBIGUOUS", first
    assert {r for _s, r in states(w).values()} == {MISMATCH}, states(w)
    for i in range(n):
        w.broker.hold_child(w.lease_key, lease_token=w.token, reason="LANE_RESULT_AWAITS_INTAKE",
                            child_key=w.slot(i)["child_key"])
    assert _lease_state(w) == B.UNCERTAIN
    return w


def _refused(w, **kw):
    before = _frozen(w)
    out = intake(w, **kw)
    assert not out["ok"] and out["changed"] is False, out
    assert _frozen(w) == before and take_files(w) == [] and _audit_rows(w) == []
    assert all(w.child_row(i)["final"] == 0 for i in range(len(w.slots)))
    return out


def test_a_normal_intake_does_not_reopen_the_identity_held_job(tmp_path):
    w = _identity_held_world(tmp_path)
    before = _frozen(w)
    assert intake(w)["state"] == "AMBIGUOUS" and _frozen(w) == before


def test_the_reconcile_registers_slot_id_less_receipts_and_releases_the_lease_with_an_audit(tmp_path):
    w = _identity_held_world(tmp_path)
    out = intake(w, reconcile_request_held=True)
    assert out["ok"] and out["state"] == "REGISTERED", out
    assert states(w) == {"shot_01": ("REGISTERED", "RESULT_EXACT_EVIDENCE_REQUEST_HELD"),
                         "shot_02": ("REGISTERED", "RESULT_EXACT_EVIDENCE_REQUEST_HELD")}
    assert take_files(w) == ["S1_v1_t1.mp4", "S2_v1_t1.mp4"]
    for i in (0, 1):
        assert attempt_of(w, i)["status"] == "RESOLVED"
        row = w.child_row(i)
        assert row["final"] == 1 and row["outcome"] == "SETTLED" and row["spent"] > 0
    assert _lease_state(w) == "RELEASED"
    rows = _audit_rows(w)
    assert [r[0] for r in rows] == [w.slot(0)["child_key"], w.slot(1)["child_key"]]
    assert all(a == "RECONCILE_REQUEST_HELD" for _c, a, _r in rows)
    assert MISMATCH in json.dumps(w.store.events(job_key=w.job["job_key"]), default=str)   # the original hold is kept


def test_the_reconcile_is_idempotent_after_it_settled(tmp_path):
    w = _identity_held_world(tmp_path)
    assert intake(w, reconcile_request_held=True)["ok"]
    rows, files = _audit_rows(w), take_files(w)
    again = intake(w, reconcile_request_held=True)
    assert not again["ok"] and again["code"] == "RECONCILE_NOT_APPLICABLE"
    assert _audit_rows(w) == rows and take_files(w) == files


def test_the_reconcile_refuses_everything_when_one_child_still_has_a_wrong_slot_id(tmp_path):
    w = _identity_held_world(tmp_path)
    w.write_receipt(1, slot_id="shot_99")   # child 2 still names another slot
    out = _refused(w, reconcile_request_held=True)
    assert {s for s, _r in states(w).values()} == {"AMBIGUOUS"}, out


def test_the_reconcile_refuses_everything_when_one_child_has_another_shot_id(tmp_path):
    w = _identity_held_world(tmp_path)
    w.write_receipt(0, drop=("slot_id",), shot_id="S9")
    _refused(w, reconcile_request_held=True)
    assert {s for s, _r in states(w).values()} == {"AMBIGUOUS"}


def test_the_reconcile_refuses_everything_when_one_slot_id_less_receipt_has_no_shot_id(tmp_path):
    w = _identity_held_world(tmp_path)
    w.write_receipt(1, drop=("slot_id", "shot_id"))
    _refused(w, reconcile_request_held=True)


def test_the_reconcile_refuses_a_job_held_for_another_receipt_mismatch(tmp_path):
    w = _identity_held_world(tmp_path)
    with w.store.transaction() as conn:
        conn.execute("UPDATE children SET reason = 'RECEIPT_IDENTITY_MISMATCH:request_id' WHERE slot_id = ?",
                     (w.slot(1)["slot_id"],))
    out = _refused(w, reconcile_request_held=True)
    assert out["code"] == "RECONCILE_NOT_APPLICABLE" and "RECEIPT_IDENTITY_MISMATCH:request_id" in out["reason"]


def test_the_reconcile_refuses_a_slot_id_held_child_that_already_has_a_take(tmp_path):
    w = _identity_held_world(tmp_path)
    with w.store.transaction() as conn:
        conn.execute("UPDATE children SET take_id = 'T-existing' WHERE slot_id = ?", (w.slot(0)["slot_id"],))
    assert _refused(w, reconcile_request_held=True)["code"] == "RECONCILE_NOT_APPLICABLE"


def test_a_mixed_job_held_for_both_reasons_is_re_opened_together(tmp_path):
    w = _identity_held_world(tmp_path)
    with w.store.transaction() as conn:   # one child carries the D29 reason, the other the D29d one
        conn.execute("UPDATE children SET reason = 'REQUEST_MODIFIED_OR_MISSING' WHERE slot_id = ?",
                     (w.slot(0)["slot_id"],))
    out = intake(w, reconcile_request_held=True)
    assert out["ok"] and out["state"] == "REGISTERED", out
    assert len(take_files(w)) == 2 and _lease_state(w) == "RELEASED"


def test_the_old_request_modified_reason_is_still_accepted_and_the_other_reasons_stay_refused(tmp_path):
    w = _identity_held_world(tmp_path)
    with w.store.transaction() as conn:
        conn.execute("UPDATE children SET reason = 'LANE_CUSTODY_AMBIGUOUS' WHERE slot_id = ?", (w.slot(1)["slot_id"],))
    out = _refused(w, reconcile_request_held=True)
    assert out["code"] == "RECONCILE_NOT_APPLICABLE" and "LANE_CUSTODY_AMBIGUOUS" in out["reason"]


def test_a_redesigned_shot_still_settles_as_spent_ineligible(tmp_path):
    """D29b still applies on the D29d path: an exact RESULT whose shot was re-designed after the send is never registered."""
    w = _identity_held_world(tmp_path, n=3)
    w.redesign(1)
    out = intake(w, reconcile_request_held=True)
    assert out["ok"], out
    st = states(w)
    assert st["shot_02"] == ("INELIGIBLE_SPENT", "INELIGIBLE_SPENT_DESIGN_CHANGED"), st
    assert st["shot_01"][0] == "REGISTERED" and st["shot_03"][0] == "REGISTERED"
    assert not any(f.startswith("S2_") for f in take_files(w)) and _lease_state(w) == "RELEASED"
    assert [r[0] for r in _audit_rows(w, "RECONCILE_INELIGIBLE_SPENT")] == [w.slot(1)["child_key"]]


@pytest.mark.parametrize("flag", ["reconcile_late_result", "reconcile_prepared", "reconcile_no_result"])
def test_the_other_reconcile_modes_do_not_reopen_an_identity_held_job(tmp_path, flag):
    w = _identity_held_world(tmp_path)
    before = _frozen(w)
    out = intake(w, **{flag: True})
    assert not out["ok"] and _frozen(w) == before and take_files(w) == []
