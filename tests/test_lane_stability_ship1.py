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
from test_s1_autopilot import World, _lock_free  # noqa: E402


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


def test_s8_an_orphan_stills_wave_is_matched_by_its_physical_take(tmp_path, monkeypatch):
    # Codex r2 #7: a stills wave's meta always says take 1; S1 went out as --take-index 3 and the ledger has it, but
    # the take-1 match missed it and the orphan was refunded and sent again.
    w = World(tmp_path, stills=("S1",), video=(), needs={})
    _kill_at_start_round(monkeypatch, save_first=True)
    with pytest.raises(Killed):
        w.go()
    monkeypatch.undo()
    monkeypatch.setenv("AFP_AUTOPILOT_NO_PROBE_CHECK", "1")
    monkeypatch.setenv("AFP_MIN_FREE_GB", "1")
    sp = w.film / "_autopilot" / "r1" / "autopilot_state.json"
    st = json.loads(sp.read_text(encoding="utf-8"))
    st["stills"]["S1"]["take_index"] = 3
    sp.write_text(json.dumps(st), encoding="utf-8")
    led = {"entries": [{"take_identity": {"shot_id": "S1", "shot_version": 1, "take_index": 3},
                        "attempts": [{"status": "PENDING_SEND", "shot_id": "S1", "take_index": 3,
                                      "batch_id": "other", "wave_id": "ap0_stills_0"}]}]}
    monkeypatch.setattr(lane_ledger, "read_ledger", lambda muse: led)
    w.go()
    assert len(w.sent) == 0 and w.state()["stills"]["S1"]["reason"] == "ORPHAN_WAVE_SENT"


def test_s8_an_orphan_mixed_video_wave_is_matched_by_its_physical_take(tmp_path, monkeypatch):
    # same bug as Codex r2 #7 for video: a mixed (SO5b) wave holds V1 as logical take 1 at --take-index 2; the ledger
    # records the physical index
    w = World(tmp_path, stills=(), video=("V1",), needs={})
    _kill_at_start_round(monkeypatch, save_first=True)
    with pytest.raises(Killed):
        w.go()
    monkeypatch.undo()
    monkeypatch.setenv("AFP_AUTOPILOT_NO_PROBE_CHECK", "1")
    monkeypatch.setenv("AFP_MIN_FREE_GB", "1")
    sp = w.film / "_autopilot" / "r1" / "autopilot_state.json"
    st = json.loads(sp.read_text(encoding="utf-8"))
    (wid,) = st["video"]["V1"]["pending"]
    st["wmeta"][wid].update(take=2, takes={"V1": 1})
    ver = int(st["wmeta"][wid].get("shot_version") or 0)
    sp.write_text(json.dumps(st), encoding="utf-8")
    led = {"entries": [{"take_identity": {"shot_id": "V1", "shot_version": ver, "take_index": 2},
                        "attempts": [{"status": "PENDING_SEND", "shot_id": "V1", "shot_version": ver, "take_index": 2,
                                      "batch_id": "other", "wave_id": wid}]}]}
    monkeypatch.setattr(lane_ledger, "read_ledger", lambda muse: led)
    w.go()
    assert len(w.sent) == 0 and w.state()["video"]["V1"]["reason"] == "ORPHAN_WAVE_SENT"


# -- S6 (D13): per-kind breaker; a 403 video_not_available is refunded, never resent; one video probe a process --
import json  # noqa: E402

from film_pipeline.agentic import lane_runner as LR  # noqa: E402

REGION_403 = "Video generation isn't available in your country or region (403 video_not_available)"


def _flag_on(w):
    (w.muse / "story_bible.json").write_text(json.dumps({"world_rules": {"lane_stability_v1": True}}),
                                             encoding="utf-8")
    if any(s.startswith("KF_") for s in w.stills):
        w.seed_reviewed_input()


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


