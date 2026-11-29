"""WP S (iii): one overdue job must not stop the run. With WAVE_SCHEDULER_V1 on the held job never blocks the other shots;
this file pins the two pieces that were still missing: the producer gives up waiting BEFORE the producer_timeout_s kill (a
kill leaves no lane_result.json, so recover-result is NOT_APPLICABLE and the job stays held forever), and a held job that
later clears is consumed so the run ends DONE (not STOP_HELD)."""
from __future__ import annotations

import hashlib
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


# -- Codex r2 R3: the runner writes tree_unconfirmed BEFORE it starts the producer and only the runner clears it, so a
# runner that died in between must not hold a producer that finished on its own for ever. Proof it finished: its pid is
# gone, it wrote lane_result.json for this batch (its last step) and it let go of the batch lock.
def _job_dir(tmp_path, result="j1"):
    jd = tmp_path / "film" / "jobs" / "j1"
    jd.mkdir(parents=True)
    if result:
        (jd / "lane_result.json").write_text(json.dumps({"batch_id": result, "status": "FAILED"}), encoding="utf-8")
    return jd


def _real_entry(jd, **over):
    """What the real runner journals while the producer runs (speed_t: pre-spawn mark, then on_start's pid)."""
    return {"jd_path": str(jd), "producer": True, "tree_unconfirmed": True, "producer_pid": 515151, **over}


def _journals(tmp_path, entry):
    D = tmp_path / "run"
    (D / "round_0").mkdir(parents=True)
    (D / "round_0" / "runner_custody.1.json").write_text(json.dumps(
        {"owner_pid": 9, "entries": [{"jd": "j1", "lease_key": "k1", **entry}]}), encoding="utf-8")
    return D


def _both(D, alive=lambda pid: False):
    return AP._producer_done(D, "j1", alive), AP._journal_holds(D, "j1", alive, producer=True)


def test_a_producer_that_finished_after_its_runner_died_is_done(tmp_path):
    D = _journals(tmp_path, _real_entry(_job_dir(tmp_path)))
    assert _both(D) == (True, False)


@pytest.mark.parametrize("result,over", [
    (None, {}),                                  # no lane_result: it never reached its last step (or was killed)
    ("other-batch", {}),                         # a result of another batch proves nothing
    ("j1", {"producer_pid": 0}),                 # no recorded pid: nothing says which process it was
    ("j1", {"producer_pid": None}),
    ("j1", {"jd_path": ""}),
    ("j1", {"kill_unconfirmed": True}),          # the runner SAW a kill it could not confirm: a person checks
])
def test_a_tree_unconfirmed_entry_stays_held_without_that_proof(tmp_path, result, over):
    D = _journals(tmp_path, _real_entry(_job_dir(tmp_path, result), **over))
    assert _both(D) == (False, True)


def test_a_tree_unconfirmed_entry_stays_held_while_the_producer_pid_is_alive(tmp_path):
    D = _journals(tmp_path, _real_entry(_job_dir(tmp_path)))
    assert _both(D, alive=lambda pid: pid == 515151) == (False, True)


def test_a_tree_unconfirmed_entry_stays_held_while_the_batch_lock_is_held(tmp_path):
    from muse_studio.core import lane_producer as lp
    jd = _job_dir(tmp_path)
    D = _journals(tmp_path, _real_entry(jd))
    with lp.BatchLock(jd.parent.parent, jd.name):
        assert _both(D) == (False, True)
    assert _both(D) == (True, False)


def test_the_unconfirmed_marker_file_still_holds_a_finished_producer(tmp_path):
    D = _journals(tmp_path, _real_entry(_job_dir(tmp_path)))
    (D / "round_0" / f"tree_unconfirmed-{hashlib.sha1(b'k1').hexdigest()[:16]}.flag").write_text("", encoding="utf-8")
    assert _both(D) == (False, True)


