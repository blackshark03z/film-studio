"""Round B step B6 (AFP/broker side): gaps found by `docs/muse/ROUND_B_TEST_COVERAGE.md` against the "Round B tests"
list of the lane contract (section 14). Real broker (SQLite) on scratch dirs; Muse's real `send_halt` in this process only
for the two-lanes scenario. No browser, no Muse send, no network; every path is under the test root (the isolation plugin
gives each test its own AFP_STATE_DIR, AFP_HALT_FILE and MUSE_HALT_FILE).
"""
from __future__ import annotations

import sqlite3

import pytest

from film_pipeline.agentic import broker_api as api
from film_pipeline.agentic.broker import AdmitRequest, Broker, Child
from film_pipeline.production import halt as H
from muse_studio.core import send_halt

NO_CAPS = {"machine_caps": {}, "provider_caps": {}}


def _batch(broker, key="B1", n=3, film="f"):
    """An account-less (HTTP provider) batch admission of ``n`` children, each its own shot version."""
    kids = [Child(f"{key}c{i}", 1.0, take_id=f"{key}t{i}", shot_key=f"{key}g{i}:v1") for i in range(n)]
    out = broker.admit(AdmitRequest(lease_key=key, children=kids, film_id=film, needs_account=False,
                                    provider="http-test", holder="h"))
    assert out["ok"], out
    return out["lease"]["lease_token"], [k.child_key for k in kids]


def _phases(db, keys):
    with sqlite3.connect(db) as conn:
        return [conn.execute("SELECT phase || ':' || outcome FROM lease_children WHERE child_key = ? ORDER BY id DESC",
                             (k,)).fetchone()[0] for k in keys]


def _flow_batch(tmp_path, n=2):
    """A Flow-style (account pinned) batch: the replacement-lane scenarios need an epoch."""
    broker = Broker(tmp_path / "pool.sqlite3", min_reserve_credits=0.0, cooldown_s=0.0, **NO_CAPS)
    broker.register_account("A", 1000.0, provider="flow", slots={"video": 6})
    kids = [Child(f"c{i}", 6.0, take_id=f"t{i}", shot_key=f"g{i}:v1") for i in range(n)]
    out = broker.admit(AdmitRequest(lease_key="L1", children=kids, film_id="f", provider="flow", account_id="A",
                                    holder="h"))
    assert out["ok"], out
    return broker, out["lease"], [k.child_key for k in kids]


# ---- Batch check -----------------------------------------------------------------------------------------------------
def test_batch_not_sent_proven_then_a_recheck_of_the_same_children_is_fenced(tmp_path):
    db = tmp_path / "pool.sqlite3"
    broker = Broker(db, **NO_CAPS)
    token, keys = _batch(broker)
    H.set_halt("stop", source="test")
    first = api.check_before_enter("B1", token, child_keys=keys, incarnation="inc-A", db=db)
    assert first["code"] == "NOT_SENT_PROVEN" and not first["possibly_sent"]
    assert _phases(db, keys) == ["DONE:NOT_SENT"] * 3
    H.clear_halt("human:owner", "reviewed")   # the stop is gone: the fence, not the halt, must refuse the re-check
    for ask in (keys, keys[:1], keys[1:]):
        again = api.check_before_enter("B1", token, child_keys=ask, incarnation="inc-A", db=db)
        assert not again["ok"] and again["code"] == "NOT_SENT_PROVEN" and again["cause"] == "ALREADY_NOT_SENT"
        assert not again["possibly_sent"]
    assert _phases(db, keys) == ["DONE:NOT_SENT"] * 3   # nothing moved to SUBMITTING
    fenced = broker.admit(AdmitRequest(lease_key="B2", children=[Child(keys[0], 1.0, take_id="x", shot_key="B1g0:v1")],
                                       film_id="f", needs_account=False, provider="http-test", holder="h"))
    assert fenced["code"] == "CHILD_FENCED"


