"""WP G5 "lane": start-up custody recovery (speed-t) and the autopilot's approved-still guard (gap_g5_v1).

Design: docs/production/WP_G5_DESIGN.md. Save points: J take-over, Q qc-deferred save, P publish save, D journal drop,
B held/reconcile save, S run() save."""
from __future__ import annotations

import json
import subprocess
import sys
import types
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

from film_pipeline.agentic import lane_runner as LR
from test_lane_runner import (DEAD_PID, LIVE_PID, Fake, _live_and_reg, _only_live_pid_is_alive,  # noqa: F401
                              _reg_intake, entry, intake_jobs, journal_of, make_plan, make_speed_plan, run,
                              seed_journal, wave)


class Crash(BaseException):
    pass


def _reg(sid: str) -> Dict[str, Any]:
    return {"ok": True, "code": "OK", "state": "SETTLED", "children": [{"slot_id": sid, "state": "REGISTERED"}]}


def _state(logs: Path) -> Dict[str, Any]:
    return json.loads((logs / "runner_state.json").read_text("utf-8"))


def _edit_state(logs: Path, fn) -> None:
    doc = _state(logs)
    fn(doc)
    (logs / "runner_state.json").write_text(json.dumps(doc), encoding="utf-8")


def _nothing_sent(fake: Fake) -> bool:
    return fake.of("acquire") == [] and fake.of("pool_runner") == []


def _jobs(row: Dict[str, Any]) -> List[Tuple[str, List[str], bool]]:
    return [(j["job_dir"], j["ids"], bool(j.get("settled"))) for j in row["custody_jobs"]]


# ---------------------------------------------------------------- item 1: speed-t r2-H1 (Codex reproductions)

@pytest.mark.parametrize("kind", ["stills", "video"])
def test_r2h1_held_job_settling_on_the_next_start_up_keeps_its_facts_and_the_reader_never_resends(
        tmp_path, monkeypatch, kind):
    def plan():
        return make_speed_plan(tmp_path, [wave("w1", kind, ids=["s1", "s2"])],
                               accounts=("A", "B"), resume=True, intake_retries=0)

    seed_journal(Path(plan()["logs_dir"]), *_live_and_reg(kind))
    first = Fake()
    first.intake_override = _reg_intake
    assert run(plan(), first)["waves"]["w1"]["state"] == "FAILED"
    monkeypatch.setattr(LR, "_pid_alive", lambda pid: False)
    second = Fake()
    second.intake_override = lambda w, n: _reg("s1")
    out = run(plan(), second)
    assert _nothing_sent(second)
    row = out["waves"]["w1"]
    assert row["custody_unsent"] == []
    assert {j["job_dir"]: j["ids"] for j in row["custody_jobs"]} == {"job-live": ["s1"], "job-reg": ["s2"]}
    assert all(j["settled"] for j in row["custody_jobs"])
    third = Fake()   # no journal remains; the facts alone still deliver both jobs to the reader
    row3 = run(plan(), third)["waves"]["w1"]
    assert _nothing_sent(third)
    assert row3["custody_jobs"] == row["custody_jobs"]
    from test_s1_autopilot import World
    monkeypatch.setenv("AFP_AUTOPILOT_NO_PROBE_CHECK", "1")
    world = World(tmp_path / "ap", stills=("s1", "s2") if kind == "stills" else (),
                  video=("s1", "s2") if kind == "video" else (), needs={}, streaming=False)

    def round_runner(path):
        raw = json.loads(Path(path).read_text("utf-8"))
        return {"waves": {raw["waves"][0]["wave_id"]: row3}, "accounts": {}}, 1

    res, code = world.go(run_round=round_runner)
    assert code == 1 and world.sent == [] and not world.state()["held"]
    assert res["items"][kind] == {"s1": "FLAGGED", "s2": "FLAGGED"}
    assert all(world.state()[kind][sid]["attempts"] == 1 for sid in ("s1", "s2"))