def test_s6_a_registered_wave_of_the_same_round_does_not_close_the_403_hold(tmp_path):
    # Codex r2 #3: V2 was queued before V1's 403 came back and registered; that row closed the hold, so the next
    # build sent video again with no probe. Only the probe wave closes a VIDEO_UNAVAILABLE breaker.
    w = World(tmp_path, stills=("S1",), video=("V1", "V2"), needs={"V1": ["S1"], "V2": ["S1"]}, wave_size=1)
    _flag_on(w)
    calls = {"n": 0}

    def ok_after():
        calls["n"] += 1
        return calls["n"] > 1   # the first video wave hits the 403, the second one renders
    _region_block(w, ok_after=ok_after)
    w.go()
    vb = w.state()["vbreaker"]
    assert vb["open"] and vb["cls"] == "VIDEO_UNAVAILABLE"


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


def test_s6_a_resumed_round_keeps_the_403_hold_and_does_not_send_the_dropped_video(tmp_path):
    # Codex r2 #2: the hold lived only in the runner's memory; a killed round resumed by the autopilot rebuilt v2 as
    # PENDING and sent it into the same region block.
    from test_lane_runner import OutageFake, make_plan, run, spec_ids, states_of, vwave, wave
    waves = [vwave("v1"), wave("k1", "stills"), vwave("v2", 2)]
    first = run(make_plan(tmp_path, waves, accounts=("A",), outage_canary=False, video_unavailable_hold=True),
                OutageFake(tmp_path, lambda w, s: "" if w == "k1" else REGION_403))
    assert states_of(first)["v2"] == "NOT_RUN"
    fake = OutageFake(tmp_path, lambda w, s: "" if w == "k1" else REGION_403)
    out = run(make_plan(tmp_path, waves, accounts=("A",), outage_canary=False, video_unavailable_hold=True,
                        resume=True), fake)
    assert [w for w, _ in spec_ids(fake)] == [] and states_of(out)["v2"] == "NOT_RUN"   # v1 not resent either


# -- S1 (D4/D6/D9/D15): one memory per film across run_ids + the ledger render backstop --
def _stills_sent(w, i):
    return [s["wave"] for s in w.sent if s["wave"]["kind"] == "stills" and i in s["wave"]["ids"]]


def _take(wd):
    a = wd["spec_args"]
    return int(a[a.index("--take-index") + 1])


@pytest.mark.parametrize("flag", [True, False])
def test_s1_a_new_run_id_continues_the_films_run_no_third_render_no_reused_take(tmp_path, flag):
    # ship1k (D15): a fresh run_id rebuilt an all-PENDING state and re-sent items at the next take number (3 renders)
    w = World(tmp_path, stills=("S1",), video=(), needs={}, max_sends=1, max_attempts_per_shot=2)
    if flag:
        _flag_on(w)
    w.still_script["S1"] = ["FAIL", "FAIL", "FAIL"]
    assert w.go()[0]["code"] == "STOP_BUDGET"
    w.spec["max_sends"] = 40
    out, rc = w.go(run_id="r2")
    takes = [_take(x) for x in _stills_sent(w, "S1")]
    if flag:
        assert takes == [1, 2] and w.state()["stills"]["S1"]["status"] == "CAPPED"
        assert w.state()["adopted_as"] == ["r2"] and not (w.film / "_autopilot" / "r2").exists()
    else:   # the old behaviour: a fresh state, take 1 again (TAKE_REUSED at the broker), the cap counted again
        assert takes[:2] == [1, 1] and (w.film / "_autopilot" / "r2" / "autopilot_state.json").exists()


def test_s1_the_takes_policy_never_sends_past_the_ledger_render_cap(tmp_path):
    # Codex r2 #1 / ship2 D70: the ceiling is max_render_rounds x the item's own takes (UNKNOWN: 3), no longer
    # max_attempts_per_shot x 2; the first round sends its three takes (<= ceiling 6).
    import so5_scenario as S
    w = World(tmp_path, stills=(), video=("V3",), needs={}, wave_size=3, max_attempts_per_shot=1)
    S.rate(w, {"V3": ("UNKNOWN", 3, "")})
    S.rules(w, {"takes_policy_v1": True, "lane_stability_v1": True})
    S.logical_verdicts(w)
    w.go()
    assert sum(1 for x in S.video_sends(w) if "V3" in x["ids"]) == 3


