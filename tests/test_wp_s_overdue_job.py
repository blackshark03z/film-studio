"""WP S (iii): one overdue job must not stop the run. With WAVE_SCHEDULER_V1 on the held job never blocks the other shots;
this file pins the two pieces that were still missing: the producer gives up waiting BEFORE the producer_timeout_s kill (a
kill leaves no lane_result.json, so recover-result is NOT_APPLICABLE and the job stays held forever), and a held job that
later clears is consumed so the run ends DONE (not STOP_HELD)."""
from __future__ import annotations

import json
import os

import pytest

from film_pipeline.agentic import lane_autopilot as AP
from film_pipeline.agentic import lane_runner as LR
from test_lane_runner import Fake, make_speed_plan, run, wave
from test_wave_scheduler_v1 import World, _flag, _video_sizes


def _producer_env(fake):
    (prod,) = fake.of("pool_runner")
    return prod["env"]


def test_the_producer_wait_is_capped_below_the_kill_timeout(tmp_path):
    fake = Fake()
    run(make_speed_plan(tmp_path, [wave("w1")], accounts=("A",), producer_timeout_s=900), fake)
    cap = int(_producer_env(fake)["MUSE_WAIT_CAP_S"])
    assert 0 < cap < 900 and cap == LR.producer_wait_cap_s(900) == 780


def test_no_cap_without_a_producer_timeout_or_when_the_operator_set_one(tmp_path):
    fake = Fake()
    run(make_speed_plan(tmp_path, [wave("w1")], accounts=("A",)), fake)
    assert "MUSE_WAIT_CAP_S" not in _producer_env(fake)
    fake = Fake()
    run(make_speed_plan(tmp_path, [wave("w1")], accounts=("A",), producer_timeout_s=900,
                        producer_env={"MUSE_WAIT_CAP_S": "123"}), fake)
    assert _producer_env(fake)["MUSE_WAIT_CAP_S"] == "123"


@pytest.mark.parametrize("timeout,submit,wait", [(60, 90, 30), (900, 90, 90)])
def test_the_submit_only_wait_is_capped_below_the_kill_too(tmp_path, monkeypatch, timeout, submit, wait):
    """Codex r2 R5: with async_collect the submit wait (default 90 s) could outlast the kill, which leaves no lane_result."""
    from muse_studio.core.headless_muse_client import HeadlessMuseClient as H
    fake = Fake()
    run(make_speed_plan(tmp_path, [wave("w1")], accounts=("A",), producer_timeout_s=timeout, async_collect=True,
                        submit_wait_s=submit), fake)
    env = _producer_env(fake)
    for k in ("MUSE_VIDEO_TIMEOUT_S", "MUSE_KF_TIMEOUT_S", "MUSE_WAIT_CAP_S"):
        monkeypatch.delenv(k, raising=False)
        if env.get(k):
            monkeypatch.setenv(k, env[k])
    assert H.compute_adaptive_timeout(6) == H.compute_adaptive_timeout(4, False) == wait < timeout


@pytest.mark.parametrize("timeout,cap", [(60, 30),(30, 15), (200, 100), (900, 780), (2700, 2430), (10, 5), (1, 1)])
def test_cap_leaves_the_producer_time_to_write_its_own_result(timeout, cap):
    assert LR.producer_wait_cap_s(timeout) == cap


def test_the_muse_client_wait_never_outlasts_the_cap(monkeypatch):
    from muse_studio.core.headless_muse_client import HeadlessMuseClient as H
    for k in ("MUSE_VIDEO_TIMEOUT_S", "MUSE_KF_TIMEOUT_S", "MUSE_WAIT_CAP_S"):
        monkeypatch.delenv(k, raising=False)
    assert H.compute_adaptive_timeout(6) == 1740 and H.compute_adaptive_timeout(4, False) == 780
    monkeypatch.setenv("MUSE_WAIT_CAP_S", "100")
    assert H.compute_adaptive_timeout(6) == 100 and H.compute_adaptive_timeout(4, False) == 100
    monkeypatch.setenv("MUSE_VIDEO_TIMEOUT_S", "900")   # the operator override is capped too
    assert H.compute_adaptive_timeout(6) == 100
    monkeypatch.setenv("MUSE_WAIT_CAP_S", "5000")        # a cap above the wait changes nothing
    assert H.compute_adaptive_timeout(6) == 900
    monkeypatch.setenv("MUSE_WAIT_CAP_S", "abc")
    assert H.compute_adaptive_timeout(6) == 900