@pytest.mark.parametrize("kind", ["stills", "video"])
@pytest.mark.parametrize("resume", [False, True])
def test_r2h1_start_up_settle_without_a_held_sibling_is_reconciled_not_resent(tmp_path, kind, resume):
    def plan():
        return make_speed_plan(tmp_path, [wave("new", kind, ids=["s2", "s3"])],
                               accounts=("A", "B"), resume=resume, intake_retries=0)

    seed_journal(Path(plan()["logs_dir"]), entry("old", kind=kind, lease_key="L-reg", jd="job-reg", ids=["s2"]))
    fake = Fake()
    fake.intake_override = _reg_intake
    for _ in range(2):
        out = run(plan(), fake)
        assert _nothing_sent(fake)
        row = out["waves"]["new"]
        assert row["state"] == "FAILED" and row["custody_held"] is False
        assert row["reason"].startswith("CUSTODY_RECONCILE")
        assert row["custody_unsent"] == ["s3"]
        assert _jobs(row) == [("job-reg", ["s2"], True)]
        assert [f["job_dir"] for f in out["custody_settled"]] == ["job-reg"]


# ---------------------------------------------------------------- item 2: Codex High A (restore before any save)

def _done_then_interrupted(tmp_path) -> Tuple[Any, Path]:
    """Run 1: w1 DONE (job-w1). Then w2's job is left in the journal as a crashed runner would leave it."""
    def plan():
        return make_speed_plan(tmp_path, [wave("w1", ids=["s1"]), wave("w2", ids=["s2"])],
                               accounts=("A", "B"), resume=True, intake_retries=0)

    logs = Path(plan()["logs_dir"])
    assert {w: r["state"] for w, r in run(plan(), Fake())["waves"].items()} == {"w1": "DONE", "w2": "DONE"}
    _edit_state(logs, lambda d: d["waves"].update(w2={"state": "RUNNING", "account": "B", "attempts": 1}))
    seed_journal(logs, entry("w2", "B", ids=["s2"]))
    return plan, logs


def _deferred(w, n):
    return {"ok": True, "code": "OK", "state": "SETTLED", "children": [{"slot_id": "s2", "state": "REGISTERED"}],
            "post": {"qc": "DEFERRED", "broker_settled": True}}


def _crash_after_first_start_up_save(monkeypatch, runner) -> None:
    save = runner._save_state

    def crash():
        ok = save()
        if runner._resuming:
            raise Crash()
        return ok

    monkeypatch.setattr(runner, "_save_state", crash)


def test_high_a_crash_after_the_first_start_up_save_keeps_the_prior_done_row(tmp_path, monkeypatch):
    plan, logs = _done_then_interrupted(tmp_path)
    fake = Fake()
    fake.intake_override = _deferred
    runner = LR.LaneRunner(plan(), runner=fake, sleep=lambda s: None, base_env={})
    _crash_after_first_start_up_save(monkeypatch, runner)
    with pytest.raises(Crash):
        runner.run()
    saved = _state(logs)["waves"]
    assert saved["w1"]["state"] == "DONE" and saved["w1"]["job_dir"] == "job-w1"
    nxt = Fake()
    nxt.intake_override = _deferred
    out = run(plan(), nxt)
    assert _nothing_sent(nxt)
    assert out["waves"]["w1"]["state"] == "DONE" and out["waves"]["w2"]["state"] == "DONE"


def test_high_a_unreadable_journal_stop_keeps_the_prior_done_rows(tmp_path):
    plan, logs = _done_then_interrupted(tmp_path)
    for f in logs.glob(LR.CUSTODY_GLOB):
        f.write_text("{not json", encoding="utf-8")
    fake = Fake()
    out = run(plan(), fake)
    assert _nothing_sent(fake) and out["stop_reason"]
    assert _state(logs)["waves"]["w1"]["state"] == "DONE"


# ---------------------------------------------------------------- item 3: Codex High B (settled-only reconcile)