def test_s1_the_ledger_caps_an_item_the_state_has_forgotten(tmp_path, monkeypatch):
    w = World(tmp_path, stills=("S1", "S2"), video=(), needs={}, max_attempts_per_shot=2)
    _flag_on(w)
    paid = lambda b, t, st="RESOLVED", why="RESULT_RECEIVED": {"shot_id": "S1", "take_index": t, "batch_id": b,
                                                                "status": st, "reason": why}
    led = {"entries": [{"take_identity": {"shot_id": "S1", "shot_version": 1}, "attempts": [
        paid("b1", 1), paid("b1", 1),                      # one physical slot, read twice
        paid("b2", 2, why="INELIGIBLE_SPENT"),             # charged though the design moved on
        paid("b3", 3, "FAILED_TERMINAL", "RECEIPT_EXPLICIT_FAILURE")]}]}   # a 403: no render
    monkeypatch.setattr(lane_ledger, "read_ledger", lambda muse: led)
    out, rc = w.go()
    st = w.state()
    assert st["stills"]["S1"]["status"] == "CAPPED" and st["stills"]["S1"]["reason"].startswith("RENDER_CAP_REACHED")
    assert _stills_sent(w, "S1") == [] and _stills_sent(w, "S2")


def test_s1_items_the_new_spec_does_not_name_are_parked_not_judged(tmp_path):
    w = World(tmp_path, stills=("S1", "S2"), video=("V1",), needs={"V1": ["S1"]}, max_sends=2, wave_size=4)
    _flag_on(w)
    assert w.go()[0]["code"] == "STOP_BUDGET"   # S1, S2 PASS; V1 left PENDING
    w.spec.update(stills=["S2"], video=[], needs={}, max_sends=40)
    out, rc = w.go(run_id="r2")
    st = w.state()
    assert "V1" in st["parked"]["video"] and "S1" in st["parked"]["stills"] and out["code"] == "DONE"
    w.spec.update(stills=["S1", "S2"], video=["V1"], needs={"V1": ["S1"]})
    out, rc = w.go(run_id="r3")
    assert out["code"] == "DONE" and w.state()["video"]["V1"]["status"] == "PASS" and not w.state()["parked"]["video"]


def test_s1_wave_ids_start_past_every_other_run_of_the_film(tmp_path):
    w = World(tmp_path, stills=("S1",), video=(), needs={})
    _flag_on(w)
    old = w.film / "_autopilot" / "old"
    old.mkdir(parents=True)
    (old / "autopilot_state.json").write_text(json.dumps({"schema": AP.SCHEMA, "round": 2, "stills": {}, "video": {},
                                                          "wmeta": {"ap6_video_0": {}}}), encoding="utf-8")
    import os
    os.utime(old / "autopilot_state.json", (1, 1))
    w.go()   # run_id r1: adopts "old" (the only prior run) ...
    assert all(s["wave"]["wave_id"].startswith("ap") for s in w.sent)
    st = json.loads((old / "autopilot_state.json").read_text(encoding="utf-8"))
    assert st.get("adopted_as") == ["r1"] and st["round"] >= 7 and all(
        int(s["wave"]["wave_id"].split("_")[0][2:]) >= 7 for s in w.sent)