def test_a_lost_batch_check_reply_is_possibly_sent_and_every_child_stays_unresolved(tmp_path):
    """The first reply is lost, the caller asks again: ALREADY_SUBMITTING, never NOT_SENT. No Owner-side settlement may
    clear the children, and they keep blocking their shot versions and the allocator release."""
    db = tmp_path / "pool.sqlite3"
    broker = Broker(db, **NO_CAPS)
    token, keys = _batch(broker)
    assert api.check_before_enter("B1", token, child_keys=keys, incarnation="inc-A", db=db)["ok"]   # reply lost here
    again = api.check_before_enter("B1", token, child_keys=keys, incarnation="inc-A", db=db)
    assert again["code"] == "ALREADY_SUBMITTING" and again["possibly_sent"] and not again.get("ok")
    assert _phases(db, keys) == ["SUBMITTING:"] * 3
    for key in keys:
        refused = api.settle_not_sent(key, "the reply was lost, I think nothing was sent", db=db)
        assert refused["code"] == "CHILD_PAST_ENTER" and refused["possibly_sent"]
    assert _phases(db, keys) == ["SUBMITTING:"] * 3
    blocked = broker.admit(AdmitRequest(lease_key="B2", children=[Child("n0", 1.0, take_id="n0", shot_key="B1g0:v1")],
                                        film_id="f", needs_account=False, provider="http-test", holder="h"))
    assert blocked["code"] == "SHOT_VERSION_UNRESOLVED"
    H.owner_path().unlink()   # a fresh machine, claimed by this database
    assert api.allocator_claim(db=db)["ok"]
    assert api.allocator_release(db=db)["code"] == "OWNER_BUSY"   # an unresolved child holds the claim


# ---- Settlement race (proof 3), batch form ------------------------------------------------------------------------------
def test_a_settlement_that_commits_first_refuses_the_whole_batch_check_and_nothing_enters(tmp_path):
    db = tmp_path / "pool.sqlite3"
    broker = Broker(db, **NO_CAPS)
    token, keys = _batch(broker)
    assert api.settle_not_sent(keys[1], "the lane died before the page loaded", db=db)["ok"]   # reconcile commits first
    check = api.check_before_enter("B1", token, child_keys=keys, incarnation="inc-A", db=db)   # the lane resumes
    assert not check["ok"] and check["code"] == "NOT_SENT_PROVEN" and not check["possibly_sent"]
    assert "SUBMITTING:" not in _phases(db, keys), "all-or-nothing: no child of the refused batch may reach SUBMITTING"


def test_a_batch_check_that_commits_first_refuses_every_settlement_and_the_children_stay_unresolved(tmp_path):
    db = tmp_path / "pool.sqlite3"
    broker = Broker(db, **NO_CAPS)
    token, keys = _batch(broker)
    assert api.check_before_enter("B1", token, child_keys=keys, incarnation="inc-A", db=db)["ok"]
    for key in keys:
        out = api.settle_not_sent(key, "reconcile thinks it was not sent", db=db)
        assert out["code"] == "CHILD_PAST_ENTER" and out["possibly_sent"]
    assert _phases(db, keys) == ["SUBMITTING:"] * 3


# ---- Incarnation -------------------------------------------------------------------------------------------------------
def test_a_replacement_lane_cannot_claim_enter_not_issued_and_the_children_stay_unresolved(tmp_path):
    """The original lane (inc-A) passed the batch check and crashed. A replacement lane (inc-B) holding the same lease
    token neither re-checks nor marks NOT_SENT: the children stay possibly sent until the Owner reconciles them."""
    broker, lease, keys = _flow_batch(tmp_path)
    db, token = broker.db_path, lease["lease_token"]
    assert api.check_before_enter("L1", token, child_keys=keys, incarnation="inc-A", db=db)["ok"]   # original, then dies
    recheck = api.check_before_enter("L1", token, child_keys=keys, incarnation="inc-B", db=db)
    assert recheck["code"] == "ALREADY_SUBMITTING" and recheck["possibly_sent"]
    for key in keys:
        mark = api.mark("L1", token, key, "NOT_SENT", reason="ENTER_NOT_ISSUED", incarnation="inc-B",
                        epoch=lease["epoch"], db=db)
        assert not mark["ok"] and mark["code"] == "ENTER_NOT_ISSUED_REFUSED" and mark["possibly_sent"]
    with sqlite3.connect(db) as conn:
        rows = conn.execute("SELECT phase, final, outcome FROM lease_children ORDER BY child_key").fetchall()
    assert rows == [("SUBMITTING", 0, "AMBIGUOUS")] * 2   # the refused claim parks them AMBIGUOUS, never final
    assert api.settle_not_sent(keys[0], "replacement lane never reached the page", db=db)["code"] == "CHILD_PAST_ENTER"