def _high_b(tmp_path):
    def plan():
        return make_speed_plan(tmp_path, [wave("w1", ids=["s1"]), wave("wv", ids=["s1"], depends_on=["w1"])],
                               accounts=("A", "B"), resume=True, intake_retries=0)

    first = make_speed_plan(tmp_path, [wave("w1", ids=["s1"])], accounts=("A", "B"), resume=True, intake_retries=0)
    assert run(first, Fake())["waves"]["w1"]["state"] == "DONE"   # job-w1 registered s1
    seed_journal(Path(first["logs_dir"]), entry("wv", lease_key="L-bad", jd="job-bad", ids=["s1"]))
    fake = Fake()
    fake.intake_override = lambda w, n: ({"ok": True, "code": "OK", "state": "SETTLED",
                                          "children": [{"slot_id": "s1", "state": "NOT_SENT"}]}
                                         if w == "bad" else None)
    return run(plan(), fake), fake


def test_high_b_variant_row_lists_the_registered_job_beside_the_not_sent_one(tmp_path):
    out, fake = _high_b(tmp_path)
    assert _nothing_sent(fake)
    assert out["waves"]["w1"]["state"] == "DONE"   # I3: no held job, the resumed DONE wave is not demoted
    row = out["waves"]["wv"]
    assert row["state"] == "FAILED" and row["custody_unsent"] == []
    assert _jobs(row) == [("job-bad", ["s1"], True), ("job-w1", ["s1"], True)]


@pytest.mark.parametrize("order", [("job-bad", "job-w1"), ("job-w1", "job-bad")])
def test_high_b_the_autopilot_flags_the_variant_shot_instead_of_retrying(tmp_path, order):
    out, _ = _high_b(tmp_path)
    from film_pipeline.agentic import lane_autopilot as AP
    cx = AP.Ctx.__new__(AP.Ctx)
    cx.st, cx.cfg = {"held": {}}, {"reconcile_settle_s": 10}
    cx.st.update(video={"s1": {"status": "PENDING", "pending": []}}, stills={})
    cx.muse = tmp_path
    cx.now = lambda: 0.0
    assert cx._detect_held("wv", out["waves"]["wv"], {"ids": ["s1"], "kind": "video"}) == {"s1"}
    assert set(cx.st["held"]) == {"job-bad|s1", "job-w1|s1"}
    states = {"job-bad": [("s1", "NOT_SENT")], "job-w1": [("s1", "REGISTERED")]}
    calls: List[Tuple[Any, ...]] = []
    cx._children_states = lambda jd: states[jd]
    cx._retry_or_cap = lambda *a: calls.append(("retry",) + a)
    cx.set_status = lambda *a: calls.append(("status",) + a)
    for jd in order:
        h = cx.st["held"].pop(f"{jd}|s1")
        cx._consume_reconciled(jd, {**h, "sid": "s1"})
    assert calls == [("status", "video", "s1", "FLAGGED", "RECONCILED_NO_VERDICT")]


# ---------------------------------------------------------------- crash injection, one per save point

def _held_and_settled(tmp_path, monkeypatch, *, qc_deferred=False):
    """job-live (held, s1) + job-reg (settles at start-up, s2) on a resumed round."""
    def plan():
        return make_speed_plan(tmp_path, [wave("w1", ids=["s1", "s2"])], accounts=("A", "B"),
                               resume=True, intake_retries=0)

    logs = Path(plan()["logs_dir"])
    seed_journal(logs, *_live_and_reg())
    fake = Fake()
    fake.intake_override = (lambda w, n: {**_reg("s2"), "post": {"qc": "DEFERRED", "broker_settled": True}}
                            if w == "reg" else None) if qc_deferred else _reg_intake
    return plan, logs, fake


def _after_crash_nothing_resent(plan, logs, held_live=True) -> Dict[str, Any]:
    nxt = Fake()
    nxt.intake_override = _reg_intake
    row = run(plan(), nxt)["waves"]["w1"]
    assert _nothing_sent(nxt)
    assert row["state"] == "FAILED" and row["custody_unsent"] == []
    assert {j["job_dir"] for j in row["custody_jobs"]} == {"job-live", "job-reg"}
    return row