def test_s1_a_still_never_reuses_a_take_number_the_ledger_already_holds(tmp_path, monkeypatch):
    # D9: TAKE_REUSED spin; a 403 at t3 is no render (cap untouched) but its take id is spent at the broker
    w = World(tmp_path, stills=("S1",), video=(), needs={}, max_attempts_per_shot=2)
    _flag_on(w)
    led = {"entries": [{"take_identity": {"shot_id": "S1", "shot_version": 1}, "attempts": [
        {"shot_id": "S1", "take_index": 3, "batch_id": "b3", "status": "FAILED_TERMINAL",
         "reason": "RECEIPT_EXPLICIT_FAILURE"}]}]}
    monkeypatch.setattr(lane_ledger, "read_ledger", lambda muse: led)
    w.go()
    assert [_take(x) for x in _stills_sent(w, "S1")] == [4] and w.state()["stills"]["S1"]["status"] == "PASS"


# -- S3 (D3): an off-aspect still is a technical redo, never a quality attempt, bounded by ASPECT_REDO_MAX --
def test_s3_off_aspect_check_reads_pixels(tmp_path):
    from PIL import Image
    Image.new("RGB", (192, 128)).save(tmp_path / "a.png")
    Image.new("RGB", (192, 108)).save(tmp_path / "b.png")
    assert AP._off_aspect(tmp_path / "a.png") == "192x128" and AP._off_aspect(tmp_path / "b.png") == ""
    assert AP._off_aspect(tmp_path / "none.png") == ""


def _bad_takes(monkeypatch, n):
    """The first ``n`` takes the fake provider returns are 3:2."""
    seen = []

    def off(p):
        if str(p) not in seen:
            seen.append(str(p))
        return "1920x1280" if seen.index(str(p)) < n else ""
    monkeypatch.setattr(AP, "_off_aspect", off)


@pytest.mark.parametrize("flag", [True, False])
def test_s3_one_off_aspect_take_is_redone_without_using_a_quality_attempt(tmp_path, monkeypatch, flag):
    # ship1 GLOVES/BELT: a 3:2 take burned an attempt; with cap 2 a 2nd quality miss then CAPPED the still
    w = World(tmp_path, stills=("S1",), video=(), needs={}, max_attempts_per_shot=2)
    if flag:
        _flag_on(w)
    _bad_takes(monkeypatch, 1)
    w.still_script["S1"] = ["PASS", "FAIL", "PASS"]   # t1 3:2 (promote would reject it), t2 a real miss, t3 good
    w.promote_code["S1"] = "OK"
    w.go()
    it = w.state()["stills"]["S1"]
    takes = [_take(x) for x in _stills_sent(w, "S1")]
    if flag:
        assert takes == [1, 2, 3] and it["status"] == "PASS" and it["aspect_redos"] == 1 and it["attempts"] == 2
    else:   # old: the 3:2 take was judged as any other (here the fake promote accepts it) and no redo is counted
        assert takes == [1] and "aspect_redos" not in it


def test_s3_a_second_off_aspect_take_counts_as_a_quality_attempt(tmp_path, monkeypatch):
    w = World(tmp_path, stills=("S1",), video=(), needs={}, max_attempts_per_shot=2)
    _flag_on(w)
    _bad_takes(monkeypatch, 9)   # every take 3:2 (GLOVES t1-t3)
    w.still_script["S1"] = ["FAIL"] * 5
    w.go()
    it = w.state()["stills"]["S1"]
    assert len(_stills_sent(w, "S1")) == 3 and it["status"] == "CAPPED" and it["aspect_redos"] == 1


