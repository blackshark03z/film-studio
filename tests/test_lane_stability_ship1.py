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


# -- S8 (Codex r1 #8): a kill between build() and start_round() --
from film_pipeline.agentic import lane_ledger  # noqa: E402
from test_s1_autopilot import World  # noqa: E402


@pytest.fixture(autouse=True)
def _no_real_probe_db(monkeypatch):
    monkeypatch.setenv("AFP_AUTOPILOT_NO_PROBE_CHECK", "1")
    monkeypatch.setenv("AFP_MIN_FREE_GB", "1")


class Killed(BaseException):
    pass


def _kill_at_start_round(monkeypatch, save_first: bool):
    def start_round(self, waves, kind):
        if save_first:   # what a pre-S8 build left on disk: pending + attempts + sends, no current round
            self.save(force=True)
        raise Killed()
    monkeypatch.setattr(AP.Ctx, "start_round", start_round)


def test_s8_a_kill_between_build_and_start_round_commits_nothing_and_the_resume_sends_once(tmp_path, monkeypatch):
    w = World(tmp_path, stills=("S1",), video=(), needs={})
    _kill_at_start_round(monkeypatch, save_first=False)
    with pytest.raises(Killed):
        w.go()
    st = w.state()
    assert st["stills"]["S1"]["pending"] == [] and st["stills"]["S1"]["attempts"] == 0 and st["sends"] == 0
    monkeypatch.undo()
    monkeypatch.setenv("AFP_AUTOPILOT_NO_PROBE_CHECK", "1")
    monkeypatch.setenv("AFP_MIN_FREE_GB", "1")
    out, rc = w.go()
    assert rc == 0 and out["code"] == "DONE" and len(w.sent) == 1


def test_s8_an_orphan_pending_wave_of_an_old_state_is_refunded_and_sent(tmp_path, monkeypatch):
    w = World(tmp_path, stills=("S1",), video=(), needs={})
    _kill_at_start_round(monkeypatch, save_first=True)
    with pytest.raises(Killed):
        w.go()
    st = w.state()
    assert st["stills"]["S1"]["pending"] and st["current"] is None   # the stuck shape ship1 runs could leave
    monkeypatch.undo()
    monkeypatch.setenv("AFP_AUTOPILOT_NO_PROBE_CHECK", "1")
    monkeypatch.setenv("AFP_MIN_FREE_GB", "1")
    out, rc = w.go()
    assert rc == 0 and out["code"] == "DONE" and len(w.sent) == 1
    assert w.state()["stills"]["S1"]["attempts"] == 1


def test_s8_an_orphan_wave_the_ledger_shows_sent_is_flagged_never_resent(tmp_path, monkeypatch):
    w = World(tmp_path, stills=("S1",), video=(), needs={})
    _kill_at_start_round(monkeypatch, save_first=True)
    with pytest.raises(Killed):
        w.go()
    monkeypatch.undo()
    monkeypatch.setenv("AFP_AUTOPILOT_NO_PROBE_CHECK", "1")
    monkeypatch.setenv("AFP_MIN_FREE_GB", "1")
    led = {"entries": [{"take_identity": {"shot_id": "S1", "shot_version": 1, "take_index": 1},
                        "attempts": [{"status": "RESOLVED", "reason": "RESULT_RECEIVED", "shot_id": "S1",
                                      "take_index": 1, "batch_id": "other", "wave_id": "ap0_stills_0"}]}]}
    monkeypatch.setattr(lane_ledger, "read_ledger", lambda muse: led)
    out, rc = w.go()
    assert len(w.sent) == 0 and w.state()["stills"]["S1"]["status"] == "FLAGGED"
    assert w.state()["stills"]["S1"]["reason"] == "ORPHAN_WAVE_SENT"
