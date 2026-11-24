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


# ---- V4: substeps of one lane producer run --------------------------------------------------------------------------
def test_substep_is_a_noop_without_a_bound_sink(tmp_path: Path) -> None:
    st.bind_substeps(None)
    with st.substep("upload") as span:
        span.set("OK")
    ph = st.Phases()
    ph.begin("x")
    ph.end()
    assert st.wrap_substep("y", lambda a: a + 1)(1) == 2
    assert st.read_rows(tmp_path) == []


def test_substep_rows_carry_sink_fields_and_status(tmp_path: Path) -> None:
    st.bind_substeps(tmp_path, job_dir="j1", kind="stills", account="acc_x", lease_token="abc")
    try:
        with st.substep("upload"):
            pass
        with pytest.raises(ValueError):
            with st.substep("verify"):
                raise ValueError("bad")
        assert st.wrap_substep("unpack", lambda: 7)() == 7
    finally:
        st.bind_substeps(None)
    rows = st.read_rows(tmp_path)
    assert [(r["stage"], r["status"]) for r in rows] == [("producer.upload", "OK"), ("producer.verify", "ERROR"),
                                                         ("producer.unpack", "OK")]
    assert all(r["job_dir"] == "j1" and r["kind"] == "stills" and r["account"] == "acc_x" for r in rows)
    assert "abc" not in (tmp_path / st.TIMINGS_NAME).read_text(encoding="utf-8")


def test_phases_write_back_to_back_rows_and_close_an_open_phase_as_error(tmp_path: Path) -> None:
    st.bind_substeps(tmp_path, job_dir="j1")
    try:
        ph = st.Phases()
        ph.begin("browser_start")
        ph.begin("upload")
        ph.end()
        ph.begin("render_wait")
        ph.end("ERROR")      # what the client's finally does after an exception
        ph.end("ERROR")      # nothing open: no extra row
    finally:
        st.bind_substeps(None)
    assert [(r["stage"], r["status"]) for r in st.read_rows(tmp_path)] == [
        ("producer.browser_start", "OK"), ("producer.upload", "OK"), ("producer.render_wait", "ERROR")]


def test_substep_sink_follows_asyncio_run_and_to_thread(tmp_path: Path) -> None:
    import asyncio

    async def work() -> None:
        with st.substep("a"):
            await asyncio.to_thread(st.wrap_substep("b", lambda: None))

    st.bind_substeps(tmp_path, job_dir="j1")
    try:
        asyncio.run(work())
    finally:
        st.bind_substeps(None)
    assert sorted(r["stage"] for r in st.read_rows(tmp_path)) == ["producer.a", "producer.b"]


def test_run_lane_videos_binds_then_unbinds_the_sink(tmp_path: Path, monkeypatch) -> None:
    seen = {}

    def fake(engine, args, token):
        lp._TRUSTED_JOB_DIR.set(Path(args.project_dir).resolve())
        st.bind_substeps(Path(args.project_dir), job_dir="j1", kind="stills")
        with st.substep("send"):
            pass
        seen["bound"] = st._SUBSTEP_SINK.get() is not None
        return {"status": "PASSED", "children": []}, 0
    monkeypatch.setattr(lp, "_run_lane_videos", fake)
    lp.run_lane_videos(None, _lane_args(tmp_path), None)
    assert seen["bound"] and st._SUBSTEP_SINK.get() is None
    assert sorted(r["stage"] for r in st.read_rows(tmp_path / "jobs" / "j1")) == ["keyframes", "producer.send"]


def test_timings_report_summarises_stages_and_substeps(tmp_path: Path) -> None:
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "timings_report", Path(__file__).resolve().parents[3] / "tools" / "timings_report.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    for secs in (1, 2, 3, 4, 10):
        st.record(tmp_path, "lane_wait", 0.0, float(secs), "OK")
    (tmp_path / "jobs" / "j1").mkdir(parents=True)
    st.record(tmp_path / "jobs" / "j1", "producer.render_wait", 0.0, 70.0, "OK")
    st.record(tmp_path / "jobs" / "j1", "videos", 0.0, 300.0, "COMPLETED")
    stats = mod.summarize(mod.load_rows(tmp_path))
    assert stats["lane_wait"] == {"n": 5, "total": 20.0, "median": 3.0, "p90": 10.0}
    text = mod.report(tmp_path)
    assert "render_wait" in text and "producer.render_wait" not in text and len(text.splitlines()) < 12
    assert mod.report(tmp_path / "nothing").startswith("no timing rows")