@pytest.mark.parametrize("evidence", ["kf_check", "latest_take", "child_reason", "lane_result"])
def test_s2_d4_reconciled_aspect_miss_refunds_one_attempt(tmp_path, monkeypatch, evidence):
    from PIL import Image

    w = World(tmp_path, stills=("S1",), video=(), needs={}, max_attempts_per_shot=1)
    _flag_on(w)
    unregistered = evidence in ("child_reason", "lane_result")
    child_state = "FAILED_TERMINAL" if unregistered else "REGISTERED"
    monkeypatch.setattr(AP.Ctx, "_children_states", lambda self, jd: [("S1", child_state)])
    monkeypatch.setattr(AP.Ctx, "_children_reasons", lambda self, jd, sid:
                        ["1920x1280, expected 1920x1080 (16:9)"] if evidence == "child_reason" else [])
    run_wave = w.exec_wave

    def run(wave):
        row = run_wave(wave)
        if _take(wave) == 2:
            item = w.state()["stills"]["S1"]
            assert (item["status"], item["attempts"], item["take_index"], item["aspect_redos"]) == ("PENDING", 1, 2, 1)
            return row
        jd = row["job_dir"]
        job = w.film / "takes" / "jobs" / jd
        check = job / "kf_check.json"
        check.unlink()
        if evidence in ("kf_check", "latest_take"):
            take = w.film / "takes" / "S1_v1_t1.png"
            Image.new("RGB", (1920, 1280)).save(take)
            if evidence == "kf_check":
                AP._write_json(check, {"results": [{"shot_id": "S1", "path": str(take), "verdict": "FAIL"}]})
        elif evidence == "lane_result":
            AP._write_json(w.muse / "jobs" / jd / "lane_result.json", {"children": [
                {"slot_id": "S1", "custody": "FAILED_TERMINAL", "reason": "BAD_ASPECT_RATIO: 1920x1280"}
            ]})
        row.update(custody_jobs=[{"job_dir": jd, "ids": ["S1"], "settled": True}])
        return row

    w.exec_wave = run
    out, rc = w.go()
    assert [_take(wave) for wave in _stills_sent(w, "S1")] == [1, 2]
    assert out["code"] == "DONE" and rc == 0
    assert not w.lane_calls


def test_s3_promote_bad_aspect_goes_through_the_same_redo(tmp_path):
    w = World(tmp_path, stills=("S1",), video=(), needs={}, max_attempts_per_shot=1)
    _flag_on(w)
    orig, n = w.muse_cmd, []

    def muse(argv):
        if argv[3] == "lane-design" and argv[5] == "promote" and not n:
            n.append(1)
            w.muse_calls.append(list(argv))
            return 3, json.dumps({"ok": False, "code": "TAKE_REJECTED", "reason": "BAD_ASPECT_RATIO: 1920x1280"})
        return orig(argv)
    w.muse_cmd = muse
    w.go()
    it = w.state()["stills"]["S1"]
    assert len(_stills_sent(w, "S1")) == 2 and it["status"] == "PASS" and it["aspect_redos"] == 1


# -- S5 (D8/D10/D12): a killed run's lease takes the stale close after 2 h, not 48 h; every other check stays --
def _s5_world(tmp_path, monkeypatch, *, flag, holder_pid, age_h=4.0):
    import socket
    import subprocess
    from film_pipeline.agentic import lane_intake as LI
    from test_wp_s_stale_close import _stale_world
    monkeypatch.setattr(LI, "STALE_LIVE_CLOSE_ENABLED", True, raising=False)
    w, now = _stale_world(tmp_path, age_h=age_h)
    job = w.store.find_job(w.job["job_key"])
    if flag:
        (Path(job["muse_film"]) / "story_bible.json").write_text(
            json.dumps({"world_rules": {"lane_stability_v1": True}}), encoding="utf-8")
    if holder_pid == "dead":
        p = subprocess.Popen([sys.executable, "-c", "pass"])
        p.wait()
        holder_pid = p.pid
    with sqlite3.connect(w.broker.db_path) as conn:
        conn.execute("UPDATE leases SET holder = ? WHERE lease_key = ?",
                     (f"{socket.gethostname()}:{holder_pid}:abc123", w.lease_key))
    return w, now, job


def test_s5_a_dead_local_holder_closes_after_two_hours_with_the_flag(tmp_path, monkeypatch):
    from test_wp_s_stale_close import _stale, _lease_state
    w, now, _job = _s5_world(tmp_path, monkeypatch, flag=True, holder_pid="dead")
    out = _stale(w, now)
    assert out["ok"], out.get("reason")
    assert _lease_state(w) == "RELEASED"


