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
        _job_row(conn, f"{FILM}:w1:videos:A", "L1")
    counted = {f"G{i}_t1": 1.0 for i in range(registered)}
    return broker, counted


def _job_row(conn, job_key, lease_key, film_id=FILM):
    conn.execute(
        "INSERT INTO jobs (job_key, job_dir, film_id, film_root, muse_film, wave_id, kind, account_id, lease_key, "
        "epoch, muse_tag, quality, state, frozen_digest, job_dir_path, created_at, updated_at) VALUES "
        "(?, ?, ?, 'r', 'm', 'w1', 'video', 'a', ?, 1, 't', 'q', 'REGISTERED', 'd', ?, 'x', 'x')",
        (job_key, job_key, film_id, lease_key, job_key))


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


def test_a_jobs_row_of_another_lease_never_credits_this_scope_reservation(tmp_path):
    """Interim review R1: cap 2, ledger G0_t1 = 1, this package's live reservation S2_v1_t1 = 1, and a jobs row of
    another package copy / older run mapping S2_v1_t1 -> G0_t1. Crediting it would admit a 3rd unit over cap 2."""
    broker = Broker(tmp_path / "lease_pool.sqlite3", **NO_CAPS)
    req = lambda key, kids, counted: broker.admit(AdmitRequest(
        lease_key=key, children=[Child(k, 1.0, take_id=k, shot_key=f"{k}:v1") for k in kids], unit=UNIT,
        provider="http-test", needs_account=False, holder="h", film_id=FILM, film_key=FKEY, film_cap=2.0,
        film_baseline=1.0, film_counted=counted))
    assert req("CUR", ["S2_v1_t1"], {"G0_t1": 1.0})["ok"]
    with closing(sqlite3.connect(tmp_path / lane_jobs.JOBS_DB_FILENAME)) as conn, conn:
        conn.executescript(lane_jobs._DDL)
        conn.execute("INSERT INTO children (job_key, slot_id, child_key, shot_id, shot_version, take_index, "
                     "input_digest, request_id, state, take_id, updated_at) VALUES "
                     "(?, 's0', 'S2_v1_t1', 'S2', 1, 1, 'd', 'r', 'REGISTERED', 'G0_t1', 'x')", (f"{FILM}:old:videos:A",))
        _job_row(conn, f"{FILM}:old:videos:A", "OTHER_PACKAGE_LEASE")
    counted = {"G0_t1": 1.0}
    assert api._with_lane_aliases(counted, FILM, FKEY, broker) == counted
    assert req("NEXT", ["S3_v1_t1"], api._with_lane_aliases(counted, FILM, FKEY, broker))["code"] == "BUDGET_EXCEEDED"
    # a children row without its jobs row (restored / partial jobs DB) is not bound either
    with closing(sqlite3.connect(tmp_path / lane_jobs.JOBS_DB_FILENAME)) as conn, conn:
        conn.execute("DELETE FROM jobs")
    assert api._with_lane_aliases(counted, FILM, FKEY, broker) == counted
    # the same mapping made by the lease that holds the reservation is credited
    with closing(sqlite3.connect(tmp_path / lane_jobs.JOBS_DB_FILENAME)) as conn, conn:
        _job_row(conn, f"{FILM}:old:videos:A", "CUR")
    assert api._with_lane_aliases(counted, FILM, FKEY, broker)["S2_v1_t1"] == 1.0