def test_crash_at_j_journal_take_over(tmp_path, monkeypatch):
    plan, logs, fake = _held_and_settled(tmp_path, monkeypatch)
    runner = LR.LaneRunner(plan(), runner=fake, sleep=lambda s: None, base_env={})
    unlink = Path.unlink

    def crash_on_unlink(self, *a, **kw):
        if self.name == LR.custody_file(logs, DEAD_PID).name:   # the old file, after the one take-over write
            raise Crash()
        return unlink(self, *a, **kw)

    monkeypatch.setattr(Path, "unlink", crash_on_unlink)
    with pytest.raises(Crash):
        runner.run()
    monkeypatch.setattr(Path, "unlink", unlink)
    assert {e["lease_key"] for e in journal_of(logs)} >= {"L-live", "L-reg"}
    _after_crash_nothing_resent(plan, logs)


def test_crash_at_q_qc_deferred_save(tmp_path, monkeypatch):
    plan, logs, fake = _held_and_settled(tmp_path, monkeypatch, qc_deferred=True)
    runner = LR.LaneRunner(plan(), runner=fake, sleep=lambda s: None, base_env={})
    save = runner._save_state

    def crash():
        ok = save()
        if runner._resuming and runner._qc_deferred:
            raise Crash()
        return ok

    monkeypatch.setattr(runner, "_save_state", crash)
    with pytest.raises(Crash):
        runner.run()
    _after_crash_nothing_resent(plan, logs)


def test_crash_at_p_publish_save_before_the_journal_drop(tmp_path, monkeypatch):
    plan, logs, fake = _held_and_settled(tmp_path, monkeypatch)
    runner = LR.LaneRunner(plan(), runner=fake, sleep=lambda s: None, base_env={})
    _crash_after_first_start_up_save(monkeypatch, runner)
    with pytest.raises(Crash):
        runner.run()
    assert "L-reg" in {e["lease_key"] for e in journal_of(logs)}   # published, not yet dropped
    assert [f["job_dir"] for f in _state(logs)["custody_settled"]] == ["job-reg"]
    _after_crash_nothing_resent(plan, logs)


@pytest.mark.parametrize("live_sibling", [False, True])
@pytest.mark.parametrize("kind", ["stills", "video"])
def test_p_save_failure_keeps_the_journal_and_stops(tmp_path, monkeypatch, live_sibling, kind):
    plan = make_speed_plan(tmp_path, [wave("w1", kind, ids=["s2", "s1"] if live_sibling else ["s2"])],
                           intake_retries=0)
    logs = Path(plan["logs_dir"])
    entries = [entry("old", kind=kind, lease_key="L-a-reg", jd="job-reg", ids=["s2"])]
    if live_sibling:
        entries.append(entry("old", kind=kind, lease_key="L-z-live", jd="job-live", ids=["s1"], producer_pid=LIVE_PID))
    seed_journal(logs, *entries)
    fake = Fake()
    fake.intake_override = _reg_intake
    replace = LR.os.replace

    def fail_state(src, dst):
        if Path(dst).name == "runner_state.json":
            raise OSError("state disk unavailable")
        return replace(src, dst)

    monkeypatch.setattr(LR.os, "replace", fail_state)
    out = run(plan, fake)
    assert out["stop_reason"].startswith("CUSTODY_STATE_UNWRITABLE")
    assert _nothing_sent(fake)
    assert {e["lease_key"] for e in journal_of(logs)} == {e["lease_key"] for e in entries}
    assert out["waves"]["w1"]["custody_unsent"] == []
    if live_sibling:
        assert any(j["job_dir"] == "job-live" and j["ids"] == ["s1"] and not j.get("settled")
                   for j in out["waves"]["w1"]["custody_jobs"])


def test_p_save_failure_holds_the_entries_not_yet_visited(tmp_path, monkeypatch):
    plan = make_speed_plan(tmp_path, [wave("w1", ids=["s1", "s2"])], intake_retries=0)
    logs = Path(plan["logs_dir"])
    seed_journal(logs, entry("old", lease_key="L-a-reg", jd="job-reg", ids=["s2"]),
                 entry("old", lease_key="L-b-next", jd="job-next", ids=["s1"]))
    fake = Fake()
    fake.intake_override = _reg_intake
    replace = LR.os.replace
    monkeypatch.setattr(LR.os, "replace", lambda s, d: (_ for _ in ()).throw(OSError("x"))
                        if Path(d).name == "runner_state.json" else replace(s, d))
    out = run(plan, fake)
    assert intake_jobs(fake) == ["job-reg"] and _nothing_sent(fake)
    row = out["waves"]["w1"]
    assert row["custody_unsent"] == []
    assert ("job-next", ["s1"], False) in _jobs(row)