@pytest.mark.parametrize("flag,pid", [(False, "dead"), (True, "self")])
def test_s5_without_the_flag_or_with_a_live_holder_the_48_hour_gate_stays(tmp_path, monkeypatch, flag, pid):
    import os
    from test_wp_s_stale_close import _refused
    w, now, _job = _s5_world(tmp_path, monkeypatch, flag=flag, holder_pid=os.getpid() if pid == "self" else pid)
    _refused(w, now, "48")


def test_s5_a_live_autopilot_of_the_film_keeps_the_48_hour_gate(tmp_path, monkeypatch):
    from test_wp_s_stale_close import _refused
    w, now, job = _s5_world(tmp_path, monkeypatch, flag=True, holder_pid="dead")
    fd, refusal = AP._take_lock(Path(job["film_root"]) / "_autopilot" / "autopilot.lock", {"pid": 1})
    try:
        assert refusal is None
        _refused(w, now, "48")
    finally:
        AP._drop_lock(fd)


# -- S2 (D2/D7): design stills before scene keyframes, then one re-plan before the keyframes go --
def _plan_log(w, on_plan=None, rc=0):
    """Record (sends so far, argv) at each ``lane-design plan``; ``on_plan`` may rewrite design_stills.json."""
    calls, orig = [], w.muse_cmd

    def muse(argv):
        if argv[3] == "lane-design" and argv[5] == "plan":
            calls.append((len(w.sent), list(argv)))
            w.muse_calls.append(list(argv))
            if on_plan:
                on_plan(len(calls))
            return rc, json.dumps({"ok": rc == 0, "planned": []} if rc == 0 else {"ok": False, "code": "X"})
        return orig(argv)
    w.muse_cmd = muse
    return calls


def _still_waves(w):
    return [s["wave"]["ids"] for s in w.sent if s["wave"]["kind"] == "stills"]


@pytest.mark.parametrize("flag", [True, False])
def test_s2_scene_keyframes_wait_for_the_design_stills_and_one_replan(tmp_path, flag):
    # ship1 (D2): 30 KF stills went out in the anchors' round with no reference inputs; (D7) no re-plan after promote
    w = World(tmp_path, stills=("ANCHOR_A", "LOC_SHED__wide", "KF_S1", "KF_S2"), video=(), needs={}, wave_size=8)
    if flag:
        _flag_on(w)
    calls = _plan_log(w)
    out, rc = w.go()
    waves = _still_waves(w)
    if flag:
        assert waves[0] == ["ANCHOR_A", "LOC_SHED__wide"] and sorted(sum(waves[1:], [])) == ["KF_S1", "KF_S2"]
        assert len(calls) == 1 and "--group" not in calls[0][1] and calls[0][0] == 1   # after the design wave only
        assert out["code"] == "DONE"
    else:
        assert sorted(waves[0]) == ["ANCHOR_A", "KF_S1", "KF_S2", "LOC_SHED__wide"] and calls == []


def test_s2_an_anchor_named_kf_is_a_design_still_not_a_scene(tmp_path):
    # Codex r2 #8: anchors take their id from the anchor_image stem, so KF_ALMA is possible; the KF_ prefix alone made
    # it a scene and KF_S1 went out beside it with no reference.
    w = World(tmp_path, stills=("KF_ALMA", "KF_S1"), video=(), needs={}, wave_size=8)
    _flag_on(w)
    p = w.muse / "design_stills.json"
    doc = json.loads(p.read_text(encoding="utf-8"))
    for it in doc["items"]:
        if it["shot_id"] == "KF_ALMA":
            it["design_kind"] = "anchor"
    p.write_text(json.dumps(doc), encoding="utf-8")
    _plan_log(w)
    w.go()
    assert _still_waves(w)[:2] == [["KF_ALMA"], ["KF_S1"]]


