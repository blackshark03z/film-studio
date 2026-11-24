"""Stage timing record (throughput work): one ``timings.jsonl`` row per lane run, qc-audit and assemble; recording is
best-effort and never changes a result."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from muse_studio import cli
from muse_studio.core import lane_producer as lp
from muse_studio.core import stage_timings as st


def test_timed_writes_one_row_with_status_and_fields(tmp_path: Path) -> None:
    with st.timed(tmp_path, "qc_audit", shots=3) as span:
        span.set("OK", exit_code=0)
    rows = st.read_rows(tmp_path)
    assert len(rows) == 1
    r = rows[0]
    assert r["stage"] == "qc_audit" and r["status"] == "OK" and r["exit_code"] == 0 and r["shots"] == 3
    assert r["wall_s"] >= 0 and r["start"] <= r["end"] and r["schema"] == st.SCHEMA


def test_timed_records_error_and_reraises(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError):
        with st.timed(tmp_path, "assemble"):
            raise RuntimeError("boom")
    (row,) = st.read_rows(tmp_path)
    assert row["status"] == "ERROR" and row["reason"] == "RuntimeError"


def test_unknown_fields_dropped_and_secret_reason_redacted(tmp_path: Path) -> None:
    st.record(tmp_path, "videos", 0.0, 1.0, "OK", lease_token="abc", reason="bad token xyz", account="acc_1")
    (row,) = st.read_rows(tmp_path)
    assert "lease_token" not in row and row["reason"] == "<redacted>" and row["account"] == "acc_1"
    assert "abc" not in (tmp_path / st.TIMINGS_NAME).read_text(encoding="utf-8")


def test_record_never_raises_on_missing_dir(tmp_path: Path) -> None:
    assert st.record(tmp_path / "nope" / "deeper", "videos", 0.0, 1.0, "OK") is False
    assert st.record(None, "videos", 0.0, 1.0, "OK") is False


def test_read_rows_skips_torn_lines(tmp_path: Path) -> None:
    st.record(tmp_path, "videos", 0.0, 2.0, "OK")
    with open(tmp_path / st.TIMINGS_NAME, "a", encoding="utf-8") as fh:
        fh.write('{"stage": "vid')
    assert [r["wall_s"] for r in st.read_rows(tmp_path)] == [2.0]


def _lane_args(film: Path, sub: str = "keyframes") -> SimpleNamespace:
    (film / "jobs" / "j1").mkdir(parents=True, exist_ok=True)
    return SimpleNamespace(film_project=str(film), project_dir=str(film / "jobs" / "j1"), subcommand=sub,
                           account="acc_x", batch_request="br.json", simulate=True)


def _validated(want):
    """Stand-in for _run_lane_videos that got past request validation (what authorises the timing row)."""
    def fake(engine, args, token):
        lp._TRUSTED_JOB_DIR.set(Path(args.project_dir).resolve())
        return want
    return fake


def test_refused_request_leaves_no_timing_row_even_when_project_dir_is_the_film_root(tmp_path: Path) -> None:
    class Tok:
        def reveal(self) -> str:
            return "tok"
    args = SimpleNamespace(film_project=str(tmp_path), project_dir=str(tmp_path), subcommand="videos",
                           account="acc_x", batch_request=str(tmp_path / "missing.json"), simulate=True)
    res, code = lp.run_lane_videos(None, args, Tok())
    assert code != 0 and res.get("status") in ("REFUSED", "RUNTIME_REFUSED")
    assert not (tmp_path / st.TIMINGS_NAME).exists()


def test_run_lane_videos_writes_row_and_keeps_result(tmp_path: Path, monkeypatch) -> None:
    kids = [{"slot_id": "s1"}, {"slot_id": "s2"}]
    want = ({"status": "PASSED", "batch_id": "B1", "children": kids}, 0)
    monkeypatch.setattr(lp, "_run_lane_videos", _validated(want))
    got = lp.run_lane_videos(None, _lane_args(tmp_path), None)
    assert got == want
    assert not (tmp_path / st.TIMINGS_NAME).exists()   # lane write set: nothing in the film root
    (row,) = st.read_rows(tmp_path / "jobs" / "j1")
    assert row["stage"] == "keyframes" and row["kind"] == "stills" and row["status"] == "PASSED"
    assert row["batch_id"] == "B1" and row["n"] == 2 and row["account"] == "acc_x" and row["exit_code"] == 0


def test_run_lane_videos_row_on_exception(tmp_path: Path, monkeypatch) -> None:
    def boom(engine, args, token):
        lp._TRUSTED_JOB_DIR.set(Path(args.project_dir).resolve())   # the request validated, then the run blew up
        raise lp.LaneRefusal("X", "y")
    monkeypatch.setattr(lp, "_run_lane_videos", boom)
    with pytest.raises(lp.LaneRefusal):
        lp.run_lane_videos(None, _lane_args(tmp_path, "videos"), None)
    (row,) = st.read_rows(tmp_path / "jobs" / "j1")
    assert row["stage"] == "videos" and row["status"] == "ERROR" and row["kind"] == "video"


def test_run_lane_videos_timing_failure_does_not_change_result(tmp_path: Path, monkeypatch) -> None:
    want = ({"status": "PASSED", "batch_id": "B1", "children": []}, 0)
    monkeypatch.setattr(lp, "_run_lane_videos", _validated(want))

    def broken(*a, **k):
        raise RuntimeError("disk")
    monkeypatch.setattr(st, "record", broken)
    assert lp.run_lane_videos(None, _lane_args(tmp_path), None) == want


def test_qc_audit_and_assemble_write_rows(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(cli, "_qc_audit", lambda args, stats=None: 0)
    monkeypatch.setattr(cli, "_assemble", lambda args: 1)
    args = SimpleNamespace(project_dir=str(tmp_path))
    assert cli.cmd_qc_audit(args) == 0
    assert cli.cmd_assemble(args) == 1
    rows = st.read_rows(tmp_path)
    assert [(r["stage"], r["status"], r["exit_code"]) for r in rows] == [("qc_audit", "OK", 0),
                                                                         ("assemble", "EXIT_1", 1)]
    json.dumps(rows)  # rows stay plain JSON