def test_a_held_overdue_job_that_later_clears_ends_the_run_done_with_the_rest_passed(tmp_path):
    w = _flag(World(tmp_path, stills=(), video=("V1", "V2", "V3"), needs={}, wave_size=1))
    w.video_script["V1"] = ["LANE_CUSTODY_AMBIGUOUS"]
    seen = {"n": 0}

    def custody(jd, info):
        if "V1" in (info.get("slots") or []):
            seen["n"] += 1
            return seen["n"] > 2, ""
        return True, ""
    w.custody = custody

    def lane_cmd(argv):
        w.lane_calls.append(list(argv))
        if "pool_runner" in argv[2] and "recover-result" in argv:
            w.report["failed_or_missing"] = [x for x in w.report["failed_or_missing"] if x.get("shot_id") != "V1"]
            w.report["passed_clips"]["V1"] = "x.mp4"
            (w.muse / "qc_audit_report.json").write_text(json.dumps(w.report), encoding="utf-8")
            return 0, "{}"
        return 0, "{}"
    out, code = w.go(lane_cmd=lane_cmd)
    sent = [i for x in _video_sizes(w) for i in x]
    assert sent.count("V1") == 1                                            # never resent over the held slot
    assert (code, out["code"]) == (0, "DONE") and not out["held"], out
    assert w.state()["video"]["V2"]["status"] == "PASS" and w.state()["video"]["V3"]["status"] == "PASS"
    assert any("--reconcile-late-result" in c for c in w.lane_calls)


def test_an_overdue_producer_exits_with_its_own_lane_result_before_the_kill(tmp_path, monkeypatch):
    """The stop itself: a render that outlasts producer_timeout_s. The stand-in producer waits as long as the real Muse
    client would in the env the runner gave it; past the kill time it dies and writes nothing."""
    from muse_studio.core.headless_muse_client import HeadlessMuseClient as H
    for k in ("MUSE_VIDEO_TIMEOUT_S", "MUSE_KF_TIMEOUT_S", "MUSE_WAIT_CAP_S"):
        monkeypatch.delenv(k, raising=False)
    kill_after = 900
    jd = tmp_path / "jobs" / "job-w1"
    jd.mkdir(parents=True)

    class OverdueProducer(Fake):
        def __call__(self, argv, cwd, env, stdin_text, err_path):
            rc, out = super().__call__(argv, cwd, env, stdin_text, err_path)
            if argv[2] != "muse_studio.pool_runner":
                return rc, out
            with monkeypatch.context() as m:
                if env.get("MUSE_WAIT_CAP_S"):
                    m.setenv("MUSE_WAIT_CAP_S", env["MUSE_WAIT_CAP_S"])
                waits = H.compute_adaptive_timeout(6)
            if waits >= kill_after:
                return LR.EXIT_PRODUCER_TIMEOUT, ""   # killed mid-wait: no lane_result, never reconcilable
            (jd / "lane_result.json").write_text('{"status": "FAILED", "reason": "SUBMITTED_NO_RESULT"}', "utf-8")
            return 1, ""
    fake = OverdueProducer()
    fake.jobs_root = str(tmp_path / "jobs")
    run(make_speed_plan(tmp_path, [wave("w1")], accounts=("A",), producer_timeout_s=kill_after), fake)
    assert (jd / "lane_result.json").is_file()


# -- Codex r1 H4: the autopilot runs the lane runner in its own process, so a journal that runner left behind is owned by
# the autopilot's own (live) pid. By the time custody is checked the runner has joined all its threads.
def _own_journal(tmp_path, **entry):
    D = tmp_path / "run"
    (D / "round_1").mkdir(parents=True)
    (D / "round_1" / f"runner_custody.{os.getpid()}.json").write_text(json.dumps(
        {"owner_pid": os.getpid(), "entries": [{"jd": "j1", "lease_key": "k1", **entry}]}), encoding="utf-8")
    return D


