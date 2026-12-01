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


# -- S6 (D13): per-kind breaker; a 403 video_not_available is refunded, never resent; one video probe a process --
import json  # noqa: E402

from film_pipeline.agentic import lane_runner as LR  # noqa: E402

REGION_403 = "Video generation isn't available in your country or region (403 video_not_available)"


def _flag_on(w):
    (w.muse / "story_bible.json").write_text(json.dumps({"world_rules": {"lane_stability_v1": True}}),
                                             encoding="utf-8")


def _region_block(w, ok_after=None):
    """Every video wave fails with the region 403 (failed receipt in the Muse job dir), until ``ok_after`` is set."""
    plain = w.exec_wave

    def exec_wave(wd, prefix="j-"):
        if wd["kind"] != "video" or (ok_after is not None and ok_after()):
            return plain(wd, prefix)
        w.sent.append({"wave": wd})
        jd = f"{prefix}{wd['wave_id']}"
        d = w.muse / "jobs" / jd
        d.mkdir(parents=True, exist_ok=True)
        (d / "shot_receipt.json").write_text(json.dumps(
            {"failed_shots": [{"slot_id": i, "reason": REGION_403} for i in wd["ids"]]}), encoding="utf-8")
        return {"state": "DONE", "account": "A", "job_dir": jd, "children": [(i, "FAILED_TERMINAL") for i in wd["ids"]]}
    w.exec_wave = exec_wave


def _video_sends(w):
    return [s for s in w.sent if s["wave"]["kind"] == "video"]


def test_s6_a_region_403_is_refunded_never_resent_and_stops_as_a_video_outage(tmp_path):
    w = World(tmp_path, stills=("S1",), video=("V1",))
    _flag_on(w)
    _region_block(w)
    out, rc = w.go()
    st = w.state()
    assert out["code"] == "STOP_OUTAGE_VIDEO" and len(_video_sends(w)) == 1
    assert st["video"]["V1"]["status"] == "PENDING" and st["video"]["V1"]["attempts"] == 0
    assert st["vbreaker"]["open"] and st["vbreaker"]["cls"] == "VIDEO_UNAVAILABLE"
    assert not st["breaker"]["open"] and st["breaker"]["dead"] == 0   # the stills breaker never saw it


def test_s6_flag_off_keeps_the_old_handling(tmp_path):
    w = World(tmp_path, stills=("S1",), video=("V1",))
    _region_block(w)
    out, rc = w.go()
    st = w.state()
    assert "vbreaker" not in st and out["code"] != "STOP_OUTAGE_VIDEO"
    assert len(_video_sends(w)) >= 2   # the old loop: NOT_REGISTERED -> resent until the cap


def test_s6_stills_go_on_while_the_video_breaker_is_open(tmp_path):
    # ship1e (D13): one breaker for both kinds; the video 403s opened it and the stills stopped with it. breaker_n=1:
    # the first 403 would open a shared breaker. (The fake runner has no video_unavailable_hold: V1, queued in the same
    # round before the 403 came back, still runs once; the real runner drops it, see the runner test.)
    w = World(tmp_path, stills=("S1", "S2"), video=("V1", "V2"), needs={"V1": ["S1"], "V2": []},
              streaming=True, wave_size=1, breaker_n=1)
    _flag_on(w)
    _region_block(w)
    w.still_script["S2"] = ["FAIL", "PASS"]
    out, rc = w.go()
    st = w.state()
    assert st["stills"]["S2"]["status"] == "PASS" and not st["breaker"]["open"]
    sent = [i for s in _video_sends(w) for i in s["wave"]["ids"]]
    assert sorted(sent) == ["V1", "V2"]   # each once, never resent
    assert out["code"] == "STOP_OUTAGE_VIDEO" and st["video"]["V1"]["attempts"] == st["video"]["V2"]["attempts"] == 0


def test_s6_one_probe_per_process_after_the_interval_and_a_good_probe_closes_it(tmp_path):
    w = World(tmp_path, stills=("S1",), video=("V1", "V2"), needs={"V1": ["S1"], "V2": ["S1"]})
    _flag_on(w)
    up = {"ok": False}
    _region_block(w, ok_after=lambda: up["ok"])
    assert w.go()[0]["code"] == "STOP_OUTAGE_VIDEO"
    n = len(_video_sends(w))
    assert w.go()[0]["code"] == "STOP_OUTAGE_VIDEO" and len(_video_sends(w)) == n   # before next_probe_at: no send
    w.clock.t = w.state()["vbreaker"]["next_probe_at"] + 1
    assert w.go()[0]["code"] == "STOP_OUTAGE_VIDEO"
    probe = _video_sends(w)[n:]
    assert len(probe) == 1 and len(probe[0]["wave"]["ids"]) == 1   # one probe: one shot, one take
    w.clock.t = w.state()["vbreaker"]["next_probe_at"] + 1
    up["ok"] = True
    out, rc = w.go()
    assert out["code"] == "DONE" and not w.state()["vbreaker"]["open"]
    assert all(w.state()["video"][v]["attempts"] == 1 for v in ("V1", "V2"))


def test_s6_runner_drops_pending_video_on_a_region_403_only_with_the_plan_key(tmp_path):
    jd = tmp_path / "job"
    jd.mkdir()
    (jd / "shot_receipt.json").write_text(json.dumps({"failed_shots": [{"slot_id": "V1", "reason": REGION_403}]}),
                                          encoding="utf-8")
    assert any(LR.VIDEO_UNAVAILABLE_TEXT in t for _s, t in LR.LaneRunner._failed_texts(str(jd)))
    assert LR.LaneRunner._outage_ids(str(jd)) == []   # not an outage: never an outage resend


@pytest.mark.parametrize("hold", [True, False])
def test_s6_runner_hold_drops_the_pending_video_after_a_region_403_and_runs_the_stills(tmp_path, hold):
    from test_lane_runner import OutageFake, make_plan, run, spec_ids, states_of, vwave, wave
    fake = OutageFake(tmp_path, lambda w, s: "" if w == "k1" else REGION_403)
    extra = {"video_unavailable_hold": True} if hold else {}
    plan = make_plan(tmp_path, [vwave("v1"), wave("k1", "stills"), vwave("v2", 2)], accounts=("A",),
                     outage_canary=False, **extra)
    out = run(plan, fake)
    sent = [w for w, _ in spec_ids(fake)]
    if hold:
        assert sent == ["v1", "k1"] and states_of(out)["v2"] == "NOT_RUN" and states_of(out)["k1"] == "DONE"
        assert out["waves"]["v2"]["reason"].startswith("VIDEO_UNAVAILABLE") and out["waves"]["v1"]["video_unavailable"]
    else:   # the key is off by default: the runner behaves as before (each video wave goes into the same 403)
        assert sent == ["v1", "k1", "v2"] and "video_unavailable" not in out["waves"]["v1"]