def test_s2_items_the_replan_adds_join_the_run_before_the_keyframes(tmp_path):
    # ship1 (D7): the re-plan after the anchors emitted 5 new turnaround items
    w = World(tmp_path, stills=("ANCHOR_A", "KF_S1"), video=(), needs={}, wave_size=8)
    _flag_on(w)

    def add_turnaround(n):
        if n == 1:
            doc = json.loads((w.muse / "design_stills.json").read_text(encoding="utf-8"))
            doc["items"].append({"shot_id": "ANCHOR_A__turn", "design_kind": "turnaround", "kf_id": "kf_t",
                                 "compiled_prompt": "p", "aspect_ratio": "16:9", "extra_refs": [],
                                 "design_target": "assets/setups/ANCHOR_A__turn.png"})
            (w.muse / "design_stills.json").write_text(json.dumps(doc), encoding="utf-8")
    calls = _plan_log(w, add_turnaround)
    out, rc = w.go()
    st = w.state()
    assert _still_waves(w) == [["ANCHOR_A"], ["ANCHOR_A__turn"], ["KF_S1"]] and out["code"] == "DONE"
    assert st["planned_added"] == ["ANCHOR_A__turn"] and st["stills"]["ANCHOR_A__turn"]["status"] == "PASS"
    assert len(calls) == 2 and not (st.get("parked") or {}).get("stills")


def test_s2_a_design_still_the_render_cap_takes_does_not_strand_the_keyframes(tmp_path, monkeypatch):
    # Codex r2 #6: the design phase held KF_S1 back for ANCHOR_A, then the render cap capped ANCHOR_A in the same
    # pick: nothing was picked and the run ended with KF_S1 never sent.
    w = World(tmp_path, stills=("ANCHOR_A", "KF_S1"), video=(), needs={}, wave_size=8, max_attempts_per_shot=2)
    _flag_on(w)
    _plan_log(w)
    paid = lambda b: {"shot_id": "ANCHOR_A", "take_index": 1, "batch_id": b, "status": "RESOLVED",  # noqa: E731
                      "reason": "RESULT_RECEIVED"}
    led = {"entries": [{"take_identity": {"shot_id": "ANCHOR_A", "shot_version": 1},
                        "attempts": [paid("b1"), paid("b2")]}]}
    monkeypatch.setattr(lane_ledger, "read_ledger", lambda muse: led)
    w.go()
    st = w.state()
    assert st["stills"]["ANCHOR_A"]["status"] == "CAPPED" and _stills_sent(w, "KF_S1")


@pytest.mark.parametrize("flag", [True, False])
def test_s2_d4_flagged_design_stills_stop_before_sending_keyframes(tmp_path, flag):
    w = World(tmp_path, stills=("CHAR_A", "LOC_SHED__master_plate", "KF_S1"), video=(), needs={}, wave_size=8)
    if flag:
        _flag_on(w)
    w.still_script["CHAR_A"] = ["NOT_RUN"]
    w.still_script["LOC_SHED__master_plate"] = ["UNVERIFIED_BY_DESIGN"]
    out, rc = w.go()
    assert w.state()["stills"]["CHAR_A"]["status"] == "FLAGGED"
    if flag:
        assert (out["code"], rc) == ("STOP_DESIGN_REVIEW", 1)
        assert out["stop_reason"].endswith("CHAR_A,LOC_SHED__master_plate")
        assert _still_waves(w) == [["CHAR_A", "LOC_SHED__master_plate"]]
        assert out["items"]["stills"]["KF_S1"] == "PENDING"
        assert out["final_audit"] is None
    else:
        assert _stills_sent(w, "KF_S1")


def test_s2_a_failing_replan_stops_after_three_tries_and_sends_no_keyframe(tmp_path):
    w = World(tmp_path, stills=("ANCHOR_A", "KF_S1"), video=(), needs={}, wave_size=8)
    _flag_on(w)
    calls = _plan_log(w, rc=3)
    out, rc = w.go()
    assert out["code"] == "STOP_DESIGN_REPLAN" and len(calls) == 3 and _still_waves(w) == [["ANCHOR_A"]]