def test_crash_at_d_after_the_journal_drop(tmp_path, monkeypatch):
    plan, logs, _ = _held_and_settled(tmp_path, monkeypatch)
    first = Fake()
    first.intake_override = _reg_intake
    run(plan(), first)   # job-reg settled + dropped, job-live held
    monkeypatch.setattr(LR, "_pid_alive", lambda pid: False)
    fake = Fake()
    fake.intake_override = lambda w, n: _reg("s1")
    runner = LR.LaneRunner(plan(), runner=fake, sleep=lambda s: None, base_env={})
    drop = runner._journal_drop

    def crash_after_drop(key):
        assert drop(key)
        raise Crash()

    monkeypatch.setattr(runner, "_journal_drop", crash_after_drop)
    with pytest.raises(Crash):
        runner.run()
    assert journal_of(logs) == []
    final = Fake()
    row = run(plan(), final)["waves"]["w1"]
    assert _nothing_sent(final)
    assert row["custody_unsent"] == []
    assert {j["job_dir"] for j in row["custody_jobs"]} == {"job-live", "job-reg"}


@pytest.mark.parametrize("point", ["B", "S"])
def test_crash_at_b_and_s_saves(tmp_path, monkeypatch, point):
    plan, logs, fake = _held_and_settled(tmp_path, monkeypatch)
    runner = LR.LaneRunner(plan(), runner=fake, sleep=lambda s: None, base_env={})
    save, block = runner._save_state, runner._block_held_waves
    where = {"b": False}

    def in_b():
        where["b"] = True
        try:
            block()
        finally:
            where["b"] = False

    def crash():
        ok = save()
        if point == "B" and where["b"]:
            raise Crash()
        if point == "S" and not runner._resuming:
            raise Crash()
        return ok

    monkeypatch.setattr(runner, "_block_held_waves", in_b)
    monkeypatch.setattr(runner, "_save_state", crash)
    with pytest.raises(Crash):
        runner.run()
    saved = _state(logs)
    assert [f["job_dir"] for f in saved["custody_settled"]] == ["job-reg"]
    _after_crash_nothing_resent(plan, logs)


# ---------------------------------------------------------------- review r1 (5f11b2c2) findings

def _resumable_w1(tmp_path, *entries):
    """Run 1 finished w1 (fingerprint on record); its row is then left RUNNING and ``entries`` are journalled, as a
    runner killed while w1's jobs were out would leave them."""
    def plan():
        return make_speed_plan(tmp_path, [wave("w1", ids=["s1"])], accounts=("A", "B"), resume=True,
                               intake_retries=0)

    logs = Path(plan()["logs_dir"])
    assert run(plan(), Fake())["waves"]["w1"]["state"] == "DONE"
    _edit_state(logs, lambda d: d["waves"].update(w1={"state": "RUNNING", "account": "A", "attempts": 1}))
    seed_journal(logs, *entries)
    return plan, logs