@pytest.mark.parametrize("ws_on", [False, True])
@pytest.mark.parametrize("entry,holds", [
    ({"producer_pid": 0}, False),                              # the producer is gone: a leftover, not custody
    ({"producer_pid": 424242}, True),                          # the producer still runs
    ({"producer_pid": 0, "tree_unconfirmed": True}, True),     # its tree kill was never confirmed
])
def test_a_journal_of_this_process_holds_only_while_the_producer_may_run(tmp_path, ws_on, entry, holds):
    D = _own_journal(tmp_path, **entry)
    alive = lambda pid: pid in (os.getpid(), 424242)   # noqa: E731
    assert AP._journal_holds(D, "j1", alive, producer=ws_on) is holds


def test_a_journal_of_another_live_process_still_holds(tmp_path):
    D = tmp_path / "run"
    (D / "round_0").mkdir(parents=True)
    (D / "round_0" / "runner_custody.9.json").write_text(json.dumps(
        {"owner_pid": 9, "entries": [{"jd": "j1", "producer_pid": 0}]}), encoding="utf-8")
    assert AP._journal_holds(D, "j1", lambda pid: pid == 9) is True


# -- Codex r1 H5: a producer that outlived its runner leaves the job ADMITTED. The --reconcile-* flags only decide an
# AMBIGUOUS job, so somebody has to run the plain intake once the producer is provably gone.
@pytest.mark.parametrize("entry,owner,done", [
    ({"producer_pid": 0}, 9, True),                            # dead runner, producer gone
    ({"producer_pid": 0}, "self", True),                       # this process's joined runner
    ({"producer_pid": 424242}, 9, False),                      # producer alive
    ({"producer_pid": 0, "tree_unconfirmed": True}, 9, False),
    ({"producer_pid": 0}, 7, False),                           # another live runner owns it
])
def test_producer_done_only_when_nothing_can_still_send(tmp_path, entry, owner, done):
    D = tmp_path / "run"
    (D / "round_0").mkdir(parents=True)
    (D / "round_0" / "runner_custody.1.json").write_text(json.dumps(
        {"owner_pid": os.getpid() if owner == "self" else owner,
         "entries": [{"jd": "j1", "lease_key": "k1", **entry}]}), encoding="utf-8")
    alive = lambda pid: pid in (os.getpid(), 424242, 7)   # noqa: E731
    assert AP._producer_done(D, "j1", alive) is done
    assert AP._producer_done(D, "other", alive) is False       # no journal entry: nothing is known


def test_a_held_job_left_admitted_by_a_dead_runner_gets_the_plain_intake(tmp_path, monkeypatch):
    w = _flag(World(tmp_path, stills=(), video=("V1", "V2"), needs={}, wave_size=1))
    w.video_script["V1"] = ["LANE_CUSTODY_AMBIGUOUS"]
    job = {"state": "ADMITTED"}
    monkeypatch.setattr(AP.Ctx, "_job_state", lambda self, jd: job["state"], raising=False)

    def plain(argv):
        return "intake" in argv and not any(str(a).startswith("--reconcile") for a in argv)

    def custody(jd, info):
        if "V1" not in (info.get("slots") or []):
            return True, ""
        folder = w.film / "_autopilot" / "r1" / "round_0"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "runner_custody.1.json").write_text(json.dumps(
            {"owner_pid": 1, "entries": [{"jd": jd, "producer_pid": 0}]}), encoding="utf-8")
        return job["state"] != "ADMITTED", "JOB_NOT_SETTLED"
    w.custody = custody

    def lane_cmd(argv):
        w.lane_calls.append(list(argv))
        if plain(argv):
            job["state"] = "REGISTERED"
            w.report["failed_or_missing"] = [x for x in w.report["failed_or_missing"] if x.get("shot_id") != "V1"]
            w.report["passed_clips"]["V1"] = "x.mp4"
            (w.muse / "qc_audit_report.json").write_text(json.dumps(w.report), encoding="utf-8")
        return 0, "{}"
    out, code = w.go(lane_cmd=lane_cmd)
    assert sum(plain(c) for c in w.lane_calls) == 1, w.lane_calls
    assert (code, out["code"]) == (0, "DONE") and not out["held"], out
    assert [i for x in _video_sizes(w) for i in x].count("V1") == 1
