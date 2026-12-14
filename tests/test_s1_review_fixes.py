"""WP-S1 Codex diff review F1-F7 (autopilot + runner) and interim review R2a/R2b/R3a. Tmp dirs and fakes only."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from film_pipeline.agentic import lane_autopilot as AP  # noqa: E402
from film_pipeline.agentic import lane_runner as LR  # noqa: E402
from test_lane_runner import Fake, make_plan, run, wave  # noqa: E402
from test_s1_autopilot import World  # noqa: E402


@pytest.fixture(autouse=True)
def _no_real_probe_db(monkeypatch):
    monkeypatch.setenv("AFP_AUTOPILOT_NO_PROBE_CHECK", "1")
    monkeypatch.setenv("AFP_MIN_FREE_GB", "1")


def _video_sends(w):
    return [x["wave"] for x in w.sent if x["wave"]["kind"] == "video"]


# ---- F1: one state commit holds the processed row, the follow-ups' pending AND their wave definitions ----
def test_every_saved_state_has_a_plan_entry_for_each_pending_wave(tmp_path, monkeypatch):
    w = World(tmp_path, streaming=True)
    real_save = AP.Ctx.save
    bad = []

    def save(self, force=False):
        real_save(self, force)
        st = json.loads((self.D / "autopilot_state.json").read_text(encoding="utf-8"))
        cur = st.get("current")
        if not cur:
            return
        planned = {x["wave_id"] for x in list(cur["initial"]) + list(st["fed_waves"])}
        for kind in ("stills", "video"):
            for ident, it in st[kind].items():
                lost = [p for p in it["pending"] if p not in planned]
                if lost:
                    bad.append((kind, ident, lost, sorted(st["processed"])))
    monkeypatch.setattr(AP.Ctx, "save", save)
    out, code = w.go()
    assert (code, out["code"]) == (0, "DONE")
    assert bad == []


def test_a_crash_between_the_state_commit_and_the_plan_write_resumes_with_the_fed_wave(tmp_path, monkeypatch):
    w = World(tmp_path, streaming=True)
    real_write = AP.Ctx._write_plan
    crashed = {"n": 0}

    def write_plan(self, cur):
        if self.st["fed_waves"] and not crashed["n"]:
            crashed["n"] = 1
            raise RuntimeError("crash after the state commit")
        real_write(self, cur)
    monkeypatch.setattr(AP.Ctx, "_write_plan", write_plan)
    with pytest.raises(RuntimeError):
        w.go()
    monkeypatch.setattr(AP.Ctx, "_write_plan", real_write)
    st = w.state()
    assert [x["wave_id"] for x in st["fed_waves"]] == ["ap0_video_0"] and st["video"]["V1"]["pending"] == ["ap0_video_0"]
    plans = []
    orig = w.run_round

    def rr(plan_path, feed=None):
        plans.append([x["wave_id"] for x in json.loads(Path(plan_path).read_text(encoding="utf-8"))["waves"]])
        return orig(plan_path, feed=feed)
    out, code = w.go(run_round=rr)
    assert "ap0_video_0" in plans[0]   # the plan was rewritten from the committed state before the run
    assert (code, out["code"]) == (0, "DONE") and out["items"]["video"]["V1"] == "PASS"


# ---- F2: a DONE wave is sent work even when its evidence was lost ----
def test_a_done_row_without_job_evidence_is_flagged_never_refunded_or_resent(tmp_path):
    w = World(tmp_path)
    orig = w.exec_wave

    def ew(wd):
        r = orig(wd)
        if wd["kind"] == "video":
            return {"state": "DONE", "account": "A"}   # e.g. resumed by an old runner: job_dir/children dropped
        return r
    w.exec_wave = ew
    out, code = w.go()
    assert len(_video_sends(w)) == 1
    assert out["items"]["video"]["V1"] == "FLAGGED" and code == 1
    assert out["sends"] == 2   # the still + the video: the DONE video was not refunded
    assert w.state()["video"]["V1"]["reason"] == "DONE_WITHOUT_JOB_EVIDENCE"


def test_runner_resume_keeps_the_previous_run_evidence_of_a_done_wave(tmp_path):
    waves = [wave("w1"), wave("w2")]
    first = run(make_plan(tmp_path, waves, accounts=("A",)), Fake())
    assert first["waves"]["w1"]["job_dir"] == "job-w1"
    out = run(make_plan(tmp_path, waves, accounts=("A",), resume=True), Fake())
    w1 = out["waves"]["w1"]
    assert w1["resumed"] is True and w1["job_dir"] == "job-w1" and "children" in w1
    assert w1["state"] == "DONE"


# ---- F3: a cleared hold consumes the reconciled result before the item may be picked again ----
def _ambiguous_world(tmp_path, report_after=None, **over):
    w = World(tmp_path, **over)
    w.video_script["V1"] = ["LANE_CUSTODY_AMBIGUOUS"]
    n = {"c": 0}

    def custody(jd, info):
        n["c"] += 1
        return (n["c"] > 1, "")
    w.custody = custody

    def lane_cmd(argv):
        w.lane_calls.append(list(argv))
        if "pool_runner" in argv[2] and report_after is not None:
            report_after(w)
            (w.muse / "qc_audit_report.json").write_text(json.dumps(w.report), encoding="utf-8")
        return 0, "{}"
    return w, lane_cmd


def test_a_reconciled_pass_is_taken_without_a_second_send(tmp_path):
    def passed(w):
        w.report["failed_or_missing"] = []
        w.report["passed_clips"]["V1"] = "x.mp4"
    w, lane_cmd = _ambiguous_world(tmp_path, passed)
    out, code = w.go(lane_cmd=lane_cmd)
    assert (code, out["code"]) == (0, "DONE") and len(_video_sends(w)) == 1


def test_a_cleared_hold_with_no_verdict_is_flagged_not_resent(tmp_path):
    w, lane_cmd = _ambiguous_world(tmp_path, None)   # the report still says LANE_CUSTODY_AMBIGUOUS
    out, code = w.go(lane_cmd=lane_cmd)
    assert len(_video_sends(w)) == 1 and out["items"]["video"]["V1"] == "FLAGGED"
    assert w.state()["video"]["V1"]["reason"] == "RECONCILED_NO_VERDICT"


def _jobs_db(path: Path, rows):
    con = sqlite3.connect(str(path))
    con.execute("CREATE TABLE jobs (job_key TEXT, job_dir TEXT)")
    con.execute("CREATE TABLE children (job_key TEXT, shot_id TEXT, state TEXT, reason TEXT)")
    for jd, sid, state in rows:
        con.execute("INSERT INTO jobs VALUES (?, ?)", (f"k-{jd}", jd))
        con.execute("INSERT INTO children VALUES (?, ?, ?, ?)", (f"k-{jd}", sid, state, "NO_RESULT"))
    con.commit()
    con.close()


def test_a_cleared_hold_known_not_registered_goes_back_to_retry(tmp_path):
    w, lane_cmd = _ambiguous_world(tmp_path, lambda w: w.report.update(failed_or_missing=[]))
    _jobs_db(tmp_path / "jobs.sqlite3", [("j-ap1_video_0", "V1", "FAILED")])
    out, code = w.go(lane_cmd=lane_cmd)
    assert len(_video_sends(w)) == 2 and out["items"]["video"]["V1"] == "PASS"


def test_a_held_still_with_a_kf_pass_is_promoted_without_a_resend(tmp_path):
    w = World(tmp_path, stills=("S1",), video=(), needs={})
    orig = w.exec_wave

    def ew(wd):
        r = orig(wd)
        r["children"] = [(i, "AMBIGUOUS") for i in wd["ids"]]
        return r
    w.exec_wave = ew
    n = {"c": 0}

    def custody(jd, info):
        n["c"] += 1
        return (n["c"] > 1, "")
    w.custody = custody
    out, code = w.go()
    assert (code, out["code"]) == (0, "DONE") and len(w.sent) == 1
    assert out["items"]["stills"]["S1"] == "PASS"


# ---- F4: held entries per (job, shot) ----
def test_two_held_jobs_of_one_shot_keep_both_pointers(tmp_path):
    cx = AP.Ctx.__new__(AP.Ctx)
    cx.st, cx.cfg = {"held": {}}, {"reconcile_settle_s": 10}
    cx._hold("J1", "V1", "w1", "video", 0.0)
    cx._hold("J2", "V1", "w2", "video", 0.0)
    assert sorted(h["job_dir"] for h in cx.st["held"].values()) == ["J1", "J2"]
    assert cx._held_ids() == {"V1"}
    cx.st["held"] = {"V7": {"job_dir": "J9"}}   # a state saved before F4: keyed by shot id
    assert cx._held_ids() == {"V7"}


# ---- F5: no approval signature, no PASS / no DONE ----
def test_a_failed_approval_write_flags_the_still(tmp_path, monkeypatch):
    w = World(tmp_path, stills=("S1",), video=(), needs={})
    real = AP.Ctx._jsonl
    monkeypatch.setattr(AP.Ctx, "_jsonl", lambda self, name, row: False if name == "approvals.jsonl" else real(self, name, row))
    out, code = w.go()
    assert out["items"]["stills"]["S1"] == "FLAGGED" and code == 1
    assert w.state()["stills"]["S1"]["reason"] == "APPROVAL_NOT_RECORDED"


def test_the_done_gate_needs_an_approval_row_for_every_pass_still(tmp_path, monkeypatch):
    w = World(tmp_path, stills=("S1",), video=(), needs={})
    monkeypatch.setattr(AP.Ctx, "_approval_rows", lambda self: [])
    out, code = w.go()
    assert out["items"]["stills"]["S1"] == "PASS" and (code, out["code"]) == (1, "APPROVAL_MISSING")


# ---- F6: a junction ABOVE the project root also blocks the delete ----
def test_cleanup_refuses_a_junction_above_the_project_root(tmp_path, monkeypatch):
    muse = tmp_path / "J" / "muse"
    jdir = muse / "jobs" / "j1"
    z = jdir / "BATCHES_V2" / "j1" / "j1_handoff.zip"
    z.parent.mkdir(parents=True)
    z.write_bytes(b"zip")
    cx = AP.Ctx.__new__(AP.Ctx)
    cx.muse, cx.film_root, cx.D, cx.now = muse, tmp_path / "film", tmp_path / "logs", lambda: 0.0
    cx.iso = lambda: "t"
    junction = tmp_path / "J"
    monkeypatch.setattr(AP, "_lstat", lambda p: SimpleNamespace(st_file_attributes=0x400 if Path(p) == junction else 0))
    assert cx._cleanup_one(z, jdir, tmp_path / "film" / "takes" / "jobs" / "j1") == 0 and z.exists()
    rows = [json.loads(x) for x in (tmp_path / "logs" / "cleanup.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [r["action"] for r in rows] == ["SKIP_JUNCTION"]
    monkeypatch.setattr(AP, "_lstat", lambda p: SimpleNamespace(st_file_attributes=0))
    assert cx._cleanup_one(z, jdir, tmp_path / "film" / "takes" / "jobs" / "j1") == 3 and not z.exists()


# ---- F7: a feed stop is set under cond before any worker can take another wave ----
@pytest.mark.parametrize("stop", ["", "AUTOPILOT_STOP: test"])
def test_dependency_waits_for_feed_decision_but_independent_work_can_run(tmp_path, stop):
    plan = make_plan(tmp_path, [wave("w1", accounts=["A"]), wave("w2", accounts=["B"], after=["w1"]),
                                wave("independent", accounts=["B"])])
    runner = LR.LaneRunner(plan, runner=Fake(), sleep=lambda s: None, base_env={},
                           feed=lambda *_: ([], stop))
    first, child = runner.waves["w1"], runner.waves["w2"]
    runner._finish(first, "DONE")
    with runner.cond:
        assert not runner._ready(child, "B")
    assert runner._next("A") == ("FEED", "w1")
    with runner.cond:
        assert not runner._ready(child, "B")
        assert runner._ready(runner.waves["independent"], "B")
    runner._run_feed("w1")
    with runner.cond:
        assert runner._ready(child, "B") is (not stop)
        assert child.state == ("NOT_RUN" if stop else "PENDING")


def test_a_feed_stop_is_in_force_when_the_feed_lock_is_released(tmp_path):
    seen = {}
    plan = make_plan(tmp_path, [wave("w1", accounts=["A"]), wave("w2", accounts=["B"], after=["w1"])])

    def feed(w, state, detail):
        return [], "AUTOPILOT_STOP: test" if w.wave_id == "w1" else ""
    r = LR.LaneRunner(plan, runner=Fake(), sleep=lambda s: None, base_env={}, feed=feed)
    real_save = r._save_state

    def save():
        if "w1" in r._feeding or seen:
            pass
        elif r.waves["w1"].state == "DONE" and not r._feed_due and "w1" not in r._feeding and "at_save" not in seen:
            seen["at_save"] = (r.stop_event.is_set(), r.waves["w2"].state)
        real_save()
    r._save_state = save
    out = r.run()
    assert seen["at_save"] == (True, "NOT_RUN"), seen
    assert out["waves"]["w2"]["state"] == "NOT_RUN"


# ---- interim R2a / R2b ----
def test_a_cap_wait_belongs_to_the_wave_not_only_to_the_refused_worker(tmp_path):
    t = {"now": 1000.0}
    plan = make_plan(tmp_path, [wave("w1"), wave("w2")], accounts=("A", "B", "C"), backoff_s=60)
    r = LR.LaneRunner(plan, runner=Fake(), sleep=lambda s: None, base_env={}, clock=lambda: t["now"])
    w1, w2 = r.waves["w1"], r.waves["w2"]
    w2.state, w2.account = "SUBMITTED", "B"   # R2b: an async-collecting sibling still holds its reservation
    w1.state, w1.account, w1.attempts = "RUNNING", "A", 1
    assert r._on_refusal(w1, "A", "BUDGET_EXCEEDED", "8 + 2 > 9") == "wait:60"
    assert w1.state == "PENDING" and (w1.cap_wait_acct, w1.cap_wait_until) == ("A", 1060.0)
    assert r._ready(w1, "A") and not r._ready(w1, "C")   # R2a: C may not burn the wave's attempts meanwhile
    t["now"] = 1060.0
    assert r._ready(w1, "C")


def test_a_cap_refusal_with_no_sibling_in_flight_still_fails_at_once(tmp_path):
    plan = make_plan(tmp_path, [wave("w1"), wave("w2")], accounts=("A",))
    r = LR.LaneRunner(plan, runner=Fake(), sleep=lambda s: None, base_env={})
    w1 = r.waves["w1"]
    w1.state, w1.account, w1.attempts = "RUNNING", "A", 1
    r.waves["w2"].state = "DONE"
    assert r._on_refusal(w1, "A", "BUDGET_EXCEEDED", "x") == "done" and w1.state == "FAILED"


# ---- interim R3a: a rerun never replaces an existing zip citation ----
def test_a_rerun_never_replaces_an_existing_zip_citation(tmp_path):
    from muse_studio.core import lane_producer as lp
    from muse_studio.tests.test_lane_reclassify import _job, _result
    job = _job(tmp_path)
    z = job / lp.BATCHES_DIR / "b1" / "b1_result.zip"
    z.write_bytes(b"zip A")
    assert lp.reclassify_job(job, now=1_800_000_000)["changed"]
    z.write_bytes(b"zip B")   # the zip changed under the job, the extracted evidence did not
    assert not lp.reclassify_job(job, now=1_800_000_100)["changed"]
    assert _result(job)["reclassified"]["result_zip_sha256"] == hashlib.sha256(b"zip A").hexdigest()


# ---- re-review (b9134ef8) F2: a DONE-without-evidence wave is remembered while a sibling variant is pending ----
def test_a_done_variant_without_evidence_is_never_refunded_when_its_sibling_did_not_run(tmp_path):
    w = World(tmp_path, stills=(), video=("V1",), needs={})
    w.go()   # builds a real state + Ctx inputs; then replay two variant rows by hand on a fresh item
    cx = AP.Ctx.__new__(AP.Ctx)
    cx.st = AP._new_state("r9", {"stills": [], "video": ["V1"]})
    cx.cfg, cx.D, cx.muse, cx.film_root = {"reconcile_settle_s": 10}, tmp_path / "logs9", w.muse, tmp_path / "f9"
    cx.attn_path, cx.max_attempts, cx._defer, cx.clock = tmp_path / "f9" / "ATTENTION.md", 3, 0, lambda: 0.0
    cx.lock, cx.run_id, cx.base = __import__("threading").RLock(), "r9", {"accounts": ["A"]}
    it = cx.video["V1"]
    it.update(pending=["w1", "w2"], attempts=2)
    meta = {"ids": ["V1"], "kind": "video", "wave": "w1"}
    cx._proc_video("w1", {"state": "DONE", "account": "A"}, meta)   # ran, evidence lost
    cx._proc_video("w2", {"state": "NOT_RUN"}, {**meta, "wave": "w2"})
    assert (it["status"], it["reason"], it["attempts"]) == ("FLAGGED", "DONE_WITHOUT_JOB_EVIDENCE", 2)
    assert "V1" not in cx.pick()[0]


# ---- re-review F3: a hold saved before F4 (key = shot id) is consumed, also after a resume ----
def test_a_legacy_hold_is_consumed_with_its_key_as_the_shot_id(tmp_path, monkeypatch):
    def legacy_hold(self, jd, sid, wid, kind, now):
        self.st["held"][sid] = {"since": now, "job_dir": jd, "next_try": now + self.cfg["reconcile_settle_s"],
                                "wave": wid, "tries": 0, "kind": kind}
    monkeypatch.setattr(AP.Ctx, "_hold", legacy_hold)

    def passed(w):
        w.report["failed_or_missing"] = []
        w.report["passed_clips"]["V1"] = "x.mp4"
    w, lane_cmd = _ambiguous_world(tmp_path, passed)
    real = w.custody
    w.custody = lambda jd, info: (_ for _ in ()).throw(RuntimeError("crash while held"))
    with pytest.raises(RuntimeError):
        w.go(lane_cmd=lane_cmd)
    assert "V1" in w.state()["held"] and "sid" not in w.state()["held"]["V1"]
    w.custody = real
    out, code = w.go(lane_cmd=lane_cmd)
    assert (code, out["code"]) == (0, "DONE") and len(_video_sends(w)) == 1


# ---- re-review R3a: a changed classification keeps the existing citation too ----
def test_a_changed_classification_keeps_the_existing_zip_citation(tmp_path):
    from muse_studio.core import lane_producer as lp
    from muse_studio.tests.test_lane_reclassify import _job, _result
    job = _job(tmp_path)
    z = job / lp.BATCHES_DIR / "b1" / "b1_result.zip"
    z.write_bytes(b"zip A")
    assert lp.reclassify_job(job, now=1_800_000_000)["changed"]
    z.write_bytes(b"zip B")
    doc = _result(job)
    doc["status"] = "INCOMPLETE" if doc["status"] == "COMPLETED" else "COMPLETED"   # force the changed branch
    (job / "lane_result.json").write_text(json.dumps(doc), encoding="utf-8")
    assert lp.reclassify_job(job, now=1_800_000_100)["changed"]
    assert _result(job)["reclassified"]["result_zip_sha256"] == hashlib.sha256(b"zip A").hexdigest()


# ---- re-review 2 F2a: a state written before the done_no_ev marker is never resumed ----
def test_a_state_from_before_the_marker_stops_instead_of_resuming(tmp_path):
    w = World(tmp_path, stills=(), video=("V1",), needs={})
    w.go()
    sp = next(Path(tmp_path).rglob("autopilot_state.json"))
    st = json.loads(sp.read_text(encoding="utf-8"))
    st.pop("state_rev")
    st["stop"] = ""
    st["video"]["V1"].update(status="PENDING", pending=[])
    sp.write_text(json.dumps(st), encoding="utf-8")
    n = len(w.sent)
    for _ in range(2):   # refused on every rerun
        out, code = w.go()
        assert (code, out["code"]) == (1, "STATE_PREDATES_F2") and len(w.sent) == n


# ---- re-review 2 F2b: neither the final audit nor pick re-opens a shot marked done_no_ev ----
def _bare_ctx(tmp_path, muse):
    cx = AP.Ctx.__new__(AP.Ctx)
    cx.st = AP._new_state("r9", {"stills": [], "video": ["V1"]})
    cx.cfg = {"reconcile_settle_s": 10, "max_rounds": 9, "needs": {}}
    cx.D, cx.muse, cx.film_root, cx.py = tmp_path / "logs9", muse, tmp_path / "f9", "python"
    cx.attn_path, cx.max_attempts, cx._defer, cx.clock = tmp_path / "f9" / "ATTENTION.md", 3, 0, lambda: 0.0
    cx.lock, cx.run_id, cx.base = __import__("threading").RLock(), "r9", {"accounts": ["A"]}
    return cx


def test_a_final_audit_regression_flags_a_done_no_ev_shot_instead_of_rebuilding(tmp_path):
    muse = tmp_path / "m"
    muse.mkdir()
    (muse / "qc_audit_report.json").write_text(json.dumps({"failed_or_missing": [{"shot_id": "V1", "reason": "MISSING_CLIP"}],
                                                          "passed_clips": {}}), encoding="utf-8")
    cx = _bare_ctx(tmp_path, muse)
    cx.muse_cmd = lambda argv: (0, "")
    it = cx.video["V1"]
    it.update(status="PASS", attempts=1, done_no_ev=True)
    assert cx.final_audit() is False
    assert (it["status"], it["reason"]) == ("FLAGGED", "DONE_WITHOUT_JOB_EVIDENCE")
    it.update(status="PENDING")
    assert cx.pick() == ([], []) and it["status"] == "FLAGGED"