def test_r1_h1_crash_after_the_publish_save_never_leaves_a_bare_done_row(tmp_path, monkeypatch):
    """job-good REGISTERED s1 (visited first) and job-live still sending s1. A crash right after the first start-up save
    must not leave w1 DONE without its custody row: the autopilot replays a DONE row before the runner recovers."""
    plan, logs = _resumable_w1(tmp_path, entry("w1", lease_key="L-a-good", jd="job-good", ids=["s1"]),
                               entry("w1", "B", lease_key="L-b-live", jd="job-live", ids=["s1"], producer_pid=LIVE_PID))
    fake = Fake()
    fake.intake_override = lambda w, n: _reg("s1") if w == "good" else None
    runner = LR.LaneRunner(plan(), runner=fake, sleep=lambda s: None, base_env={})
    _crash_after_first_start_up_save(monkeypatch, runner)
    with pytest.raises(Crash):
        runner.run()
    saved = _state(logs)
    row = saved["waves"]["w1"]
    assert not (row["state"] == "DONE" and not row.get("custody_jobs")), row
    assert [f["job_dir"] for f in saved["custody_settled"]] == ["job-good"]   # the fact is published ...
    assert {e["lease_key"] for e in journal_of(logs)} == {"L-a-good", "L-b-live"}   # ... and nothing dropped yet
    nxt = Fake()
    nxt.intake_override = fake.intake_override
    out = run(plan(), nxt)
    assert _nothing_sent(nxt)
    row = out["waves"]["w1"]
    assert row["state"] == "FAILED" and row["custody_held"] is True and row["custody_unsent"] == []
    assert _jobs(row) == [("job-live", ["s1"], False), ("job-good", ["s1"], True)]
    assert _state(logs)["waves"]["w1"]["custody_jobs"] == row["custody_jobs"]   # credit and held row in one save
    assert {e["lease_key"] for e in journal_of(logs)} == {"L-b-live"}   # published entry dropped after that save


@pytest.mark.parametrize("evidence", ["resumed_row", "settled_fact"])
def test_r1_m2_retry_wave_of_a_new_shot_version_runs_not_reconciled_from_the_old_waves_job(tmp_path, evidence):
    """The autopilot read w1 (QC reject) and saved its retry w2 (same shot, new version); the runner died before w2 was
    sent. On restart w2 runs (as on the base): job-old is w1's evidence, not w2's."""
    def plan(*waves):
        return make_speed_plan(tmp_path, list(waves), accounts=("A", "B"), resume=evidence == "resumed_row",
                               intake_retries=0)

    w1 = wave("w1", ids=["s1"], spec_args=["--shot-version", "1"])
    w2 = wave("w2", ids=["s1"], spec_args=["--shot-version", "2"])
    logs = Path(plan(w1)["logs_dir"])
    first = Fake()
    if evidence == "settled_fact":   # w1's job settled at a start-up: its fact (not a resumed row) is the evidence
        seed_journal(logs, entry("w1", lease_key="L-old", jd="job-old", ids=["s1"]))
        first.intake_override = lambda w, n: _reg("s1") if w == "old" else None
        row1 = run(plan(w1), first)["waves"]["w1"]
        assert row1["state"] == "FAILED" and _jobs(row1) == [("job-old", ["s1"], True)]
    else:
        assert run(plan(w1), first)["waves"]["w1"]["state"] == "DONE"
    fake = Fake()
    out = run(plan(w1, w2), fake)
    assert out["waves"]["w2"]["state"] == "DONE" and "custody_jobs" not in out["waves"]["w2"]
    assert len(fake.of("acquire")) == 1 and len(fake.of("pool_runner")) == 1   # w2 only; w1 is never resent
    assert out["waves"]["w1"]["state"] == ("DONE" if evidence == "resumed_row" else "FAILED")


def test_r1_m3_custody_state_unwritable_stop_is_never_an_ok_run(tmp_path, monkeypatch):
    """A resumed wave credited from its settled journal job, then the publish save fails: the run stopped, so the
    result is not OK and the exit code is not 0."""
    plan, logs = _resumable_w1(tmp_path, entry("w1", lease_key="L-a-good", jd="job-good", ids=["s1"]))
    fake = Fake()
    fake.intake_override = lambda w, n: _reg("s1") if w == "good" else None
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps({"film_root": str(tmp_path / "film"), "muse_film": str(tmp_path / "muse"),
                                     "muse_tag": "tag", "python": "py", "logs_dir": str(logs), "accounts": ["A", "B"],
                                     "waves": [wave("w1", ids=["s1"])], "backoff_s": 1, "max_wait_s": 5,
                                     "max_account_waits": 3, "resume": True, "intake_retries": 0,
                                     "world_rules": {"speed_t_v1": True}}), encoding="utf-8")
    replace = LR.os.replace
    monkeypatch.setattr(LR.os, "replace", lambda s, d: (_ for _ in ()).throw(OSError("state disk unavailable"))
                        if Path(d).name == "runner_state.json" else replace(s, d))
    out, code = LR.run_plan(plan_path, runner=fake)
    assert out["stop_reason"].startswith("CUSTODY_STATE_UNWRITABLE")
    assert _nothing_sent(fake)
    # runner_state.json itself failed to save, so the louder STATE_UNWRITABLE (c87de135) wins over INCOMPLETE
    assert (out["ok"], out["code"], code) == (False, "STATE_UNWRITABLE", 1)
    assert {e["lease_key"] for e in journal_of(logs)} == {"L-a-good"}