def test_s2_design_stale_is_refunded_and_replanned_once_then_flagged(tmp_path):
    # ship1b (D7): every KF still failed SPEC_FAILED DESIGN_STALE and was FLAGGED with 0 sends
    w = World(tmp_path, stills=("KF_S1", "KF_S2"), video=(), needs={}, wave_size=8)
    _flag_on(w)
    calls, plain, stale = _plan_log(w), w.exec_wave, {"KF_S1": 1, "KF_S2": 2}

    def exec_wave(wd, prefix="j-"):
        bad = [i for i in wd["ids"] if stale.get(i)]
        if wd["kind"] == "stills" and bad:
            for i in bad:
                stale[i] -= 1
            w.sent.append({"wave": wd, "spec_failed": True})
            return {"state": "FAILED", "account": "A",
                    "reason": "SPEC_FAILED DESIGN_STALE: " + "; ".join(
                        f"{i}: design_stills.json differs from the current planner" for i in bad)}   # lane_plan.py:322
        return plain(wd, prefix)
    w.exec_wave = exec_wave
    out, rc = w.go()
    st = w.state()["stills"]
    assert st["KF_S1"]["status"] == "PASS" and st["KF_S1"]["stale_replans"] == 1 and st["KF_S1"]["attempts"] == 1
    assert st["KF_S2"]["status"] == "FLAGGED" and "DESIGN_STALE" in st["KF_S2"]["reason"]
    assert len(calls) == 1 and "--group" not in calls[0][1]


# -- kill / resume simulation: a run killed mid-round, resumed under the same or a new run_id --
def _resuming_runner(w, kill_after):
    """The fake round runner with the real runner's resume: a wave whose row is in ``<logs_dir>/runner_state.json`` is
    not run again. The process is killed right after the ``kill_after``-th wave send of this process."""
    plain, n = w.run_round, []

    def run_round(plan_path, feed=None):
        plan = json.loads(Path(plan_path).read_text(encoding="utf-8"))
        rs = Path(plan["logs_dir"]) / "runner_state.json"
        done = json.loads(rs.read_text(encoding="utf-8")) if rs.exists() else {}
        plain_exec = w.exec_wave

        def exec_wave(wd, prefix="j-"):
            if wd["wave_id"] in done:
                return done[wd["wave_id"]]
            row = plain_exec(wd, prefix)
            done[wd["wave_id"]] = row
            rs.parent.mkdir(parents=True, exist_ok=True)
            rs.write_text(json.dumps(done), encoding="utf-8")
            n.append(1)
            if kill_after and len(n) == kill_after:
                raise Killed()
            return row
        w.exec_wave = exec_wave
        try:
            return plain(plan_path, feed)
        finally:
            w.exec_wave = plain_exec
    return run_round


@pytest.mark.parametrize("run_id", ["r1", "r2"])
def test_kill_mid_round_then_resume_sends_nothing_twice(tmp_path, run_id):
    w = World(tmp_path, stills=("ANCHOR_A", "LOC_SHED__wide", "KF_S1"), video=("V1",), needs={"V1": ["KF_S1"]},
              wave_size=1, max_attempts_per_shot=2)
    _flag_on(w)
    _plan_log(w)
    with pytest.raises(Killed):
        w.go(run_round=_resuming_runner(w, kill_after=1))
    assert len(w.sent) == 1
    out, rc = w.go(run_id=run_id, run_round=_resuming_runner(w, kill_after=0))
    ids = [i for s in w.sent for i in s["wave"]["ids"]]
    assert out["code"] == "DONE" and sorted(ids) == ["ANCHOR_A", "KF_S1", "LOC_SHED__wide", "V1"]   # one send each
    st = w.state()
    assert all(st["stills"][i]["attempts"] == 1 for i in st["stills"]) and st["video"]["V1"]["attempts"] == 1
    assert not (w.film / "_autopilot" / "r2").exists()   # a new run_id continues the film's one state
    assert _lock_free(w.film / "_autopilot" / "autopilot.lock")
