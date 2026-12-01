"""WP LANE_STABILITY_SHIP1: killing tests for the ship run 1 stability defects (tmp dirs and fakes only: no Muse, no
network, no account, never the real jobs / broker DBs)."""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from film_pipeline.agentic import lane_autopilot as AP  # noqa: E402


# -- S7 (D14): custody matches a ledger attempt to the job by batch id, not by the per-run wave id --
def _custody_ctx(tmp: Path, attempts):
    jobs, brk = tmp / "jobs.sqlite3", tmp / "broker.sqlite3"
    con = sqlite3.connect(jobs)
    con.execute("CREATE TABLE jobs (job_dir TEXT, state TEXT, broker_settled INTEGER, lease_key TEXT)")
    con.execute("INSERT INTO jobs VALUES ('newjob', 'REGISTERED', 1, 'L-new')")
    con.commit()
    con.close()
    con = sqlite3.connect(brk)
    con.execute("CREATE TABLE reservations (lease_key TEXT, state TEXT)")
    con.commit()
    con.close()
    (tmp / "D").mkdir()
    return SimpleNamespace(_ledger_attempts=lambda: (attempts, ""), cfg={"jobs_db": str(jobs), "broker_db": str(brk)},
                           D=tmp / "D", ws_on=False)


def _att(batch, wave, shot, status="PENDING_SEND"):
    return {"batch_id": batch, "wave_id": wave, "shot_id": shot, "_shot": shot, "status": status}


def test_d14_an_open_attempt_of_another_run_with_the_same_wave_id_does_not_hold_this_job(tmp_path):
    # ship1k: job 3385eedd1199 (wave ap0_stills_12, KF_S007..) was held for good by the killed ship1 job
    # 5a9ea04152ca, also wave ap0_stills_12, whose KF_S028..031 attempts stay AMBIGUOUS / PENDING_SEND
    ctx = _custody_ctx(tmp_path, [_att("oldjob", "ap0_stills_12", "KF_S028"),
                                  _att("newjob", "ap0_stills_12", "KF_S007", "RESOLVED")])
    ok, why = AP.Ctx._custody_default(ctx, "newjob", {"wave": "ap0_stills_12", "slots": ["KF_S007"]})
    assert (ok, why) == (True, "")


@pytest.mark.parametrize("att", [
    _att("newjob", "other_wave", "KF_X"),           # an open attempt of this job (by batch id)
    _att("oldjob", "other_wave", "KF_S007"),        # an open attempt of one of this job's shots, in any job
    _att(None, "ap0_stills_12", "KF_X"),            # no batch id: the wave id still counts
])
def test_d14_open_attempts_that_are_this_jobs_still_block(tmp_path, att):
    ctx = _custody_ctx(tmp_path, [att])
    ok, why = AP.Ctx._custody_default(ctx, "newjob", {"wave": "ap0_stills_12", "slots": ["KF_S007"]})
    assert (ok, why) == (False, "LEDGER_BLOCKING")
