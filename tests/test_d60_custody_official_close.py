"""ship1 D60: a runner custody entry left ``tree_unconfirmed`` by a producer that died before writing lane_result.json
is released once the AFP job was closed by an official command (W2 declared lost / W1 not delivered), never before."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from film_pipeline.agentic import lane_intake as LI
from film_pipeline.agentic import lane_jobs
from film_pipeline.agentic import lane_runner as LR

DEAD = lambda pid: False  # noqa: E731
ALIVE = lambda pid: True  # noqa: E731


def _job(tmp_path: Path, name: str = "cacd89ad605d") -> Path:
    jd = tmp_path / "proj" / "jobs" / name
    jd.mkdir(parents=True)
    return jd


def _db(tmp_path: Path, jd: Path, *, state="FAILED", settled=1, children=(("FAILED_TERMINAL", LI.DECLARED_LOST),),
        mark=True, job_dir_path=None) -> Path:
    db = tmp_path / "jobs.sqlite3"
    lane_jobs.JobStore(db)  # creates the schema
    con = sqlite3.connect(db)
    con.execute("INSERT INTO jobs (job_key, job_dir, film_id, film_root, muse_film, wave_id, kind, account_id, lease_key,"
                " epoch, muse_tag, quality, state, frozen_digest, job_dir_path, created_at, updated_at, broker_settled)"
                " VALUES ('k', ?, 'f', 'r', 'm', 'w', 'video', 'acc_x', 'L', 1, 't', 'max', ?, 'd', ?, 'a', 'a', ?)",
                (jd.name, state, str(job_dir_path or jd), settled))
    for i, (cstate, reason) in enumerate(children):
        key = LI.DECLARED_LOST_MARK if reason == LI.DECLARED_LOST else LI.NOT_DELIVERED_MARK
        ev = json.dumps({key: {"by": "test"}} if mark else {})
        con.execute("INSERT INTO children (job_key, slot_id, child_key, shot_id, shot_version, take_index, input_digest,"
                    " request_id, state, reason, evidence, updated_at) VALUES ('k', ?, ?, ?, 1, 1, 'x', 'r', ?, ?, ?, 'a')",
                    (f"S{i}", f"c{i}", f"S{i}", cstate, reason, ev))
    con.commit()
    con.close()
    return db


def _entry(jd: Path) -> dict:
    return {"producer_pid": 8080, "jd_path": str(jd), "tree_unconfirmed": True, "lease_key": "L"}


def test_declared_lost_job_without_lane_result_releases_the_entry(tmp_path):
    jd = _job(tmp_path)
    db = _db(tmp_path, jd)
    assert LR._producer_concluded(_entry(jd), DEAD, db) is True
    assert LR.producer_tree_held(_entry(jd), tmp_path / "no.flag", DEAD, db) is False


def test_not_delivered_job_releases_the_entry(tmp_path):
    jd = _job(tmp_path)
    db = _db(tmp_path, jd, state="NOT_SENT",  # Codex r1 #1: the intake's job state when every child is NOT_SENT
             children=(("NOT_SENT", LI.NOT_DELIVERED), ("NOT_SENT", LI.NOT_DELIVERED)))
    assert LR._producer_concluded(_entry(jd), DEAD, db) is True


@pytest.mark.parametrize("kw", [
    {"state": "AMBIGUOUS"},
    {"state": "DONE"},
    {"settled": 0},
    {"mark": False},
    {"children": (("FAILED_TERMINAL", LI.DECLARED_LOST), ("AMBIGUOUS", "LANE_CUSTODY_AMBIGUOUS"))},
    {"children": ()},
    {"job_dir_path": "D:/elsewhere/jobs/cacd89ad605d"},
])
def test_anything_short_of_an_official_close_keeps_holding(tmp_path, kw):
    jd = _job(tmp_path)
    db = _db(tmp_path, jd, **kw)
    assert LR._producer_concluded(_entry(jd), DEAD, db) is False
    assert LR.producer_tree_held(_entry(jd), tmp_path / "no.flag", DEAD, db) is True


def test_live_pid_kill_marker_or_missing_db_keep_holding(tmp_path):
    jd = _job(tmp_path)
    db = _db(tmp_path, jd)
    assert LR._producer_concluded(_entry(jd), ALIVE, db) is False
    marker = tmp_path / "tree.flag"
    marker.write_text("", encoding="utf-8")
    assert LR.producer_tree_held(_entry(jd), marker, DEAD, db) is True
    assert LR._producer_concluded(_entry(jd), DEAD, tmp_path / "absent.sqlite3") is False


def test_a_lane_result_of_another_batch_is_not_overridden_by_the_close(tmp_path):
    jd = _job(tmp_path)
    db = _db(tmp_path, jd)
    (jd / "lane_result.json").write_text(json.dumps({"batch_id": "other"}), encoding="utf-8")
    assert LR._producer_concluded(_entry(jd), DEAD, db) is False


def test_held_batch_lock_keeps_holding(tmp_path, monkeypatch):
    jd = _job(tmp_path)
    db = _db(tmp_path, jd)

    def refuse(path):
        raise LI.ReconcileRefused("held")
    monkeypatch.setattr(LI, "_stale_batch_hold", refuse)
    assert LR._producer_concluded(_entry(jd), DEAD, db) is False


def test_a_hash_in_the_db_path_opens_that_db_read_only(tmp_path):
    # Codex r1 #3: file:<posix path> cut the path at '#'; the URI must be percent-encoded.
    base = tmp_path / "state#1"
    base.mkdir()
    jd = _job(base)
    db = _db(base, jd)
    assert LR._producer_concluded(_entry(jd), DEAD, db) is True
    assert not (tmp_path / "state").exists()


def test_callers_pass_the_jobs_db_they_use(tmp_path, monkeypatch):
    # Codex r1 #2: the runner reads AFP_STATE_DIR of its own env; the autopilot forwards its cfg jobs_db.
    from film_pipeline.agentic import lane_autopilot as AP
    jd = _job(tmp_path)
    db = _db(tmp_path, jd)
    seen = []
    monkeypatch.setattr(LR, "producer_tree_held", lambda e, m, a, j=None: seen.append(j) or False)
    AP._producer_holds(tmp_path, _entry(jd), DEAD, db)
    assert seen == [db]
    runner = LR.LaneRunner.__new__(LR.LaneRunner)
    runner.env = {"AFP_STATE_DIR": str(tmp_path / "st")}
    assert runner._jobs_db() == tmp_path / "st" / lane_jobs.JOBS_DB_FILENAME
    runner.env = {}
    assert runner._jobs_db() is None
