"""Backlog R1: ``Broker.settle_child`` / ``broker_api.settle`` with the audited ``RECONCILE_RESULT`` transition
(AFP lane intake registered an exact RESULT whose broker child never left PREPARING)."""
from __future__ import annotations

import sqlite3

import pytest

from film_pipeline.agentic import broker_api
from film_pipeline.agentic.broker import RECONCILE_ACTIONS
from s2_lite_support import make_world

EVIDENCE = "request_id=r1 sha256=" + "a" * 64 + " receipt=BATCHES_V2/b/shot_01_receipt.json"


def _audit(w, action="RECONCILE_RESULT"):
    with sqlite3.connect(w.broker.db_path) as conn:   # explicit columns: never the lease token
        return conn.execute("SELECT child_key, action, reason FROM child_audit WHERE lease_key = ? AND action = ?",
                            (w.lease_key, action)).fetchall()


def _lease_state(w):
    with sqlite3.connect(w.broker.db_path) as conn:
        return conn.execute("SELECT state FROM leases WHERE lease_key = ?", (w.lease_key,)).fetchone()[0]


def test_audited_reconcile_actions_are_exhaustive():
    assert RECONCILE_ACTIONS == ("RECONCILE_RESULT", "RECONCILE_LATE_RESULT", "RECONCILE_LATE_FAILED",
                                "RECONCILE_REQUEST_HELD", "RECONCILE_REQUEST_HELD_FAILED",
                                "RECONCILE_INELIGIBLE_SPENT", "RECONCILE_NO_RESULT", "RECONCILE_STALE",
                                "RECONCILE_NOT_DELIVERED", "RECONCILE_DECLARED_LOST")


def test_a_preparing_child_is_closed_as_spent_with_one_audit_row_in_the_same_transaction(tmp_path):
    w = make_world(tmp_path, n=2)
    assert w.child_row(0)["phase"] == "PREPARING"
    w.broker.settle_child(w.lease_key, spent=1.0, child_key=w.slot(0)["child_key"], audit_action="RECONCILE_RESULT",
                          evidence=EVIDENCE)
    row = w.child_row(0)
    assert row["final"] == 1 and row["outcome"] == "SETTLED" and float(row["spent"]) == 1.0
    assert w.child_row(1)["final"] == 0                               # the other child is untouched
    assert _audit(w) == [(w.slot(0)["child_key"], "RECONCILE_RESULT", EVIDENCE)]
    assert _lease_state(w) == "ACTIVE"                                 # one child still open
    w.broker.settle_child(w.lease_key, spent=1.0, child_key=w.slot(1)["child_key"], audit_action="RECONCILE_RESULT",
                          evidence=EVIDENCE)
    assert len(_audit(w)) == 2 and _lease_state(w) != "ACTIVE"


def test_a_plain_settle_still_writes_no_audit_row(tmp_path):
    w = make_world(tmp_path, n=1)
    w.broker.settle_child(w.lease_key, spent=1.0, child_key=w.slot(0)["child_key"])
    assert _audit(w) == [] and w.child_row(0)["final"] == 1


@pytest.mark.parametrize("action", ["SETTLE_NOT_SENT", "CHECK_GO", "reconcile_result", "FORCE_CLOSE"])
def test_an_unknown_audit_action_is_rejected_and_nothing_changes(tmp_path, action):
    w = make_world(tmp_path, n=1)
    with pytest.raises(ValueError):
        w.broker.settle_child(w.lease_key, spent=1.0, child_key=w.slot(0)["child_key"], audit_action=action,
                              evidence=EVIDENCE)
    assert w.child_row(0)["final"] == 0 and _audit(w, action) == []


@pytest.mark.parametrize("kw", [{"evidence": ""}, {"evidence": "   "}, {"child_key": None}])
def test_an_audit_action_needs_evidence_and_a_child_key(tmp_path, kw):
    w = make_world(tmp_path, n=1)
    args = {"child_key": w.slot(0)["child_key"], "evidence": EVIDENCE, **kw}
    with pytest.raises(ValueError):
        w.broker.settle_child(w.lease_key, spent=1.0, audit_action="RECONCILE_RESULT", **args)
    assert w.child_row(0)["final"] == 0 and _audit(w) == []


def test_the_api_passes_the_audit_through_and_reports_bad_input_as_a_refusal(tmp_path):
    w = make_world(tmp_path, n=1)
    bad = broker_api.settle(w.lease_key, spent=1.0, child_key=w.slot(0)["child_key"], audit_action="NOPE",
                            evidence=EVIDENCE, db=w.broker.db_path)
    assert not bad["ok"] and w.child_row(0)["final"] == 0
    ok = broker_api.settle(w.lease_key, spent=1.0, child_key=w.slot(0)["child_key"], audit_action="RECONCILE_RESULT",
                           evidence=EVIDENCE, db=w.broker.db_path)
    assert ok["ok"] and w.child_row(0)["final"] == 1 and len(_audit(w)) == 1