# -- Codex r2 R4: a still held at its last attempt is not capped before its reconciled kf-check is read.
def _held_still(w, jd="j-held"):
    def exec_wave(wd, prefix="j-"):
        if wd["kind"] != "stills":
            return type(w).exec_wave(w, wd, prefix)
        w.sent.append({"wave": wd})
        return {"state": "DONE", "account": "A", "job_dir": jd, "children": [(i, "AMBIGUOUS") for i in wd["ids"]]}
    w.exec_wave = exec_wave
    return jd


def _reconciling_lane(w, jd, take):
    def lane_cmd(argv):
        w.lane_calls.append(list(argv))
        if "recover-result" in argv:
            d = w.film / "takes" / "jobs" / jd
            d.mkdir(parents=True, exist_ok=True)
            take.parent.mkdir(parents=True, exist_ok=True)
            take.write_bytes(b"recovered")
            (d / "kf_check.json").write_text(json.dumps({"status": "RUN", "reason": "r", "results": [
                {"slot_id": "S1", "shot_id": "S1", "path": str(take), "verdict": "PASS", "notes": []}]}), "utf-8")
        return 0, "{}"
    return lane_cmd


@pytest.mark.parametrize("ws_on", [False, True])
def test_a_still_held_at_its_last_attempt_takes_its_reconciled_pass(tmp_path, ws_on):
    w = _flag(World(tmp_path, max_attempts_per_shot=1), ws_on)
    jd = _held_still(w)
    n = {"c": 0}

    def custody(j, info):
        if j != jd:
            return True, ""
        n["c"] += 1
        return n["c"] > 1, ""
    w.custody = custody
    out, code = w.go(lane_cmd=_reconciling_lane(w, jd, w.film / "stills" / "S1_late.png"))
    assert (code, out["code"]) == (0, "DONE"), (out, w.attention())
    assert out["items"] == {"stills": {"S1": "PASS"}, "video": {"V1": "PASS"}}


@pytest.mark.parametrize("ws_on", [False, True])
def test_a_still_held_at_its_last_attempt_stays_pending_while_it_is_held(tmp_path, ws_on):
    w = _flag(World(tmp_path, max_attempts_per_shot=1), ws_on)
    jd = _held_still(w)
    w.custody = lambda j, info: (j != jd, "")
    out, code = w.go()
    assert out["code"] == "STOP_HELD" and "S1" in out["held"], out
    assert w.state()["stills"]["S1"]["status"] == "PENDING"      # never CAPPED over an unread result
    assert w.state()["video"]["V1"]["status"] == "PENDING"


# -- Codex r2 R6: no STOP_HELD on hold age alone; the custody is looked at once more first.
def test_a_late_hold_is_checked_once_more_before_the_run_stops(tmp_path):
    w = _flag(World(tmp_path, stills=(), video=("V1",), needs={}, reconcile_settle_s=60, held_max_wait_s=100))
    w.video_script["V1"] = ["LANE_CUSTODY_AMBIGUOUS"]
    checks = []

    def custody(j, info):
        checks.append(w.clock())
        if len(checks) == 1:         # a slow check that began before the limit: the job clears while it runs, and the
            w.clock.t += 45          # next check is not due yet when the run finds nothing else to send
            return False, ""
        w.report["failed_or_missing"] = []
        w.report["passed_clips"]["V1"] = "x.mp4"
        (w.muse / "qc_audit_report.json").write_text(json.dumps(w.report), encoding="utf-8")
        return True, ""
    w.custody = custody
    out, code = w.go()
    assert (code, out["code"]) == (0, "DONE") and not out["held"], (out, checks, w.clock.sleeps)
    assert w.clock.sleeps == [60]


def test_a_late_hold_that_is_still_held_stops_after_that_one_check(tmp_path):
    w = _flag(World(tmp_path, stills=(), video=("V1", "V2"), needs={}, wave_size=1))
    w.video_script["V1"] = ["LANE_CUSTODY_AMBIGUOUS"]
    w.custody = lambda j, info: ("V1" not in (info.get("slots") or []), "")
    out, code = w.go()
    assert out["code"] == "STOP_HELD" and out["held"] == ["V1"]
