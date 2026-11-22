"""B7a (Muse side): `muse_studio.cli halt-resume` and `clear-halt` (contract s7.4, s11 steps 4 and 'Clearing').

In-process on scratch dirs (the `_halt_env` / conftest isolation): no browser, no provider, no child process, nothing
outside tmp. The AFP intake / halt-clear halves are in `tests/test_b7a_halt_resume_supervisor.py`.
"""
import json
import os
from pathlib import Path

import pytest

from muse_studio.tests import _halt_env  # noqa: F401  (scratch MUSE_HALT_FILE / AFP_STATE_DIR without the conftest)

from muse_studio import cli
from muse_studio.core import send_halt


@pytest.fixture(autouse=True)
def clean_halt_memory():
    send_halt._reset_memory()
    yield
    send_halt._reset_memory()


def _job_dir(tmp_path: Path, **lane) -> Path:
    job = tmp_path / "job"
    job.mkdir()
    body = {"status": "HALTED", "halt_publication": "HALT_PUBLICATION_PENDING", **lane}
    (job / "lane_result.json").write_text(json.dumps(body), encoding="utf-8")
    return job


def _run(capsys, *argv: str):
    rc = cli.main(list(argv))
    return rc, json.loads(capsys.readouterr().out.strip().splitlines()[-1])


def test_halt_resume_publishes_the_lane_halt_info(tmp_path, capsys):
    info = {"reason": "BLOCKED", "account_id": "acc_x", "batch_id": "B7", "at": "2026-11-23T00:00:00Z"}
    job = _job_dir(tmp_path, halted=info)
    assert not send_halt.halt_path().exists()
    rc, out = _run(capsys, "halt-resume", "--job-dir", str(job))
    assert rc == 0 and out == {"halt_publication": "PUBLISHED"}
    body = json.loads(send_halt.halt_path().read_text(encoding="utf-8"))
    assert body["account_id"] == "acc_x" and body["batch_id"] == "B7" and body["reason"] == "BLOCKED"


def test_halt_resume_without_a_halted_dict_builds_a_minimal_info(tmp_path, capsys):
    job = _job_dir(tmp_path, account_id="acc_y", batch_id="B8")
    rc, out = _run(capsys, "halt-resume", "--job-dir", str(job))
    assert rc == 0 and out == {"halt_publication": "PUBLISHED"}
    body = json.loads(send_halt.halt_path().read_text(encoding="utf-8"))
    assert body["reason"] == "HALT_PUBLICATION_PENDING from lane_result"
    assert body["account_id"] == "acc_y" and body["batch_id"] == "B8"


def test_halt_resume_with_a_halt_already_there_changes_nothing(tmp_path, capsys):
    send_halt.halt_path().parent.mkdir(parents=True, exist_ok=True)
    send_halt.halt_path().write_text('{"reason": "first incident"}', encoding="utf-8")
    before = send_halt.halt_path().read_bytes()
    job = _job_dir(tmp_path, halted={"reason": "BLOCKED", "account_id": "acc_z"})
    rc, out = _run(capsys, "halt-resume", "--job-dir", str(job))
    assert rc == 0 and out == {"halt_publication": "ALREADY_HALTED"}
    assert send_halt.halt_path().read_bytes() == before


def test_halt_resume_lock_held_past_the_timeout_exits_4_and_writes_no_halt_file(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("MUSE_HALT_LOCK_TIMEOUT_S", "0.2")
    job = _job_dir(tmp_path, halted={"reason": "BLOCKED", "account_id": "acc_l", "batch_id": "B9"})
    with send_halt.halt_file_lock(timeout_s=5.0):   # another holder keeps the halt-file lock
        rc, out = _run(capsys, "halt-resume", "--job-dir", str(job))
    assert rc == 4 and out["halt_publication"] in ("HALT_PUBLICATION_PENDING", "HALT_PENDING_UNWRITTEN")
    assert not send_halt.halt_path().exists()   # never written without the lock


def test_clear_halt_removes_the_halt_file_and_keeps_the_markers(tmp_path, capsys):
    send_halt.publish_halt({"reason": "BLOCKED", "account_id": "acc_c", "batch_id": "B1"})
    send_halt.pending_dir().mkdir(parents=True, exist_ok=True)
    marker = send_halt.pending_dir() / "LANE_X-abc.json"
    marker.write_text(json.dumps({"provider": "muse", "reason": "captcha"}), encoding="utf-8")
    assert send_halt.halt_path().is_file()
    rc, out = _run(capsys, "clear-halt")
    assert rc == 0 and out == {"cleared": True}
    assert not send_halt.halt_path().exists() and marker.is_file()


def test_clear_halt_with_nothing_set_reports_false(capsys):
    assert not send_halt.halt_path().exists()
    rc, out = _run(capsys, "clear-halt")
    assert rc == 0 and out == {"cleared": False}


def test_clear_halt_error_exits_1(capsys, monkeypatch):
    def boom(project=None):
        raise OSError("lock busy")

    monkeypatch.setattr(send_halt, "clear_halt", boom)
    rc, out = _run(capsys, "clear-halt")
    assert rc == 1 and out["cleared"] is False and "lock busy" in out["error"]