# ---------------------------------------------------------------- flag OFF: byte-identical to the base commit

BASE = "5b1d71a4"


def _base_module() -> types.ModuleType:
    root = Path(__file__).resolve().parents[1]
    src = subprocess.run(["git", "show", f"{BASE}:src/film_pipeline/agentic/lane_runner.py"], cwd=root,
                         capture_output=True, check=True).stdout.decode("utf-8")
    mod = types.ModuleType("lane_runner_base_g5")
    mod.__dict__["__file__"] = str(root / "src/film_pipeline/agentic/lane_runner.py")
    sys.modules[mod.__name__] = mod
    try:
        exec(compile(src, mod.__file__, "exec"), mod.__dict__)
    finally:
        sys.modules.pop(mod.__name__, None)
    return mod


def _scenario(mod, tmp: Path, name: str, monkeypatch) -> List[Any]:
    """Flag OFF (no speed_t_v1): restart scenarios through journal intake, resume crediting and a held job."""
    monkeypatch.setattr(mod, "_pid_alive", lambda pid: pid == LIVE_PID)
    ticks = iter(range(10_000))

    def plan(waves, **kw):
        raw = {"film_root": str(tmp / "film"), "muse_film": str(tmp / "muse"), "muse_tag": "tag", "python": "py",
               "logs_dir": str(tmp / "logs"), "accounts": ["A"], "waves": waves, "backoff_s": 1,
               "max_wait_s": 5, "max_account_waits": 3, "intake_retries": 0, **kw}
        (tmp / "muse").mkdir(parents=True, exist_ok=True)
        return mod.load_plan(raw)

    def go(p, fake):
        r = mod.LaneRunner(p, runner=fake, sleep=lambda s: None, base_env={}, clock=lambda: float(next(ticks)),
                           disk_probe=lambda: 999.0)
        out = r.run()
        out.pop("wall_s", None)
        return [out, [(c["sub"] or c["mod"], c["argv"][3:]) for c in fake.calls]]

    logs = tmp / "logs"
    rows: List[Any] = []
    if name == "done_then_journal":
        rows += go(plan([wave("w1", ids=["s1"]), wave("w2", ids=["s2"])], resume=True), Fake())
        seed_journal(logs, entry("w2", "A", ids=["s2"]))
        f = Fake()
        f.intake_override = _deferred
        rows += go(plan([wave("w1", ids=["s1"]), wave("w2", ids=["s2"])], resume=True), f)
    elif name == "held_and_settled":
        seed_journal(logs, *_live_and_reg())
        for _ in range(2):
            f = Fake()
            f.intake_override = _reg_intake
            rows += go(plan([wave("w1", ids=["s1", "s2"])], resume=True), f)
    elif name == "settle_without_sibling":
        seed_journal(logs, entry("old", lease_key="L-reg", jd="job-reg", ids=["s2"]))
        f = Fake()
        f.intake_override = _reg_intake
        rows += go(plan([wave("new", ids=["s2", "s3"])], resume=True), f)
    rows.append(sorted(p.name for p in logs.iterdir()))
    rows.append(json.loads((logs / "runner_state.json").read_text("utf-8")))
    return rows


