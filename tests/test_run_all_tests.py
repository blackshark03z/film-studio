"""M3 step 5: the pieces of `tools/run_all_tests.py` that guard the run (lint, canary, lock, verdicts)."""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("_run_all_tests_under_test", REPO / "tools" / "run_all_tests.py")
runner = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(runner)


def test_lint_flags_os_system_spawn_and_exec(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "REPO", tmp_path)
    bad = tmp_path / "test_bad.py"
    bad.write_text("import os\nos.system('x')\nos.spawnl(0, 'a')\nos.execv('a', [])\n"
                   "from os import system as s\nos.path.join('a')\n", encoding="utf-8")
    found = runner.lint_test_file(bad)
    assert len(found) == 4 and any("os.system" in f for f in found) and any("from os import system" in f for f in found)
    good = tmp_path / "test_good.py"
    good.write_text("import os, subprocess\nsubprocess.run(['x'])\nos.environ.get('A')\n", encoding="utf-8")
    assert runner.lint_test_file(good) == []


def test_the_repo_test_files_pass_the_lint():
    assert runner.lint_tests() == []


def test_canary_snapshot_stats_only_and_detects_changes(tmp_path):
    halt, pending, absent = tmp_path / "production_halt.json", tmp_path / "halt_pending", tmp_path / "lane_leases.json"
    halt.write_text("{}", encoding="utf-8")
    pending.mkdir()
    before = runner.snapshot([halt, pending, absent])
    assert before[str(absent)] == "absent"
    assert runner.canary_changes(before, runner.snapshot([halt, pending, absent])) == []
    (pending / "lane-1.json").write_text("{}", encoding="utf-8")
    halt.write_text('{"halted": true}', encoding="utf-8")
    absent.write_text("{}", encoding="utf-8")
    changed = runner.canary_changes(before, runner.snapshot([halt, pending, absent]))
    assert len(changed) == 3


def test_canary_list_names_the_production_files_and_never_the_accounts_or_profiles():
    names = {p.name for p in runner.canary_paths()}
    assert {"production_halt.json", "halt_pending", "lease_pool.sqlite3", "allocator_owner.json", "muse_halt.json",
            "lane_leases.json"} <= names
    assert not any(n.startswith("accounts") or n == "profiles" for n in names)


def test_second_runner_is_refused_while_the_lock_is_held(tmp_path):
    lock = tmp_path / "runner.lock"  # not the real lock: the runner that runs this suite holds that one
    first = runner.acquire_lock(lock)
    assert first is not None
    try:
        assert runner.acquire_lock(lock) is None
    finally:
        first.close()
    again = runner.acquire_lock(lock)
    assert again is not None
    again.close()


def test_verdicts():
    ok = {"rc": 0, "failed": [], "errors": []}
    known = {"rc": 1, "failed": sorted(runner.KNOWN_ENV_FAILURES), "errors": []}
    other = {"rc": 1, "failed": [*sorted(runner.KNOWN_ENV_FAILURES), "tests/test_x.py::test_y"], "errors": []}
    assert runner.judge(ok, False, False) == "ok"
    assert runner.judge(known, False, False) == "fail"          # strict by default
    assert runner.judge(known, True, False) == "known-env"
    assert runner.judge(other, True, False) == "fail"            # anything else still fails the run
    assert runner.judge({"rc": 5, "failed": [], "errors": []}, False, True) == "ok"
    assert runner.judge({"rc": 5, "failed": [], "errors": []}, False, False) == "fail"


@pytest.mark.parametrize("localappdata", ["set", "unset"])
def test_canary_muse_default_equals_muse_default_data_dir(monkeypatch, tmp_path, localappdata):
    from muse_studio.core.data_dir import default_data_dir

    if localappdata == "set":
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "fake_local"))
    else:
        monkeypatch.delenv("LOCALAPPDATA", raising=False)
        monkeypatch.setenv("HOME", str(tmp_path / "fake_home"))
        monkeypatch.setenv("USERPROFILE", str(tmp_path / "fake_home"))
    assert runner.muse_default_data_dir() == default_data_dir()
    if localappdata == "unset":
        assert runner.muse_default_data_dir().parts[-2:] == (".film-studio", "muse-data")
    assert runner.muse_default_data_dir() / "muse_halt.json" in runner.canary_paths()


def test_canary_snapshot_error_other_than_absence_is_reported_and_never_compares_equal(monkeypatch, tmp_path):
    target = tmp_path / "production_halt.json"
    target.write_text("{}", encoding="utf-8")
    real_stat = os.stat

    def deny(path, *a, **kw):
        if str(path) == str(target):
            raise PermissionError(13, "denied")
        return real_stat(path, *a, **kw)

    monkeypatch.setattr(runner.os, "stat", deny)
    before = runner.snapshot([target])
    after = runner.snapshot([target])
    assert before == after  # the two error strings are identical: equality alone would pass...
    errors = runner.snapshot_errors(after)
    assert errors == [f"{target}: PermissionError"]  # ...so the runner fails on the error itself
    assert runner.snapshot_errors(runner.snapshot([tmp_path / "nope"])) == []  # confirmed absence is fine


def test_canary_listdir_error_is_reported(monkeypatch, tmp_path):
    d = tmp_path / "halt_pending"
    d.mkdir()

    def deny(path):
        raise PermissionError(13, "denied")

    monkeypatch.setattr(runner.os, "listdir", deny)
    assert runner.snapshot_errors(runner.snapshot([d])) == [f"{d}: listdir:PermissionError"]


def test_main_fails_when_a_canary_is_unreadable(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(runner, "canary_paths", lambda: [tmp_path / "x"])
    monkeypatch.setattr(runner, "acquire_lock", lambda path=None: object())
    monkeypatch.setattr(runner, "lint_tests", lambda: [])
    monkeypatch.setattr(runner, "snapshot", lambda paths: {str(paths[0]): "error:PermissionError"})
    ran = []
    monkeypatch.setattr(runner, "run_suite", lambda *a, **k: ran.append(a))
    assert runner.main(["--log-dir", str(tmp_path / "logs")]) == 1
    assert ran == []
    assert "PermissionError" in capsys.readouterr().err