def test_the_original_lane_with_the_matching_incarnation_still_claims_enter_not_issued(tmp_path):
    """Control for the replacement-lane test: the same marks from the live original incarnation are accepted."""
    broker, lease, keys = _flow_batch(tmp_path)
    db, token = broker.db_path, lease["lease_token"]
    assert api.check_before_enter("L1", token, child_keys=keys, incarnation="inc-A", db=db)["ok"]
    for key in keys:
        out = api.mark("L1", token, key, "NOT_SENT", reason="ENTER_NOT_ISSUED", incarnation="inc-A",
                       epoch=lease["epoch"], db=db)
        assert out["ok"] and out["outcome"] == "NOT_SENT"
    assert _phases(db, keys) == ["DONE:NOT_SENT"] * 2


# ---- Halt: two lanes, A latches the marker, B takes the lock between A's retries -----------------------------------------------
@pytest.fixture
def muse_lane_a():
    send_halt._reset_memory()
    send_halt.set_lane_id("LANE_B6A")
    yield
    send_halt.set_lane_id(None)
    send_halt._reset_memory()


def test_a_lane_that_latched_a_marker_and_another_taking_the_lock_between_retries_still_refuse_every_check(
        tmp_path, monkeypatch, muse_lane_a):
    monkeypatch.setenv("MUSE_HALT_LOCK_TIMEOUT_S", "0.2")
    db = tmp_path / "pool.sqlite3"
    broker = Broker(db, **NO_CAPS)
    token, keys = _batch(broker, "B1", n=2)
    info = send_halt.halt_info(RuntimeError("BLOCKED: captcha"), "acc_b6", "BA")
    with api.halt_file_lock(timeout_s=5.0):   # some other holder has the machine halt-file lock
        assert send_halt.publish_halt(info) == "HALT_PUBLICATION_PENDING"   # A times out and latches its marker
        assert len(list(H.pending_dir().glob("LANE_B6A-*.json"))) == 1 and not send_halt.halt_path().exists()
        assert send_halt.finish_publication(window_s=0.3) == "HALT_PUBLICATION_PENDING"   # A's first retry fails
    with api.halt_file_lock(timeout_s=5.0):   # B takes the lock between A's retries and decides while holding it
        assert send_halt.send_stop()["signal"] == "MEMORY"   # A itself sends nothing more
    check = api.check_before_enter("B1", token, child_keys=keys, incarnation="inc-B", db=db)   # B's check
    assert not check["ok"] and check["code"] == "NOT_SENT_PROVEN" and check["cause"] == "HALT_PENDING"
    assert "SUBMITTING:" not in _phases(db, keys)   # zero sends
    send_halt._reset_memory()   # a standalone Muse gate in another process sees only the marker
    stop = send_halt.send_stop()
    assert stop is not None and stop["signal"] == "halt_pending"
    assert broker.admit(AdmitRequest(lease_key="B9", children=[Child("c9", 1.0, take_id="t9", shot_key="g9:v1")],
                                     film_id="f", needs_account=False, provider="http-test", holder="h"))["code"] \
        == "HALT_PENDING"


# ---- B7a: supervisor stop-all relies on the AFP halt refusing every new lane -----------------------------------------
def test_with_the_afp_halt_set_a_new_lane_is_refused_at_admission_and_at_the_check(tmp_path):
    """Contract s11: intake sets the AFP halt (HALT_PENDING_UNWRITTEN) before the stop-all, so a new lane start is
    refused at broker admission and a lane that already holds a lease is refused at the pre-Enter check."""
    db = tmp_path / "pool.sqlite3"
    broker = Broker(db, **NO_CAPS)
    token, keys = _batch(broker, "R0", n=1)
    H.set_halt("Muse lane on acc stopped: lane_result halt_publication HALT_PENDING_UNWRITTEN", source="lane-intake:muse")
    refused = broker.admit(AdmitRequest(lease_key="R1", children=[Child("r1", 1.0, take_id="t1", shot_key="g1:v1")],
                                        film_id="f", needs_account=False, provider="http-test", holder="h"))
    assert not refused["ok"] and refused["code"] == "PRODUCTION_HALT"
    check = api.check_before_enter("R0", token, keys[0], db=db)
    assert check["code"] == "NOT_SENT_PROVEN" and check["cause"] == "PRODUCTION_HALT" and not check["possibly_sent"]