@pytest.mark.parametrize("name", ["done_then_journal", "held_and_settled", "settle_without_sibling"])
def test_flag_off_restart_scenarios_are_byte_identical_to_the_base(tmp_path, monkeypatch, name):
    try:
        base = _base_module()
    except (subprocess.CalledProcessError, OSError):
        pytest.skip(f"base commit {BASE} not reachable")
    import inspect
    if "clock" not in inspect.signature(LR.LaneRunner.__init__).parameters:
        pytest.skip("runner has no injectable clock")
    a = _scenario(base, tmp_path / "base", name, monkeypatch)
    b = _scenario(LR, tmp_path / "new", name, monkeypatch)

    def enc(x):
        return json.dumps(x, sort_keys=True, default=str).replace(str(tmp_path / "base"), "T").replace(
            str(tmp_path / "new"), "T").replace(json.dumps(str(tmp_path / "base"))[1:-1], "T").replace(
            json.dumps(str(tmp_path / "new"))[1:-1], "T")

    assert enc(b) == enc(a)


# ---------------------------------------------------------------- item 4: gap_g5_v1 (approved still guard)

def _g5_world(tmp_path, monkeypatch, on: bool):
    from test_s1_autopilot import World
    monkeypatch.setenv("AFP_AUTOPILOT_NO_PROBE_CHECK", "1")
    w = World(tmp_path, stills=("S1",), video=("V1",), needs={"V1": ["S1"]})
    w.spec["run_id"] = "r1"   # approve finds the run's state by it
    if on:
        (w.muse / "story_bible.json").write_text(json.dumps({"world_rules": {"gap_g5_v1": True}}), encoding="utf-8")
    w.video_script["V1"] = [("QC_REJECT", ["DEFECT_FACE_IDENTITY_DRIFT: x"]), "PASS"]
    return w


def test_g5_off_test6_still_replaces_the_approved_still(tmp_path, monkeypatch):
    w = _g5_world(tmp_path, monkeypatch, on=False)
    out, code = w.go()
    assert (code, out["code"]) == (0, "DONE")
    promotes = [c for c in w.muse_calls if c[3] == "lane-design" and c[5] == "promote"]
    assert len(promotes) == 2 and promotes[1][-1] == "--replace"


def test_g5_on_restaged_still_waits_for_a_review_and_the_approved_still_stays(tmp_path, monkeypatch):
    from film_pipeline.agentic import lane_autopilot as AP
    w = _g5_world(tmp_path, monkeypatch, on=True)
    out, code = w.go()
    assert code == 1
    st = w.state()
    s1 = st["stills"]["S1"]
    assert s1["status"] == "FLAGGED" and s1["reason"].startswith("RESTAGE_NEEDS_REVIEW:")
    cand = s1["review_candidate"]
    assert Path(cand).read_bytes() == b"S1-2"
    promotes = [c for c in w.muse_calls if c[3] == "lane-design" and c[5] == "promote"]
    assert len(promotes) == 1   # only the first (approved) promote; the kf PASS alone replaced nothing
    assert (w.muse / "assets" / "setups" / "S1.png").read_bytes() == b"S1-1"   # approved still back in place
    assert "REVIEW" in w.attention()
    assert st["video"]["V1"]["status"] != "PASS"
    calls: List[List[str]] = []
    res, rc = AP.approve(w.spec_path, [f"S1={cand}"], "review: notice visible, identity holds",
                         muse_cmd=lambda argv: (calls.append(argv), (0, '{"ok": true}'))[1])
    assert rc == 0, res
    assert calls[0][-1] == "--replace" and calls[0][calls[0].index("--take") + 1] == cand
    st = w.state()
    assert st["stills"]["S1"]["status"] == "PASS" and st["video"]["V1"]["status"] == "PENDING"


def test_g5_on_a_first_still_is_promoted_on_its_kf_pass(tmp_path, monkeypatch):
    from test_s1_autopilot import World
    monkeypatch.setenv("AFP_AUTOPILOT_NO_PROBE_CHECK", "1")
    w = World(tmp_path)
    (w.muse / "story_bible.json").write_text(json.dumps({"world_rules": {"gap_g5_v1": True}}), encoding="utf-8")
    out, code = w.go()
    assert (code, out["code"]) == (0, "DONE")
