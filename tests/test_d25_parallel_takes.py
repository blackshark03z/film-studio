"""D25: several takes of ONE shot version made in one round on different accounts (explicit opt-in).

Default behaviour is unchanged (one unresolved send per film + shot version, in the broker, the job store and the film
ledger). A wave that opts in (``lane-design spec --parallel-take``) names its take in the broker shot key
(``<shot>:v<N>#t<take>``) and ends its child key with ``_par``; only two such takes with different take indexes pass.
Everything runs on scratch dirs / temporary databases: no real broker, no Muse, no send."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from film_pipeline.agentic import lane_jobs as LJ
from film_pipeline.agentic import lane_ledger as LL
from film_pipeline.agentic.broker import (AdmitRequest, Broker, Child, PARALLEL_TAKE_SUFFIX, is_parallel_take,
                                          shot_keys_conflict)
from muse_studio.core import lane_plan as lp
from s2_lite_support import make_world, sha

NO_CAPS = {"machine_caps": {}, "provider_caps": {}}


def on(account: str, key: str, take: str, shot: str, *, film: str = "f") -> AdmitRequest:
    return AdmitRequest(lease_key=key, children=[Child(take, 6.0, take_id=take, shot_key=shot)], film_id=film,
                        provider="flow", account_id=account, holder="h")


@pytest.fixture()
def broker(tmp_path: Path) -> Broker:
    b = Broker(tmp_path / "pool.sqlite3", min_reserve_credits=0.0, cooldown_s=0.0, **NO_CAPS)
    for acct in ("A", "B", "C"):
        b.register_account(acct, 1000.0, provider="flow")
    return b


# ---- the key rule ---------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("a, b, conflict", [
    ("S1:v1", "S1:v1", True),                 # the default: one unresolved send per shot version
    ("S1:v1", "S2:v1", False),
    ("S1:v1", "S1:v2", False),
    ("S1:v1#t1", "S1:v1#t2", False),          # two opted-in takes with different take ids
    ("S1:v1#t2", "S1:v1#t2", True),           # the same take twice
    ("S1:v1#t1", "S1:v1", True),              # an unqualified send conflicts with every take of its version
    ("S1:v1", "S1:v1#t1", True),
    ("S1:v1#t", "S1:v1#t2", True),            # an empty take counts as unqualified
    ("S1:v1#t1", "S2:v1#t2", False),
])
def test_shot_keys_conflict(a, b, conflict):
    assert shot_keys_conflict(a, b) is conflict and shot_keys_conflict(b, a) is conflict


def test_the_parallel_marker_is_the_child_key_suffix():
    assert PARALLEL_TAKE_SUFFIX == lp.PARALLEL_TAKE_SUFFIX == "_par"   # Muse cannot import film_pipeline: pinned here
    assert is_parallel_take("S1_v1_t2_par") and not is_parallel_take("S1_v1_t2") and not is_parallel_take("_par")
    assert not is_parallel_take(None) and not is_parallel_take(7)


# ---- broker admission -----------------------------------------------------------------------------------------------
def test_default_two_sends_of_one_shot_version_are_still_refused(broker):
    assert broker.admit(on("A", "L1", "t1", "S1:v1"))["ok"]
    refused = broker.admit(on("B", "L2", "t2", "S1:v1"))
    assert refused["code"] == "SHOT_VERSION_UNRESOLVED" and "L1" in refused["reason"]


def test_opted_in_takes_of_one_shot_version_run_side_by_side_on_different_accounts(broker):
    assert broker.admit(on("A", "L1", "S1_v1_t1_par", "S1:v1#t1"))["ok"]
    assert broker.admit(on("B", "L2", "S1_v1_t2_par", "S1:v1#t2"))["ok"]
    assert broker.admit(on("C", "L3", "S1_v1_t3_par", "S1:v1#t3"))["ok"]


def test_a_parallel_take_is_not_a_way_around_the_one_send_rule(broker):
    assert broker.admit(on("A", "L1", "S1_v1_t1_par", "S1:v1#t1"))["ok"]
    # the same take again (another take id, same qualifier) is refused: it is the same send
    assert broker.admit(on("B", "L2", "S1_v1_t1b_par", "S1:v1#t1"))["code"] == "SHOT_VERSION_UNRESOLVED"
    # a plain (non-opted-in) send of the shot version is refused while any parallel take is unresolved
    assert broker.admit(on("B", "L3", "S1_v1_t9", "S1:v1"))["code"] == "SHOT_VERSION_UNRESOLVED"
    # and a plain unresolved send blocks a parallel take
    assert broker.admit(on("B", "L4", "S2_v1_t1", "S2:v1"))["ok"]
    assert broker.admit(on("C", "L5", "S2_v1_t2_par", "S2:v1#t2"))["code"] == "SHOT_VERSION_UNRESOLVED"
    # the take identity rule is unchanged: a take id is used once
    assert broker.admit(on("C", "L6", "S1_v1_t1_par", "S1:v1#t7"))["code"] == "TAKE_REUSED"


def test_a_settled_parallel_take_frees_only_its_own_slot(broker):
    first = broker.admit(on("A", "L1", "S1_v1_t1_par", "S1:v1#t1"))
    assert first["ok"] and broker.admit(on("B", "L2", "S1_v1_t2_par", "S1:v1#t2"))["ok"]
    assert broker.admit(on("C", "L3", "S1_v1_t3b_par", "S1:v1#t2"))["code"] == "SHOT_VERSION_UNRESOLVED"
    broker.settle_child("L2", spent=6.0, child_key="S1_v1_t2_par")
    assert broker.admit(on("C", "L4", "S1_v1_t3_par", "S1:v1#t2"))["ok"]   # take 2 is settled: its slot is free
    assert broker.admit(on("C", "L5", "S1_v1_t5_par", "S1:v1#t1"))["code"] == "SHOT_VERSION_UNRESOLVED"   # take 1 is not


def test_two_takes_of_one_shot_version_never_share_a_batch_even_when_qualified(broker):
    req = AdmitRequest(lease_key="L1", film_id="f", provider="flow", account_id="A", holder="h", children=[
        Child("k1_par", 6.0, take_id="k1_par", shot_key="S1:v1#t1"),
        Child("k2_par", 6.0, take_id="k2_par", shot_key="S1:v1#t2")])
    out = broker.admit(req)
    assert out["code"] == "BATCH_INVALID" and "never in one batch" in out["reason"]


def test_a_migrated_unkeyed_lease_still_blocks_a_parallel_take(broker, tmp_path):
    import sqlite3
    assert broker.admit(on("A", "L1", "t1", "g1:v1"))["ok"]
    with sqlite3.connect(broker.db_path) as conn:   # a step-4 row: the identity is the lease's generation + version
        conn.execute("UPDATE lease_children SET shot_key = '' WHERE lease_key = 'L1'")
        conn.execute("UPDATE leases SET generation_id = 'g1', shot_version = 1 WHERE lease_key = 'L1'")
    assert broker.admit(on("B", "L2", "g1_v1_t2_par", "g1:v1#t2"))["code"] == "SHOT_VERSION_UNRESOLVED"


# ---- the job store --------------------------------------------------------------------------------------------------
def _spec(w, *, wave: str, child_key: str, take: int, account: str = "acc_1"):
    ff = w.tmp / "first_frame.png"
    return {"film_root": str(w.film), "muse_film": str(w.muse), "wave_id": wave, "kind": "video", "account_id": account,
            "lease_key": f"L-{wave}", "epoch": 1, "muse_tag": "muse-v1.0-r15",
            "slots": [{"slot_id": "shot_01", "child_key": child_key, "shot_id": "S1", "shot_version": 1,
                       "take_index": take, "input_digest": sha(b"x"), "prompt_text": "p",
                       "inputs": [{"role": "first_frame", "path": str(ff)}]}]}


def test_job_store_default_refuses_a_second_job_of_a_busy_shot_version(tmp_path):
    w = make_world(tmp_path, n=1)   # S1 v1 held by a PENDING non-parallel child
    out = LJ.prepare_job(_spec(w, wave="w9", child_key="S1_v1_t2", take=2, account="acc_2"), store=w.store)
    assert not out["ok"] and out["code"] == "SHOT_VERSION_BUSY"


def test_job_store_lets_opted_in_takes_with_different_take_indexes_coexist(tmp_path):
    w = make_world(tmp_path, n=1)
    with w.store.transaction() as conn:   # the world's first take is itself a parallel take 1
        conn.execute("UPDATE children SET child_key = 'S1_v1_t1_par' WHERE job_key = ?", (w.job["job_key"],))
    second = LJ.prepare_job(_spec(w, wave="w9", child_key="S1_v1_t2_par", take=2, account="acc_2"), store=w.store)
    assert second["ok"], second
    third = LJ.prepare_job(_spec(w, wave="w10", child_key="S1_v1_t3_par", take=3, account="acc_3"), store=w.store)
    assert third["ok"], third
    # the same take index is still the same identity: it needs a rebind, never a second send
    again = LJ.prepare_job(_spec(w, wave="w11", child_key="S1_v1_t2x_par", take=2, account="acc_4"), store=w.store)
    assert not again["ok"] and again["code"] in ("SHOT_VERSION_BUSY", "TAKE_IDENTITY_EXISTS")
    # a plain slot is still blocked by an unresolved parallel take
    plain = LJ.prepare_job(_spec(w, wave="w12", child_key="S1_v1_t9", take=9, account="acc_5"), store=w.store)
    assert not plain["ok"] and plain["code"] == "SHOT_VERSION_BUSY"


# ---- the film ledger ------------------------------------------------------------------------------------------------
def _ledger_slot(batch: str, child_key: str, take: int) -> dict:
    return {"slot_id": f"{batch}_slot1", "child_key": child_key, "shot_id": "S012", "shot_version": 3,
            "take_index": take, "input_digest": "d" * 64, "request_id": f"{batch}-req1", "rebind_of": None}


def _ledger_payload(muse: Path, batch: str, wave: str, slot: dict) -> dict:
    return {"muse_film": str(muse), "film_id": "f1", "wave_id": wave, "batch_id": batch, "account_id": "acc_00000001",
            "slots": [slot]}


@pytest.fixture()
def muse(tmp_path: Path) -> Path:
    d = tmp_path / "muse_film"
    d.mkdir()
    (d / LL.FILM_DIR_MARKER).write_text("{}", encoding="utf-8")
    return d


def test_film_ledger_default_blocks_another_wave_on_an_unresolved_shot_version(muse):
    assert LL.record_attempts(_ledger_payload(muse, "bA", "wA", _ledger_slot("bA", "bA:ck1", 1)))["ok"]
    out = LL.record_attempts(_ledger_payload(muse, "bB", "wB", _ledger_slot("bB", "bB:ck1", 2)))
    assert out["ok"] is False and out["code"] == "BLOCKED_BY_FILM_LEDGER"


def test_film_ledger_lets_opted_in_takes_of_other_waves_coexist(muse):
    assert LL.record_attempts(_ledger_payload(muse, "bA", "wA", _ledger_slot("bA", "S012_v3_t1_par", 1)))["ok"]
    assert LL.record_attempts(_ledger_payload(muse, "bB", "wB", _ledger_slot("bB", "S012_v3_t2_par", 2)))["ok"]
    assert LL.record_attempts(_ledger_payload(muse, "bC", "wC", _ledger_slot("bC", "S012_v3_t3_par", 3)))["ok"]
    # the same take index from another wave is the same identity: still refused
    dup = LL.record_attempts(_ledger_payload(muse, "bD", "wD", _ledger_slot("bD", "S012_v3_t3x_par", 3)))
    assert dup["ok"] is False and dup["code"] in ("BLOCKED_BY_FILM_LEDGER", "TAKE_IDENTITY_EXISTS")
    # a plain attempt is blocked by the unresolved parallel takes
    plain = LL.record_attempts(_ledger_payload(muse, "bE", "wE", _ledger_slot("bE", "bE:ck1", 9)))
    assert plain["ok"] is False and plain["code"] == "BLOCKED_BY_FILM_LEDGER"


def test_a_shot_id_containing_hash_t_cannot_hide_a_plain_send_beside_a_parallel_take():
    """review: only a TRAILING ``#t<digits>`` is a take qualifier; ``#t`` inside a shot id is part of the shot."""
    from film_pipeline.agentic.broker import split_shot_key
    assert split_shot_key("a#tb:v1#t2") == ("a#tb:v1", "2")
    assert split_shot_key("a#tb:v1") == ("a#tb:v1", "")
    assert split_shot_key("S1:v1#t") == ("S1:v1", "")             # empty qualifier = unqualified
    assert shot_keys_conflict("a#tb:v1", "a#tb:v1#t2") is True    # plain beside a parallel take: conflict
    assert shot_keys_conflict("a#tb:v1#t1", "a#tb:v1#t2") is False
    assert shot_keys_conflict("S1:v1#t", "S1:v1#t2") is True
