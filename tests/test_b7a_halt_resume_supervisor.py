"""B7a (AFP side): intake resumes a not-published Muse halt, the supervisor stop-all on HALT_PENDING_UNWRITTEN, and
AFP `halt clear` also clearing the Muse halt (contract `afp-muse-lane/1` s7.4, s11, s14 Round B halt).

Everything is fake or scratch: the Muse child runner, the lane stopper, the process lister / killer and the Muse
clear-halt child are all injected, so no test starts a child process, kills a process, opens a browser or touches the
real state (the isolation plugin gives each test its own AFP_STATE_DIR, AFP_HALT_FILE and MUSE_HALT_FILE). The Muse
side of the two new commands is in `src/muse_studio/tests/test_b7a_halt_resume_muse.py`.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from film_pipeline import cli
from film_pipeline.agentic import lane_intake as LI
from film_pipeline.agentic import lane_supervisor as LS
from film_pipeline.production import halt as H
from s2_lite_support import make_world

PUBLISHED_LINE = '{"halt_publication": "PUBLISHED"}'
OK_STOP = {"matched": [], "killed": [], "failed": [], "error": ""}


class Runner:
    """A fake MuseRunner: records every call; ``halt-resume`` publishes (writes the Muse halt file) or fails."""

    def __init__(self, code: int = 0, tail: str = PUBLISHED_LINE, raises: bool = False, order: list | None = None):
        self.calls: list[tuple[str, Path]] = []
        self.code, self.tail, self.raises, self.order = code, tail, raises, order if order is not None else []

    def resumes(self) -> list[Path]:
        return [p for op, p in self.calls if op == "halt-resume"]

    def __call__(self, op: str, path: Path):
        self.calls.append((op, Path(path)))
        if op != "halt-resume":
            return 1, "not run in this test"
        self.order.append("resume")
        if self.raises:
            raise RuntimeError("runner exploded")
        if self.code == 0:
            H.muse_halt_path().parent.mkdir(parents=True, exist_ok=True)
            H.muse_halt_path().write_text('{"reason": "BLOCKED"}', encoding="utf-8")
        return self.code, self.tail


class Stopper:
    def __init__(self, result=None, raises: bool = False, order: list | None = None):
        self.reasons: list[str] = []
        self.result = OK_STOP if result is None else result
        self.raises, self.order = raises, order if order is not None else []

    def __call__(self, reason: str):
        self.reasons.append(reason)
        self.order.append("stop")
        if self.raises:
            raise RuntimeError("stopper exploded")
        return self.result


def world(tmp_path, publication: str):
    w = make_world(tmp_path, n=1)
    w.clean_run()
    w.write_lane_result([w.lane_child(0)], status="HALTED", halt_publication=publication)
    return w


def intake(w, runner, stopper=None, **kw):
    return LI.intake_job(w.job["job_key"], store=w.store, broker_db=w.broker.db_path, muse_runner=runner,
                         lane_stopper=stopper or Stopper(), **kw)


def events(w, kind: str | None = None, state: str | None = None):
    return [e for e in w.store.events(job_key=w.job["job_key"])
            if (kind is None or e["kind"] == kind) and (state is None or e["state"] == state)]


def alarms(w):
    return [e["state"] for e in events(w, "ALARM")]


# ---- (a) intake resumes the not-published Muse halt -------------------------------------------------------------------
def test_intake_resumes_the_pending_publication_once(tmp_path):
    w = world(tmp_path, "HALT_PUBLICATION_PENDING")
    runner, stopper = Runner(), Stopper()
    assert not H.muse_halt_path().exists()
    out = intake(w, runner, stopper, lane_exit_code=4)
    assert out["post"]["halt_set"] is True and H.is_halted()
    assert "MUSE_HALT_PUBLICATION_PENDING" in alarms(w)
    reason = events(w, "ALARM", "MUSE_HALT_PUBLICATION_PENDING")[0]["reason"]
    assert "intake resumes the publication" in reason and "Owner reviews" in reason
    assert len(runner.resumes()) == 1 and runner.resumes()[0].resolve() == w.job_dir.resolve()
    assert out["post"]["halt_resume"] == "PUBLISHED"
    assert [e["state"] for e in events(w, "HALT_PUBLICATION_RESUMED")] == ["PUBLISHED"]
    assert "HALT_RESUME_FAILED" not in alarms(w) and stopper.reasons == []   # PENDING never stops the lanes
    assert H.read_muse_halt() is not None and H.muse_halt_path().is_file()


def test_a_later_intake_that_finds_the_muse_halt_does_nothing(tmp_path):
    w = world(tmp_path, "HALT_PUBLICATION_PENDING")
    first = Runner()
    intake(w, first, lane_exit_code=4)
    assert len(first.resumes()) == 1 and H.muse_halt_path().is_file()
    second = Runner()
    out = intake(w, second)   # job already intaken: only the post-commit steps run again
    assert second.resumes() == [] and out["post"]["halt_resume"] == "ALREADY_HALTED"
    assert len(events(w, "HALT_PUBLICATION_RESUMED")) == 1 and "HALT_RESUME_FAILED" not in alarms(w)


def test_a_failed_resume_is_an_alarm_not_a_crash_and_the_next_intake_retries(tmp_path):
    w = world(tmp_path, "HALT_PUBLICATION_PENDING")
    bad = Runner(code=4, tail='{"halt_publication": "HALT_PUBLICATION_PENDING"}')
    out = intake(w, bad, lane_exit_code=4)
    assert out["post"]["halt_resume"] == "FAILED" and H.is_halted()
    assert alarms(w).count("HALT_RESUME_FAILED") == 1
    assert "exit 4" in events(w, "ALARM", "HALT_RESUME_FAILED")[0]["reason"]
    assert events(w, "HALT_PUBLICATION_RESUMED") == []
    good = Runner()
    assert intake(w, good)["post"]["halt_resume"] == "PUBLISHED" and len(good.resumes()) == 1


def test_a_runner_exception_is_a_failed_resume_never_a_crashed_intake(tmp_path):
    w = world(tmp_path, "HALT_PUBLICATION_PENDING")
    out = intake(w, Runner(raises=True), lane_exit_code=4)
    assert out["post"]["halt_resume"] == "FAILED" and H.is_halted()
    assert "HALT_RESUME_FAILED" in alarms(w)
    assert "runner exploded" in events(w, "ALARM", "HALT_RESUME_FAILED")[0]["reason"]


def test_an_unconfigured_muse_halt_path_is_not_configured_plus_an_alarm(tmp_path, monkeypatch):
    w = world(tmp_path, "HALT_PUBLICATION_PENDING")
    monkeypatch.delenv("MUSE_HALT_FILE")
    runner = Runner()
    out = intake(w, runner, lane_exit_code=4)
    assert out["post"]["halt_resume"] == "NOT_CONFIGURED" and runner.resumes() == []
    assert "HALT_RESUME_FAILED" in alarms(w) and H.is_halted()


def test_published_never_resumes_or_stops_anything(tmp_path):
    w = world(tmp_path, "PUBLISHED")
    runner, stopper = Runner(), Stopper()
    out = intake(w, runner, stopper, lane_exit_code=4)
    assert runner.resumes() == [] and stopper.reasons == [] and "halt_resume" not in out["post"]
    assert "lanes_stopped" not in out["post"] and not [a for a in alarms(w) if a.startswith(("MUSE_", "HALT_", "LANE_"))]


def test_halt_resume_is_skipped_when_the_muse_steps_are_off(tmp_path):
    w = world(tmp_path, "HALT_PUBLICATION_PENDING")
    runner = Runner()
    out = intake(w, runner, lane_exit_code=4, run_muse_steps=False)
    assert runner.calls == [] and "halt_resume" not in out["post"]


def test_run_muse_cli_halt_resume_argv_and_bounded_timeout(monkeypatch, tmp_path):
    seen = {}

    def fake_run(argv, **kw):
        seen.update(argv=argv, timeout=kw["timeout"])
        return SimpleNamespace(returncode=0, stdout=PUBLISHED_LINE + "\n", stderr="")

    monkeypatch.setattr(LI.subprocess, "run", fake_run)
    assert LI.run_muse_cli("halt-resume", tmp_path) == (0, PUBLISHED_LINE)
    assert seen["argv"] == [sys.executable, "-m", "muse_studio.cli", "halt-resume", "--job-dir", str(tmp_path)]
    assert seen["timeout"] <= LI.HALT_RESUME_TIMEOUT_S < LI.STEP_TIMEOUT_S


def test_run_muse_cli_start_failure_is_exit_minus_one(monkeypatch, tmp_path):
    def boom(argv, **kw):
        raise OSError("no python")

    monkeypatch.setattr(LI.subprocess, "run", boom)
    code, tail = LI.run_muse_cli("halt-resume", tmp_path)
    assert code == -1 and "no python" in tail


# ---- (b) supervisor stop-all on HALT_PENDING_UNWRITTEN ----------------------------------------------------------------
def test_unwritten_stops_the_lanes_once_before_the_resume(tmp_path):
    w = world(tmp_path, "HALT_PENDING_UNWRITTEN")
    order: list[str] = []
    runner, stopper = Runner(order=order), Stopper({"matched": [11, 12], "killed": [11, 12], "failed": [], "error": ""},
                                                   order=order)
    out = intake(w, runner, stopper, lane_exit_code=4)
    assert out["post"]["halt_set"] is True and H.is_halted()
    assert len(stopper.reasons) == 1 and "HALT_PENDING_UNWRITTEN" in stopper.reasons[0]
    assert order == ["stop", "resume"]   # after the AFP halt, before the halt-resume
    done = events(w, "LANES_TERMINATED")
    assert len(done) == 1 and json.loads(done[0]["payload"])["matched"] == 2 and json.loads(done[0]["payload"])["killed"] == 2
    assert out["post"]["lanes_stopped"]["killed"] == 2 and "LANE_STOP_FAILED" not in alarms(w)
    again = intake(w, Runner(), stopper)   # a re-run: LANES_TERMINATED exists, the stopper is not called again
    assert len(stopper.reasons) == 1 and again["post"]["lanes_stopped"] == "ALREADY_TERMINATED"
    assert len(events(w, "LANES_TERMINATED")) == 1


@pytest.mark.parametrize("name", ["HALT_PUBLICATION_PENDING", "PUBLISHED"])
def test_pending_and_published_never_call_the_stopper(tmp_path, name):
    w = world(tmp_path, name)
    stopper = Stopper()
    intake(w, Runner(), stopper, lane_exit_code=4)
    assert stopper.reasons == []


def test_a_failed_stop_is_an_alarm_and_the_next_intake_tries_again(tmp_path):
    w = world(tmp_path, "HALT_PENDING_UNWRITTEN")
    failing = Stopper({"matched": [7], "killed": [], "failed": [{"pid": 7, "error": "access denied"}], "error": ""})
    out = intake(w, Runner(), failing, lane_exit_code=4)
    assert "LANE_STOP_FAILED" in alarms(w) and events(w, "LANES_TERMINATED") == []
    assert out["post"]["lanes_stopped"]["failed"] == [{"pid": 7, "error": "access denied"}]
    ok = Stopper()
    intake(w, Runner(), ok)
    assert len(ok.reasons) == 1 and len(events(w, "LANES_TERMINATED")) == 1


def test_a_stopper_exception_is_an_alarm_not_a_crash(tmp_path):
    w = world(tmp_path, "HALT_PENDING_UNWRITTEN")
    out = intake(w, Runner(), Stopper(raises=True), lane_exit_code=4)
    assert "LANE_STOP_FAILED" in alarms(w) and out["post"]["lanes_stopped"]["error"].startswith("RuntimeError")
    assert H.is_halted()


# ---- the supervisor module itself -------------------------------------------------------------------------------------
LANE_A = r'"C:\py\python.exe" -m muse_studio.pool_runner run --batch-request D:\x\batch_request.json'
LANE_B = r"python.exe -m muse_studio.pool_runner --account a --batch-request E:\y\batch_request.json"


def test_stop_all_matches_only_lane_command_lines_and_excludes_self_and_parent():
    procs = [(100, LANE_A), (101, LANE_B),
             (102, "python -m muse_studio.cli qc-audit D:\\film"),                       # not a lane
             (103, "python -m other_tool.pool_runner --batch-request z.json"),           # not Muse
             (104, "python -m muse_studio.pool_runner run-keyframes"),                   # no --batch-request
             (106, "python.exe -m other_tool.pool_runner --batch-request D:\muse_studio\batch_request.json"),
             (107, "python -c \"import muse_studio.pool_runner\" --batch-request x.json"),  # -c code, not a lane
             (108, "python D:\muse_studio\pool_runner.py videos --batch-request x.json"),  # script path
             (109, "python -m muse_studio.cli videos --note muse_studio.pool_runner --batch-request x"),
             (500, LANE_A), (501, LANE_B), (105, "")]                                    # self, parent, empty
    killed: list[int] = []
    res = LS.stop_all_muse_lanes("why", list_procs=lambda: procs, kill=lambda pid: killed.append(pid) or (True, ""),
                                 self_pids=[500, 501])
    assert res == {"matched": [100, 101], "killed": [100, 101], "failed": [], "error": ""} and killed == [100, 101]


def test_stop_all_defaults_to_this_process_and_its_parent():
    procs = [(os.getpid(), LANE_A), (os.getppid(), LANE_B), (9001, LANE_A)]
    res = LS.stop_all_muse_lanes("why", list_procs=lambda: procs, kill=lambda pid: True)
    assert res["matched"] == [9001] and res["killed"] == [9001]


def test_stop_all_records_a_kill_failure_and_keeps_going():
    def kill(pid):
        if pid == 2:
            return False, "Access is denied"
        if pid == 3:
            raise OSError("taskkill vanished")
        return True, ""

    res = LS.stop_all_muse_lanes("why", list_procs=lambda: [(1, LANE_A), (2, LANE_A), (3, LANE_B)], kill=kill,
                                 self_pids=[])
    assert res["matched"] == [1, 2, 3] and res["killed"] == [1] and res["error"] == ""
    assert res["failed"] == [{"pid": 2, "error": "Access is denied"}, {"pid": 3, "error": "OSError: taskkill vanished"}]


def test_stop_all_never_raises_on_a_lister_failure():
    def broken():
        raise OSError("powershell missing")

    res = LS.stop_all_muse_lanes("why", list_procs=broken, kill=lambda pid: pytest.fail("nothing to kill"))
    assert res["matched"] == [] and "powershell missing" in res["error"]


def test_the_default_lister_and_killer_refuse_under_pytest_and_touch_nothing(monkeypatch):
    assert os.environ.get("PYTEST_CURRENT_TEST")

    def forbidden(*a, **k):
        raise AssertionError("a process was started or killed under pytest")

    monkeypatch.setattr(LS.subprocess, "run", forbidden)
    res = LS.stop_all_muse_lanes("why")
    assert res == {"matched": [], "killed": [], "failed": [], "error": "refused under pytest"}
    assert LS.default_kill(4242) == (False, "refused under pytest")
    # a fake lister with the DEFAULT killer: the kill is refused and recorded, never run
    mixed = LS.stop_all_muse_lanes("why", list_procs=lambda: [(4242, LANE_A)], self_pids=[])
    assert mixed["matched"] == [4242] and mixed["killed"] == [] and mixed["failed"][0]["pid"] == 4242
    assert mixed["failed"][0]["error"] == "refused under pytest"


# ---- (c) AFP `halt clear` also clears the Muse halt -------------------------------------------------------------------
def _clear_argv(*extra: str):
    return ["halt", "clear", "--by", "human:owner", "--reason", "reviewed", *extra]


def _run(capsys, argv):
    code = cli.main(argv)
    return code, json.loads(capsys.readouterr().out)


def test_halt_clear_clears_the_muse_halt_after_the_afp_clear(capsys, monkeypatch):
    H.set_halt("stop", source="test")
    seen = []
    monkeypatch.setattr(cli, "_muse_clear_halt", lambda: seen.append(H.is_halted()) or (True, ""))
    code, out = _run(capsys, _clear_argv())
    assert code == 0 and out["ok"] is True and out["muse_cleared"] is True and "muse_error" not in out
    assert seen == [False]   # called once, after the AFP halt was cleared (its locks released)
    assert not H.is_halted()


def test_halt_clear_refused_by_afp_never_attempts_the_muse_clear(capsys, monkeypatch):
    H.set_halt("stop", source="test")
    H.pending_dir().mkdir(parents=True, exist_ok=True)
    (H.pending_dir() / "m1.json").write_text('{"provider": "muse", "reason": "captcha"}', encoding="utf-8")
    monkeypatch.setattr(cli, "_muse_clear_halt", lambda: pytest.fail("the Muse clear must not run"))
    code, out = _run(capsys, _clear_argv())
    assert code == 1 and out["ok"] is False and "pending" in out["error"] and H.is_halted()
    assert (H.pending_dir() / "m1.json").is_file()


def test_halt_clear_when_not_halted_never_attempts_the_muse_clear(capsys, monkeypatch):
    monkeypatch.setattr(cli, "_muse_clear_halt", lambda: pytest.fail("the Muse clear must not run"))
    code, out = _run(capsys, _clear_argv())
    assert code == 1 and out["ok"] is False


@pytest.mark.parametrize("how", ["returns_false", "raises"])
def test_a_failed_muse_clear_exits_non_zero_and_says_the_muse_halt_is_still_set(capsys, monkeypatch, how):
    H.set_halt("stop", source="test")

    def fake():
        if how == "raises":
            raise OSError("child did not start")
        return False, "muse clear-halt exit 1: lock busy"

    monkeypatch.setattr(cli, "_muse_clear_halt", fake)
    code, out = _run(capsys, _clear_argv())
    assert code == 1 and out["ok"] is False and out["muse_cleared"] is False
    assert "STILL SET" in out["muse_error"] and not H.is_halted()   # the AFP clear itself stands


def test_halt_clear_without_a_muse_halt_path_does_not_touch_muse(capsys, monkeypatch):
    H.set_halt("stop", source="test")
    monkeypatch.delenv("MUSE_HALT_FILE")
    monkeypatch.setattr(cli, "_muse_clear_halt", lambda: pytest.fail("the Muse clear must not run"))
    code, out = _run(capsys, _clear_argv())
    assert code == 0 and out["ok"] is True and "muse_cleared" not in out


def test_run_muse_clear_halt_child_result_handling(monkeypatch):
    def with_(code, out="", err=""):
        monkeypatch.setattr(LI.subprocess, "run", lambda argv, **kw: (seen.update(argv=argv),
                            SimpleNamespace(returncode=code, stdout=out, stderr=err))[1])

    seen: dict = {}
    with_(0, '{"cleared": true}\n')
    assert LI.run_muse_clear_halt() == (True, "")
    assert seen["argv"] == [sys.executable, "-m", "muse_studio.cli", "clear-halt"]
    with_(0, '{"cleared": false}\n')
    assert LI.run_muse_clear_halt() == (True, "")   # nothing was set: the Muse halt is not there either
    with_(1, '{"cleared": false, "error": "OSError: lock busy"}\n')
    ok, why = LI.run_muse_clear_halt()
    assert not ok and "exit 1" in why and "lock busy" in why
    with_(0, "garbage\n")
    assert not LI.run_muse_clear_halt()[0]

    def boom(argv, **kw):
        raise subprocess.TimeoutExpired(argv, 1)

    monkeypatch.setattr(LI.subprocess, "run", boom)
    assert not LI.run_muse_clear_halt()[0]


def test_is_muse_lane_matches_the_real_lane_argv_with_spaced_paths():
    import subprocess as _sp
    argv = [r"D:\film work\_rt\tag.venv\Scripts\python.exe", "-X", "utf8", "-m", "muse_studio.pool_runner", "videos",
            "--batch-request", r"D:\AI FILM MAKER\job dir\batch_request.json", "--account", "a1"]
    assert LS.is_muse_lane(_sp.list2cmdline(argv))
    assert not LS.is_muse_lane(_sp.list2cmdline(argv[:3] + ["-m", "muse_studio.pool_runnerx"] + argv[5:]))
    assert not LS.is_muse_lane('python -m muse_studio.pool_runner "unterminated')


@pytest.mark.parametrize("cmd", [
    'python.exe "-cimport time; time.sleep(600)" -m muse_studio.pool_runner --batch-request x.json',
    'python.exe -Bcpass -m muse_studio.pool_runner --batch-request x.json',
    'python.exe -Icpass -m muse_studio.pool_runner --batch-request x.json',
    'python.exe -- -m muse_studio.pool_runner --batch-request x.json',
    'python.exe --check-hash-based-pycs never -m muse_studio.pool_runner --batch-request x.json',
    'python.exe -X "review=\\" -m muse_studio.pool_runner --batch-request x" -c "import time"',
    'python.exe -X "a=\\\\\\" -m muse_studio.pool_runner --batch-request x" -c pass',
])
def test_is_muse_lane_refuses_code_mode_and_unknown_options(cmd):
    assert not LS.is_muse_lane(cmd)


def test_is_muse_lane_accepts_allowlisted_flags_before_m():
    assert LS.is_muse_lane("python.exe -B -u -Xutf8 -W ignore -IB -m muse_studio.pool_runner videos --batch-request x")


_TRICKY = [
    r'python.exe -X "review=\" -m muse_studio.pool_runner --batch-request x" -c "print(1)"',
    r'python.exe -X "a=\\\" -m muse_studio.pool_runner --batch-request x" -c "print(1)"',
    r'python.exe -X "a=b c" -c "print(1)" -m muse_studio.pool_runner --batch-request x',
    r'python.exe -X utf8 -c "print(1)" "x\"y" --batch-request "D:\a b\c.json"',
]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows argv rules")
@pytest.mark.parametrize("cmd", _TRICKY)
def test_split_command_line_equals_what_a_real_python_child_sees(cmd):
    """The parser must agree with the interpreter itself: run a harmless child (`-c` prints its argv) with the exact
    command line and compare. Our split of [python, options..., -c, code, args...] must give the same program args."""
    import subprocess as _sp
    exe = sys.executable
    line = cmd.replace("python.exe", _sp.list2cmdline([exe]), 1).replace(
        '"print(1)"', '"import sys,json; print(json.dumps(sys.argv[1:]))"')
    out = _sp.run(line, capture_output=True, text=True, timeout=60, check=True).stdout.strip()
    child_args = __import__("json").loads(out)
    ours = LS._split_command_line(line)
    code_at = ours.index("-c")
    assert ours[code_at + 2:] == child_args
    assert not LS.is_muse_lane(line)
