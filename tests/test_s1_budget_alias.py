"""WP-S1 / 3C probe defect 1: a registered lane take was counted twice by the film cap check (ledger baseline + its
reservation, whose take id is the lane child key, not the film log take id). Fakes only: tmp broker DB + tmp jobs DB."""
import sqlite3
from contextlib import closing

from film_pipeline.agentic import broker_api as api
from film_pipeline.agentic import lane_jobs
from film_pipeline.agentic.broker import AdmitRequest, Broker, Child

NO_CAPS = {"machine_caps": {}, "provider_caps": {}}
FILM, FKEY, UNIT = "p3c", "p3c@abc", "muse_requests"


def _admit(broker, key, kids, counted, baseline):
    return broker.admit(AdmitRequest(
        lease_key=key, children=[Child(k, 1.0, take_id=k, shot_key=f"{k}:v1") for k in kids], unit=UNIT,
        provider="http-test", needs_account=False, holder="h", film_id=FILM, film_key=FKEY, film_cap=9.0,
        film_baseline=baseline, film_counted=counted))


def _setup(tmp_path, *, registered=6, jobs_rows=None):
    """6 lane slots sent and registered (reservations SPENT 1.0 under the child key; the log counts them under its own
    take ids P3C_<n>_t1), as in the 3C probe."""
    broker = Broker(tmp_path / "lease_pool.sqlite3", **NO_CAPS)
    kids = [f"S{i}_v1_t1" for i in range(registered)]
    assert _admit(broker, "L1", kids, {}, 0.0)["ok"]
    for k in kids:
        broker.settle_child("L1", spent=1.0, child_key=k)
    with closing(sqlite3.connect(tmp_path / lane_jobs.JOBS_DB_FILENAME)) as conn, conn:
        conn.executescript(lane_jobs._DDL)
        rows = jobs_rows if jobs_rows is not None else [(k, f"G{i}_t1") for i, k in enumerate(kids)]
        conn.executemany(
            "INSERT INTO children (job_key, slot_id, child_key, shot_id, shot_version, take_index, input_digest, "
            "request_id, state, take_id, updated_at) VALUES (?, ?, ?, ?, 1, 1, 'd', 'r', 'REGISTERED', ?, 'x')",
            [(f"{FILM}:w1:videos:A", f"slot{i}", ck, f"shot{i}", tid) for i, (ck, tid) in enumerate(rows)])
    counted = {f"G{i}_t1": 1.0 for i in range(registered)}
    return broker, counted


def test_nine_slots_under_cap_nine_are_admitted_once_counted(tmp_path):
    broker, counted = _setup(tmp_path)
    # before the fix: 6 ledger + 6 reservations + 3 > 9
    refused = _admit(broker, "L2x", ["N0_v1_t1", "N1_v1_t1", "N2_v1_t1"], counted, 6.0)
    assert refused["code"] == "BUDGET_EXCEEDED" and "12 spent + 3 > cap 9" in refused["reason"]
    aliased = api._with_lane_aliases(counted, FILM, FKEY, broker)
    assert aliased["S0_v1_t1"] == 1.0 and counted == {f"G{i}_t1": 1.0 for i in range(6)}
    assert _admit(broker, "L2", ["N0_v1_t1", "N1_v1_t1", "N2_v1_t1"], aliased, 6.0)["ok"]
    # the 10th slot is over the cap
    out = _admit(broker, "L3", ["N3_v1_t1"], api._with_lane_aliases(counted, FILM, FKEY, broker), 6.0)
    assert out["code"] == "BUDGET_EXCEEDED"


def test_no_jobs_db_or_ambiguous_mapping_keeps_the_full_count(tmp_path):
    broker, counted = _setup(tmp_path, jobs_rows=[("S0_v1_t1", "G0_t1"), ("S1_v1_t1", "G0_t1"),
                                                  ("S2_v1_t1", "G9_t1")])
    aliased = api._with_lane_aliases(counted, FILM, FKEY, broker)
    # G0 shared by two children: no alias; G9 not counted by the ledger: no alias
    assert aliased == counted
    (tmp_path / lane_jobs.JOBS_DB_FILENAME).unlink()
    assert api._with_lane_aliases(counted, FILM, FKEY, broker) == counted


def test_other_films_rows_and_a_direct_log_take_reservation_get_no_alias(tmp_path):
    broker, counted = _setup(tmp_path, registered=2)
    with closing(sqlite3.connect(tmp_path / lane_jobs.JOBS_DB_FILENAME)) as conn, conn:
        conn.execute("UPDATE children SET job_key = 'p3c_d6:w1:videos:A' WHERE child_key = 'S1_v1_t1'")
    # a live reservation that already carries the log take id G0_t1 itself: the ledger credit is used there
    assert _admit(broker, "L9", ["G0_t1"], {}, 0.0)["ok"]
    assert api._with_lane_aliases(counted, FILM, FKEY, broker) == counted
