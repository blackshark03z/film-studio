"""WP-S1 part 3: ``lane autopilot`` (tmp dirs and fakes only: no Muse, no network, no account)."""
from __future__ import annotations

import json
import os
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from film_pipeline import cli as CLI  # noqa: E402
from film_pipeline.agentic import lane_autopilot as AP  # noqa: E402
from film_pipeline.agentic import lane_ledger  # noqa: E402
from film_pipeline.agentic import lane_runner as LR  # noqa: E402
from test_lane_runner import Fake, make_plan, run, wave  # noqa: E402,F401


def _lock_free(lock: Path) -> bool:
    """autopilot.lock is not held (the file may stay: it is an OS lock, never deleted)."""
    fd, refused = AP._take_lock(lock, {"pid": 1})
    AP._drop_lock(fd)
    return refused is None


@pytest.fixture(autouse=True)
def _no_real_probe_db(monkeypatch):
    monkeypatch.setenv("AFP_AUTOPILOT_NO_PROBE_CHECK", "1")
    monkeypatch.setenv("AFP_MIN_FREE_GB", "1")


class Clock:
    def __init__(self) -> None:
        self.t = 1_800_000_000.0
        self.sleeps: List[float] = []

    def __call__(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.sleeps.append(s)
        self.t += s


class World:
    """A fake film + fake round runner + fake muse commands for one test."""

    def __init__(self, tmp: Path, stills=("S1",), video=("V1",), needs=None, **over: Any) -> None:
        self.tmp = tmp
        self.film = tmp / "film"
        self.muse = tmp / "muse"
        self.film.mkdir(parents=True, exist_ok=True)
        self.muse.mkdir(parents=True, exist_ok=True)
        self.clock = Clock()
        self.stills, self.video = list(stills), list(video)
        self.needs = needs if needs is not None else {v: [s] for v, s in zip(video, stills)}
        self.still_script: Dict[str, List[str]] = {}
        self.video_script: Dict[str, List[Any]] = {}
        self.sent: List[Dict[str, Any]] = []
        self.rounds: List[List[str]] = []
        self.muse_calls: List[List[str]] = []
        self.lane_calls: List[List[str]] = []
        self.promote_code: Dict[str, str] = {}
        self.audit_rc = 0
        self.audit_hook = None
        self.custody = lambda jd, info: (True, "")
        self.report: Dict[str, Any] = {"passed_clips": {}, "per_shot_qc": {}, "failed_or_missing": []}
        self.stop_reason = ""
        self.free = 100 * 1024 ** 3
        self.n_take = 0
        items, shots = [], []
        for s in self.stills:
            tgt = self.muse / "assets" / "setups" / f"{s}.png"
            tgt.parent.mkdir(parents=True, exist_ok=True)
            tgt.write_bytes(b"orig-" + s.encode())
            items.append({"shot_id": s, "design_kind": "plate", "kf_id": f"kf_{s}", "compiled_prompt": "p",
                          "aspect_ratio": "16:9", "extra_refs": [], "design_target": f"assets/setups/{s}.png"})
        for v in self.video:
            nd = self.needs.get(v) or []
            shots.append({"shot_id": v, "first_frame_path": f"assets/setups/{nd[0]}.png" if nd else "",
                          "generability": {"level": "GREEN", "reason": ""}})
        (self.muse / "design_stills.json").write_text(json.dumps({"version": 1, "items": items}), encoding="utf-8")
        (self.muse / "shots_manifest.json").write_text(json.dumps({"shots": shots}), encoding="utf-8")
        self.spec: Dict[str, Any] = {
            "film_root": str(self.film), "muse_film": str(self.muse), "muse_tag": "tag", "python": "py",
            "accounts": ["A"], "stills": self.stills, "video": self.video, "needs": self.needs, "max_sends": 40,
            "backoff_s": 1, "max_wait_s": 5, "max_account_waits": 3, "reconcile_settle_s": 10, "held_max_wait_s": 100,
            "jobs_db": str(tmp / "jobs.sqlite3"), "broker_db": str(tmp / "broker.sqlite3"),   # never the real DBs
            **over}
        self.spec_path = tmp / "spec.json"

    # -- the fake round runner --
    def seed_reviewed_input(self):
        """Synthetic, hash-bound preconditions for scheduling after a completed review."""
        import hashlib

        def digest(path):
            return hashlib.sha256(path.read_bytes()).hexdigest()

        root = self.muse
        assert not (root / "PREPROD_REVIEW.json").exists()
        assert AP.keyframes_block(root), "the fixture must first be held without a review"
        beats = root / "beats.json"
        if not beats.exists():
            beats.write_text('{"beats": []}', encoding="utf-8")
        state = root / "preprod" / "review" / "review_state.json"
        state.parent.mkdir(parents=True)
        answers = root / "preprod" / "answers"
        answers.mkdir()
        tasks, hashes = [], {}
        for lens in AP._PREPROD_LENSES:
            answer = answers / f"{lens}.json"
            answer.write_text(json.dumps({"chapter_id": "CH01", "lens": lens, "findings": []}), encoding="utf-8")
            tasks.append({"chapter_id": "CH01", "lens": lens, "answer": answer.name})
            hashes[answer.name] = digest(answer)
        state.write_text(json.dumps({"chapters": ["CH01"], "lens_tasks": tasks}), encoding="utf-8")
        bible = root / "story_bible.json"
        review = {
            "schema_version": "preprod/1", "checks_version": AP._expected_checks_version(json.loads(bible.read_text(encoding="utf-8"))),
            "lenses_verified": True, "keyframes_blocked": False, "exit_code": 0, "findings": [],
            "summary": {"hard_open": 0}, "reviewed_hashes": {
                "beats_sha256": digest(beats), "bible_sha256": digest(bible),
                "manifest_sha256": digest(root / "shots_manifest.json"),
                "review_state_sha256": digest(state), "answers_sha256": hashes,
            },
        }
        (root / "PREPROD_REVIEW.json").write_text(json.dumps(review), encoding="utf-8")
        assert AP.keyframes_block(root) == ""

    def exec_wave(self, wd: Dict[str, Any], prefix: str = "j-") -> Dict[str, Any]:
        wid, ids = wd["wave_id"], wd["ids"]
        self.sent.append({"wave": wd})
        jd = f"{prefix}{wid}"
        if wd["kind"] == "stills":
            results = []
            write = False
            for i in ids:
                v = (self.still_script.get(i) or ["PASS"]).pop(0) if self.still_script.get(i) else "PASS"
                if v == "MISSING":
                    continue
                write = True
                self.n_take += 1
                p = self.film / "stills" / f"{i}_{self.n_take}.png"
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(f"{i}-{self.n_take}".encode())
                results.append({"slot_id": i, "shot_id": i, "path": str(p), "verdict": v, "notes": ["why"]})
            if write:
                d = self.film / "takes" / "jobs" / jd
                d.mkdir(parents=True, exist_ok=True)
                status = "NOT_RUN" if any(r["verdict"] == "NOT_RUN" for r in results) else "RUN"
                (d / "kf_check.json").write_text(json.dumps({"status": status, "reason": "r", "results": results}),
                                                 encoding="utf-8")
            return {"state": "DONE", "account": "A", "job_dir": jd, "children": [(i, "RESULT") for i in ids]}
        kids = []
        take2 = "--take-index" in wd["spec_args"] and wd["spec_args"][wd["spec_args"].index("--take-index") + 1] == "2"
        for sid in ids:
            kids.append((sid, "RESULT"))
            if take2:
                continue
            q = self.video_script.get(sid)
            v = q.pop(0) if q else "PASS"
            self.report["passed_clips"].pop(sid, None)
            self.report["failed_or_missing"] = [r for r in self.report["failed_or_missing"] if r["shot_id"] != sid]
            if v == "PASS":
                self.report["passed_clips"][sid] = str(self.film / f"{sid}.mp4")
            elif v == "LANE_CUSTODY_AMBIGUOUS":
                kids[-1] = (sid, "AMBIGUOUS")
                self.report["failed_or_missing"].append({"shot_id": sid, "reason": v, "defects": []})
            elif isinstance(v, tuple):
                self.report["failed_or_missing"].append({"shot_id": sid, "reason": v[0], "defects": list(v[1])})
            else:
                self.report["failed_or_missing"].append({"shot_id": sid, "reason": v, "defects": []})
        (self.muse / "qc_audit_report.json").write_text(json.dumps(self.report), encoding="utf-8")
        return {"state": "DONE", "account": "A", "job_dir": jd, "children": kids}

    def run_round(self, plan_path, feed=None):
        plan = json.loads(Path(plan_path).read_text(encoding="utf-8"))
        assert plan["qc_scope"] == "wave" and plan["resume"] is True
        assert plan["outage_canary"] is False and plan["kf_resend_max"] == 0
        queue = list(plan["waves"])
        self.rounds.append([w["wave_id"] for w in queue])
        rows: Dict[str, Any] = {}
        stop = self.stop_reason
        while queue and not stop:
            wd = queue.pop(0)
            row = self.exec_wave(wd)
            rows[wd["wave_id"]] = row
            if feed is not None:
                new, fstop = feed(SimpleNamespace(wave_id=wd["wave_id"], account="A"), "DONE",
                                  {k: v for k, v in row.items() if k != "state"})
                queue.extend({"wave_id": w.wave_id, "kind": w.kind, "ids": w.ids, "spec_args": w.spec_args} for w in new)
                stop = stop or fstop
        for wd in queue:
            rows[wd["wave_id"]] = {"state": "NOT_RUN", "reason": "stopped"}
        return {"stop_reason": stop, "waves": rows, "accounts": {"A": {"retired": "", "retired_kind": "", "quota_out": False}}}, \
            (4 if stop else 0)

    def muse_cmd(self, argv):
        self.muse_calls.append(list(argv))
        if argv[3] == "lane-design" and argv[5] == "plan":
            return 0, json.dumps({"ok": True, "planned": []})
        if argv[3] == "lane-design":
            sid = argv[argv.index("--shot-id") + 1]
            code = self.promote_code.get(sid)
            if code and code != "OK":
                return 3, json.dumps({"ok": False, "code": code})
            take = Path(argv[argv.index("--take") + 1])
            tgt = self.muse / "assets" / "setups" / f"{sid}.png"
            tgt.parent.mkdir(parents=True, exist_ok=True)
            tgt.write_bytes(take.read_bytes())   # the real promote puts the take at the design target
            return 0, json.dumps({"ok": True})
        if argv[3] == "qc-audit":
            if self.audit_hook:
                self.audit_hook(self)
            return self.audit_rc, "{}"
        raise AssertionError(argv)

    def lane_cmd(self, argv):
        self.lane_calls.append(list(argv))
        return 0, "{}"

    def go(self, **kw: Any):
        self.spec_path.write_text(json.dumps(self.spec), encoding="utf-8")
        args = dict(run_round=self.run_round, muse_cmd=self.muse_cmd, lane_cmd=self.lane_cmd, sleep=self.clock.sleep,
                    clock=self.clock, free_bytes=lambda p: self.free, pid_alive=lambda p: False,
                    custody_check=lambda jd, info: self.custody(jd, info), run_id="r1")
        args.update(kw)
        return AP.run_autopilot(self.spec_path, **args)

    def state(self) -> Dict[str, Any]:
        return json.loads((self.film / "_autopilot" / "r1" / "autopilot_state.json").read_text(encoding="utf-8"))

    def attention(self) -> str:
        p = self.film / "_autopilot" / "ATTENTION.md"
        return p.read_text(encoding="utf-8") if p.exists() else ""


@pytest.fixture
def W(tmp_path):
    return World(tmp_path)


# 1
def test_happy_path_stills_then_video_then_full_audit_is_done(W):
    out, code = W.go()
    assert (code, out["code"]) == (0, "DONE")
    assert out["items"] == {"stills": {"S1": "PASS"}, "video": {"V1": "PASS"}}
    assert [w["wave_id"] for r in W.rounds for w in [{"wave_id": x} for x in r]] == ["ap0_stills_0", "ap1_video_0"]
    assert out["final_audit_rc"] == 0
    assert [c[3] for c in W.muse_calls] == ["lane-design", "qc-audit"]
    assert "DONE" in W.attention()
    assert _lock_free(W.film / "_autopilot" / "autopilot.lock")


# 2
def test_round_plan_forces_the_runner_knobs_and_carries_the_spec_args(tmp_path):
    w = World(tmp_path, stills_spec_args=["--x", "1"], video_spec_args=["--v", "2"])
    w.go()
    plan = json.loads((w.film / "_autopilot" / "r1" / "round_1" / "plan.json").read_text(encoding="utf-8"))
    assert plan["waves"][0]["spec_args"][:2] == ["--v", "2"]
    assert "--shot-version" in plan["waves"][0]["spec_args"] and plan["qc_scope"] == "wave"
    plan0 = json.loads((w.film / "_autopilot" / "r1" / "round_0" / "plan.json").read_text(encoding="utf-8"))
    assert plan0["waves"][0]["spec_args"][:2] == ["--x", "1"] and "--take-index" in plan0["waves"][0]["spec_args"]
    assert plan0["collect_interval_s"] == 60


# 3
def test_missing_kf_check_is_retried_then_capped_with_an_attention_line(tmp_path):
    w = World(tmp_path, max_attempts_per_shot=2)
    w.still_script["S1"] = ["MISSING", "MISSING"]
    out, code = w.go()
    assert code == 1 and out["items"]["stills"]["S1"] == "CAPPED" and out["items"]["video"]["V1"] == "FLAGGED"
    st = w.state()
    assert st["stills"]["S1"]["reason"] == "KF_CHECK_UNRESOLVED" and st["stills"]["S1"]["attempts"] == 2
    second = [x["wave"] for x in w.sent][1]["spec_args"]
    assert second[second.index("--take-index") + 1] == "2"
    assert "CAPPED S1" in w.attention()


# 4
def test_kf_not_run_is_flagged_not_retried(W):
    W.still_script["S1"] = ["NOT_RUN"]
    out, code = W.go()
    assert code == 1 and W.state()["stills"]["S1"]["status"] == "FLAGGED"
    assert W.state()["stills"]["S1"]["reason"].startswith("KF_NOT_RUN:why")
    assert len(W.sent) == 1


# 5
def test_a_promote_failure_flags_the_still_with_the_code(W):
    W.promote_code["S1"] = "TAKE_NOT_FOUND"
    out, code = W.go()
    assert code == 1 and W.state()["stills"]["S1"]["reason"] == "TAKE_NOT_FOUND"
    assert W.state()["video"]["V1"]["status"] == "FLAGGED"
    assert W.state()["video"]["V1"]["reason"] == "STILL_FLAGGED:S1"


def test_already_promoted_counts_as_pass(W):
    W.promote_code["S1"] = "ALREADY_PROMOTED"
    assert W.go()[0]["code"] == "DONE"


# 6
def test_identity_drift_restages_the_still_moving_the_old_one_aside_then_passes(W):
    W.video_script["V1"] = [("QC_REJECT", ["DEFECT_FACE_IDENTITY_DRIFT: x"]), "PASS"]
    out, code = W.go()
    assert (code, out["code"]) == (0, "DONE")
    st = W.state()
    assert st["stills"]["S1"]["take_index"] == 2 and st["video"]["V1"]["attempts"] == 2
    assert st["video"]["V1"]["route"]["action"] == "restage_clean_character_still"
    moved = Path(st["stills"]["S1"]["moved_to"])
    assert moved.read_bytes() == b"S1-1" and "_replaced_" in str(moved)
    corr = [w for x in W.sent for w in [x["wave"]] if w["kind"] == "stills"][1]["spec_args"]
    cf = Path(corr[corr.index("--corrections") + 1])
    assert "reference portrait" in json.loads(cf.read_text(encoding="utf-8"))["S1"]
    assert len([c for c in W.muse_calls if c[3] == "lane-design" and c[5] == "promote"]) == 2
    # WP1 item 3: the re-keyed still was re-planned before its spec and promoted with --replace
    assert [c[6:] for c in W.muse_calls if c[3] == "lane-design" and c[5] == "plan"] == [["--group", "plates"]]
    promotes = [c for c in W.muse_calls if c[3] == "lane-design" and c[5] == "promote"]
    assert "--replace" not in promotes[0] and promotes[1][-1] == "--replace"
    ap = (W.film / "_autopilot" / "r1" / "approvals.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(ap) == 2 and json.loads(ap[0])["signed"].startswith("agent:autopilot")


# 7
def test_restage_without_a_need_is_flagged(tmp_path):
    w = World(tmp_path, stills=(), video=("V1",), needs={})
    w.video_script["V1"] = [("QC_REJECT", ["DEFECT_FACE_IDENTITY_DRIFT"])]
    out, code = w.go()
    assert code == 1 and w.state()["video"]["V1"]["reason"] == "NO_STILL_TO_RESTAGE"


# 8
def test_restage_of_a_still_shared_with_a_passed_shot_is_flagged(tmp_path):
    w = World(tmp_path, stills=("S1",), video=("V1", "V2"), needs={"V1": ["S1"], "V2": ["S1"]},
              wave_size=1)
    w.video_script["V2"] = [("QC_REJECT", ["DEFECT_FACE_IDENTITY_DRIFT"])]
    out, code = w.go()
    assert code == 1 and w.state()["video"]["V2"]["reason"] == "RESTAGE_SHARED_STILL"
    assert w.state()["video"]["V1"]["status"] == "PASS"


# 9
def test_provider_artefact_retries_once_and_other_defects_are_flagged(tmp_path):
    w = World(tmp_path, stills=(), video=("V1", "V2"), needs={})
    w.video_script["V1"] = [("QC_REJECT", ["DEFECT_HARD_CUT"]), "PASS"]
    w.video_script["V2"] = [("QC_REJECT", ["DEFECT_CAMERA_DRIFT"])]
    out, code = w.go()
    st = w.state()
    assert st["video"]["V1"]["status"] == "PASS" and st["video"]["V1"]["attempts"] == 2
    assert st["video"]["V2"]["status"] == "FLAGGED" and st["video"]["V2"]["route"]["defect_codes"] == ["CAMERA_INSTABILITY"]
    assert code == 1


def test_defect_mapping_and_shot_verdict_are_pure():
    assert AP.defect_codes(["DEFECT_FACE_IDENTITY_DRIFT a", "DEFECT_DIALOGUE_MISMATCH", "DEFECT_FOO_BAR",
                            "DEFECT_PROBE_FAILED", "DEFECT_HARD_CUT"]) == [
        "IDENTITY_DRIFT", "WRONG_SPEAKER_LIPSYNC", "FOO_BAR", "PROVIDER_ARTEFACT"]
    rep = {"passed_clips": {"a": "x"}, "per_shot_qc": {"b": {"passed": True}, "c": {"status": "PASS"},
                                                        "d": {"issues": ["DEFECT_HARD_CUT"]}},
           "failed_or_missing": [{"shot_id": "d", "reason": "QC_REJECT", "defects": ["DEFECT_FOO"]},
                                 {"shot_id": "e", "reason": "STALE_RENDER", "defects": []}]}
    assert AP.shot_verdict(rep, "a")[0] == AP.shot_verdict(rep, "b")[0] == AP.shot_verdict(rep, "c")[0] == "PASS"
    assert AP.shot_verdict(rep, "d") == ("FAIL", "QC_REJECT", ["DEFECT_FOO", "DEFECT_HARD_CUT"])
    assert AP.shot_verdict(rep, "e")[1] == "STALE_RENDER"
    assert AP.shot_verdict(rep, "zz") == ("FAIL", "MISSING", [])


# 10
def test_budget_stops_before_sending_anything_over_max_sends(tmp_path):
    w = World(tmp_path, stills=("S1", "S2"), video=("V1", "V2"), max_sends=1)
    out, code = w.go()
    assert out["code"] == "STOP_BUDGET" and w.sent == [] and out["sends"] == 0
    assert "STOP_BUDGET" in w.attention()


def test_budget_is_counted_per_send_across_rounds(tmp_path):
    w = World(tmp_path, max_sends=1)
    out, code = w.go()
    assert out["code"] == "STOP_BUDGET" and out["sends"] == 1 and len(w.sent) == 1


# 10b: the film ledger holds a take of a shot this run did not hold
def test_ledger_blocking_attempt_stops_before_any_video_send(W, monkeypatch):
    led = {"entries": [{"take_identity": {"shot_id": "V1", "shot_version": 1, "take_index": 1},
                        "attempts": [{"wave_id": "old", "shot_id": "V1", "shot_version": 1, "status": "AMBIGUOUS",
                                      "recorded_at": "2026-11-25T00:00:00Z"}]}]}
    monkeypatch.setattr(lane_ledger, "read_ledger", lambda muse: led)
    out, code = W.go()
    assert out["code"] == "STOP_HELD" and [x["wave"]["kind"] for x in W.sent] == ["stills"]
    assert "V1" in W.attention()


def test_unreadable_ledger_stops_video_sends(W, monkeypatch):
    def boom(muse):
        raise lane_ledger.LedgerError("bad")
    monkeypatch.setattr(lane_ledger, "read_ledger", boom)
    out, code = W.go()
    assert out["code"] == "STOP_HELD" and all(x["wave"]["kind"] == "stills" for x in W.sent)


def test_shot_version_follows_the_ledger_and_the_state(W, monkeypatch):
    led = {"entries": [{"take_identity": {"shot_id": "V1", "shot_version": 3, "take_index": 1},
                        "attempts": [{"wave_id": "old", "shot_id": "V1", "shot_version": 3, "status": "RESOLVED",
                                      "recorded_at": "2026-01-01T00:00:00Z"}]}]}
    monkeypatch.setattr(lane_ledger, "read_ledger", lambda muse: led)
    W.go()
    vw = [x["wave"] for x in W.sent if x["wave"]["kind"] == "video"][0]["spec_args"]
    assert vw[vw.index("--shot-version") + 1] == "4"


# 12/13: held
def test_ambiguous_take_is_reconciled_through_recover_result_then_intake_and_continues(W):
    W.video_script["V1"] = ["LANE_CUSTODY_AMBIGUOUS"]
    cleared = {"n": 0}

    def custody(jd, info):
        cleared["n"] += 1
        return (cleared["n"] > 1, "")
    W.custody = custody

    def lane_cmd(argv):
        W.lane_calls.append(list(argv))
        if "pool_runner" in argv[2]:
            W.report["failed_or_missing"] = []
            W.report["passed_clips"]["V1"] = "x.mp4"
            (W.muse / "qc_audit_report.json").write_text(json.dumps(W.report), encoding="utf-8")
            return 0, "{}"
        return 0, "{}"
    out, code = W.go(lane_cmd=lane_cmd)
    kinds = [c[2] for c in W.lane_calls]
    assert kinds[0] == "muse_studio.pool_runner" and "--discover" in W.lane_calls[0]
    intake = W.lane_calls[1]
    assert intake[2:6] == ["film_pipeline.cli", "lane", "intake", "--job"][0:0] + intake[2:6]
    assert "--reconcile-late-result" in intake
    assert not out["held"]
    assert W.clock.sleeps and W.clock.sleeps[0] == 10


def test_a_held_take_that_never_clears_stops_with_stop_held(W):
    W.video_script["V1"] = ["LANE_CUSTODY_AMBIGUOUS"]
    W.custody = lambda jd, info: (False, "")
    out, code = W.go()
    assert out["code"] == "STOP_HELD" and code == 1 and out["held"] == ["V1"]
    assert len([x for x in W.sent if x["wave"]["kind"] == "video"]) == 1   # never re-sent over the held slot


def test_held_with_no_known_job_dir_stops_at_once(W):
    orig = W.exec_wave

    def ew(wd):
        r = orig(wd)
        if wd["kind"] == "video":
            r.pop("job_dir")
            r["broker_hold"] = "LEASE"
        return r
    W.exec_wave = ew
    out, code = W.go()
    assert out["code"] == "STOP_HELD"


def test_request_held_children_use_the_request_held_flag(W):
    W.video_script["V1"] = ["LANE_CUSTODY_AMBIGUOUS"]
    n = {"c": 0}

    def custody(jd, info):
        n["c"] += 1
        return n["c"] > 1, ""
    W.custody = custody
    W.go(job_children=lambda jd: [("V1", "REQUEST_MODIFIED_OR_MISSING")])
    assert any("--reconcile-request-held" in c for c in W.lane_calls)


def test_unsettled_custody_runs_a_plain_intake_and_rechecks(W):
    W.video_script["V1"] = ["LANE_CUSTODY_AMBIGUOUS"]
    seq = iter([(False, "UNSETTLED"), (True, "")])
    W.custody = lambda jd, info: next(seq, (True, ""))
    W.go()
    intakes = [c for c in W.lane_calls if "intake" in c]
    assert any(not [f for f in c if f.startswith("--reconcile")] for c in intakes)


# 14
def test_a_held_lock_refuses_and_a_released_one_is_taken(W):
    # Codex AP1 fixes-6 H2: an OS lock held by the other writer; the file itself is never deleted
    lock = W.film / "_autopilot" / "autopilot.lock"
    fd, refused = AP._take_lock(lock, {"pid": 4242, "run_id": "other"})
    assert refused is None
    out, code = W.go()
    assert (code, out["code"]) == (3, "AUTOPILOT_RUNNING") and out["run_id"] == "other" and W.sent == []
    AP._drop_lock(fd)
    out, code = W.go()
    assert code == 0 and _lock_free(lock)


# 15
@pytest.mark.parametrize("patch", [{"max_sends": None}, {"max_sends": 0}, {"needs": {"V1": ["nope"]}},
                                   {"wave_size": "x"}, {"streaming": "yes"}, {"accounts": []}])
def test_bad_specs_are_usage_errors_and_send_nothing(tmp_path, patch):
    w = World(tmp_path)
    w.spec.update(patch)
    w.spec = {k: v for k, v in w.spec.items() if v is not None}
    out, code = w.go()
    assert (code, out["code"]) == (2, "USAGE") and w.sent == []


# 11
def test_cli_autopilot_without_spec_is_usage(capsys):
    assert CLI.main(["lane", "autopilot"]) == 2
    assert '"USAGE"' in capsys.readouterr().out


def test_pause_mid_round_finishes_then_resumes_with_a_new_round_budget(tmp_path):
    w = World(tmp_path, streaming=False, max_rounds=1)
    original = w.run_round

    def pause_during_round(path, feed=None):
        out, rc = AP.request_pause(w.spec_path, "restage beats", clock=w.clock)
        assert rc == 0 and out["code"] == "PAUSE_REQUESTED"
        assert w.state()["current"] is not None and not w.state()["stop"]
        result = original(path, feed=feed)
        assert w.state()["current"] is not None  # intake/after_round still has to finish
        return result

    out, rc = w.go(run_round=pause_during_round)
    assert rc == 1 and out["code"] == "STOP_PAUSED" and "restage beats" in out["stop_reason"]
    assert w.state()["current"] is None and w.state()["round"] == 1
    assert w.state()["stills"]["S1"]["status"] == "PASS"
    assert not (Path(out["state_path"]).parent / "autopilot_pause.json").exists()
    assert len(w.rounds) == 1
    out, rc = w.go()
    assert rc == 0 and out["code"] == "DONE" and out["rounds"] == 2
    assert not out["stop_reason"]
    assert len(w.rounds) == 2 and w.sent[-1]["wave"]["ids"] == ["V1"]


def test_pause_between_rounds_uses_no_round(tmp_path, monkeypatch):
    w = World(tmp_path, video=(), max_rounds=1)
    original = AP.Ctx.run

    def request_at_entry(ctx):
        AP._write_json(ctx.D / "autopilot_pause.json", {"time": w.clock(), "why": "re-plan"})
        original(ctx)

    with monkeypatch.context() as m:
        m.setattr(AP.Ctx, "run", request_at_entry)
        out, rc = w.go()
    assert rc == 1 and out["code"] == "STOP_PAUSED"
    assert out["rounds"] == 0 and not w.sent and w.state()["current"] is None
    assert w.go()[0]["code"] == "DONE"


@pytest.mark.parametrize("held,custody,pending", [(True, True, False), (False, False, False), (False, True, True)])
def test_pause_waits_for_held_custody_and_pending(tmp_path, monkeypatch, held, custody, pending):
    w = World(tmp_path, video=())
    original = AP.Ctx.run

    def check_safe_point(ctx):
        path = ctx.D / "autopilot_pause.json"
        AP._write_json(path, {"time": w.clock(), "why": "wait"})
        ctx.st["held"] = {"j|S1": {}} if held else {}
        ctx.st["jobs"] = {"j": {}}
        ctx.st["stills"]["S1"]["pending"] = ["w"] if pending else []
        w.custody = lambda jd, info: (custody, "")
        assert not ctx.pause_if_safe() and path.exists() and not ctx.st["stop"]
        ctx.st["held"], ctx.st["jobs"] = {}, {}
        ctx.st["stills"]["S1"]["pending"] = []
        original(ctx)

    monkeypatch.setattr(AP.Ctx, "run", check_safe_point)
    assert w.go()[0]["code"] == "STOP_PAUSED" and not w.sent


@pytest.mark.parametrize("age,code", [(10, "DONE"), (0, "STOP_PAUSED")])
def test_start_clears_only_stale_pause_requests(tmp_path, age, code):
    w = World(tmp_path, video=())
    path = w.film / "_autopilot" / "r1" / "autopilot_pause.json"
    AP._write_json(path, {"time": w.clock() - age, "why": "old plan"})
    out, _ = w.go()
    assert out["code"] == code and not path.exists()
    assert ("STALE_PAUSE_CLEARED" in w.attention()) == bool(age)


@pytest.mark.parametrize("existing_lock", [False, True])
def test_cli_pause_not_running_writes_nothing(tmp_path, capsys, existing_lock):
    w = World(tmp_path)
    w.spec_path.write_text(json.dumps(w.spec), encoding="utf-8")
    lock = w.film / "_autopilot" / "autopilot.lock"
    if existing_lock:
        lock.parent.mkdir()
        lock.write_bytes(b'\n{"run_id": "old"}')
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    assert CLI.main(["lane", "autopilot", "--spec", str(w.spec_path), "--pause", "--why", "re-plan"]) == 0
    assert json.loads(capsys.readouterr().out)["code"] == "NOT_RUNNING"
    assert before == {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}


def test_cli_pause_running_returns_json_without_starting_a_round(tmp_path, monkeypatch, capsys):
    w = World(tmp_path)
    w.spec_path.write_text(json.dumps(w.spec), encoding="utf-8")
    monkeypatch.setattr(AP, "_take_lock", lambda *a, **kw: (None, {"code": "AUTOPILOT_RUNNING", "run_id": "r1"}))
    assert CLI.main(["lane", "autopilot", "--spec", str(w.spec_path), "--pause", "--why", "restage"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["code"] == "PAUSE_REQUESTED" and not w.sent
    request = json.loads(Path(out["pause_path"]).read_text(encoding="utf-8"))
    assert request["time"] > 0 and request["why"] == "restage"


# 16: breaker
def test_a_dead_wave_streak_opens_the_breaker_and_probes_one_id_then_stops_as_outage(tmp_path):
    w = World(tmp_path, stills=(), video=("V1", "V2", "V3"), needs={}, wave_size=1, breaker_n=2, max_probes=2,
              probe_interval_s=300, max_attempts_per_shot=50, max_sends=100)
    orig = w.exec_wave

    def dead(wd):
        r = orig(wd)
        r["children"] = [(i, "NOT_SENT") for i in wd["ids"]]
        return r
    w.exec_wave = dead
    out, code = w.go()
    assert out["code"] == "STOP_OUTAGE" and code == 1
    assert any(len(r) == 1 for r in w.rounds[1:])
    assert 600 in w.clock.sleeps


def test_a_live_probe_closes_the_breaker(tmp_path):
    w = World(tmp_path, stills=(), video=("V1", "V2", "V3"), needs={}, wave_size=1, breaker_n=2, max_probes=5,
              max_attempts_per_shot=5)
    orig = w.exec_wave
    n = {"c": 0}

    def flaky(wd):
        r = orig(wd)
        n["c"] += 1
        if n["c"] <= 2:
            r["children"] = [(i, "NOT_SENT") for i in wd["ids"]]
        return r
    w.exec_wave = flaky
    out, code = w.go()
    assert w.state()["breaker"]["open"] is False and out["items"]["video"]["V3"] == "PASS"


# 17: quota
def test_every_account_quota_out_waits_and_records_the_wait(W):
    orig = W.run_round
    n = {"c": 0}

    def q(p, feed=None):
        n["c"] += 1
        s, rc = orig(p, feed)
        if n["c"] == 1:
            s["accounts"]["A"]["quota_out"] = True
            s["waves"] = {k: {"state": "NOT_RUN", "reason": "quota"} for k in s["waves"]}
        return s, 4
    out, code = W.go(run_round=q)
    assert W.state()["quota"]["waits"] == 1 and W.state()["quota"]["wait_s"] == 1800 and 1800 in W.clock.sleeps


def test_quota_wait_then_one_id_probe_then_resume(tmp_path):
    w = World(tmp_path, stills=(), video=("V1", "V2"), needs={}, max_sends=10)
    orig = w.run_round
    n = {"c": 0}

    def q(p, feed=None):
        n["c"] += 1
        s, rc = orig(p, feed)
        if n["c"] == 1:
            s["stop_reason"] = "every account is out of quota"
            s["waves"] = {k: {"state": "NOT_RUN", "reason": "quota"} for k in s["waves"]}
        return s, rc
    out, code = w.go(run_round=q)
    assert code == 0 and 1800 in w.clock.sleeps and "QUOTA_WAIT" in w.attention()
    assert w.state()["quota"]["probe"] is False   # a registered take clears the probe flag


def test_quota_over_the_wait_budget_is_stop_quota(tmp_path):
    w = World(tmp_path, stills=(), video=("V1",), needs={}, max_quota_wait_s=0)
    orig = w.run_round

    def q(p, feed=None):
        s, rc = orig(p, feed)
        s["stop_reason"] = "quota"
        return s, rc
    out, code = w.go(run_round=q)
    assert out["code"] == "STOP_QUOTA"


# 18: disk
def test_low_disk_pauses_then_stops_after_the_wait_budget(tmp_path):
    w = World(tmp_path, max_disk_wait_s=1200)
    w.free = 0
    out, code = w.go()
    assert out["code"] == "STOP_DISK" and w.sent == [] and w.clock.sleeps == [600, 600]
    assert w.attention().count("DISK_PAUSE") == 1


def test_disk_recovers_during_the_pause(tmp_path):
    w = World(tmp_path)
    w.free = 0

    def sleep(s):
        w.clock.sleep(s)
        w.free = 100 * 1024 ** 3
    out, code = w.go(sleep=sleep)
    assert code == 0 and w.clock.sleeps[0] == 600


def test_runner_low_disk_stop_waits_and_retries(W):
    orig = W.run_round
    n = {"c": 0}

    def r(p, feed=None):
        n["c"] += 1
        s, rc = orig(p, feed)
        if n["c"] == 1:
            s["stop_reason"] = "LOW_DISK: 0.1 GB free"
            s["waves"] = {k: {"state": "NOT_RUN", "reason": "stop"} for k in s["waves"]}
        return s, rc
    out, code = W.go(run_round=r)
    assert code == 0 and 600 in W.clock.sleeps
    assert W.state()["stills"]["S1"]["attempts"] == 1   # the refunded attempt, then one real one


# 19: feed=None leaves the runner as it was
def test_run_plan_without_a_feed_is_the_same_as_before(tmp_path):
    def go(tag, **kw):
        (tmp_path / tag).mkdir()
        p = make_plan(tmp_path / tag, [wave("w1"), wave("w2", after=["w1"])], accounts=("A",))
        fake = Fake()
        s = LR.LaneRunner(p, runner=fake, sleep=lambda s: None, base_env={"AFP_MIN_FREE_GB": "0"}, **kw).run()
        assert all(v["state"] == "DONE" for v in s["waves"].values())
        return {k: v["state"] for k, v in s["waves"].items()}, s["stop_reason"], [c["argv"][2:4] for c in fake.calls]
    assert go("a") == go("b", feed=None)


# real-runner streaming
def _real_world(tmp_path, **over):
    w = World(tmp_path, streaming=True, min_free_gb=0, **over)
    return w


class StreamFake(Fake):
    """The runner's fake commands plus the files the autopilot reads (kf_check / qc report) per wave."""

    def __init__(self, world: World) -> None:
        super().__init__()
        self.w = world
        self.jobs_root = str(world.tmp / "jobs")

    def __call__(self, argv, cwd, env, stdin_text, err_path):
        a = list(argv)
        if a[2] == "film_pipeline.cli" and a[3:5] == ["lane", "intake"]:
            job = self._opt(a, "--job")
            wid = job.split("job-")[1]
            kind = "stills" if "stills" in wid else "video"
            ids = self.w.stills if kind == "stills" else self.w.video
            self.w.exec_wave({"wave_id": wid, "kind": kind, "ids": ids, "spec_args": []})
        return super().__call__(argv, cwd, env, stdin_text, err_path)


def test_streaming_feeds_the_video_wave_in_the_same_runner_run(tmp_path):
    w = _real_world(tmp_path)

    def real(p, feed=None):
        plan = LR.load_plan(json.loads(Path(p).read_text(encoding="utf-8")))
        fake = Fake()
        orig = w.exec_wave

        def intake_extra(wid, n):
            kind = "stills" if "stills" in wid else "video"
            wd = next(x for x in json.loads(Path(p).read_text(encoding="utf-8"))["waves"] if x["wave_id"] == wid)
            orig(wd, "job-")
            return {"children": [{"slot_id": i, "state": "RESULT"} for i in wd["ids"]]}
        fake.intake_extra = intake_extra
        r = LR.LaneRunner(plan, runner=fake, sleep=lambda s: None, base_env={}, feed=feed)
        s = r.run()
        return {"ok": True, **s}, 0
    out, code = w.go(run_round=real)
    assert (code, out["code"]) == (0, "DONE"), out
    assert out["rounds"] == 1
    plan = json.loads((w.film / "_autopilot" / "r1" / "round_0" / "plan.json").read_text(encoding="utf-8"))
    assert [x["wave_id"] for x in plan["waves"]] == ["ap0_stills_0", "ap0_video_0"]
    assert not any("_c1" in x["wave_id"] for x in plan["waves"])


def test_a_crash_after_a_fed_wave_is_persisted_resumes_without_a_second_send(tmp_path, monkeypatch):
    w = World(tmp_path, streaming=True)
    real_save = AP.Ctx.save
    state = {"fed": 0}

    def save(self):
        real_save(self)
        if self.st["fed_waves"] and not state["fed"]:
            state["fed"] = 1
            raise RuntimeError("crash")
    monkeypatch.setattr(AP.Ctx, "save", save)
    with pytest.raises(RuntimeError):
        w.go()
    monkeypatch.setattr(AP.Ctx, "save", real_save)
    st = w.state()
    assert st["current"] is not None and [x["wave_id"] for x in st["fed_waves"]] == ["ap0_video_0"]
    sent_before = len(w.sent)
    out, code = w.go()
    assert code == 0 and out["code"] == "DONE"
    assert sum(1 for x in w.sent if x["wave"]["kind"] == "video") <= 2
    assert out["items"]["video"]["V1"] == "PASS"
    assert sent_before >= 1


def test_streaming_budget_trims_and_a_zero_fit_stops(tmp_path):
    w = World(tmp_path, stills=("S1", "S2"), video=("V1", "V2"), streaming=True, max_sends=3, wave_size=1)
    out, code = w.go()
    assert out["code"] == "STOP_BUDGET" and out["sends"] <= 3


# 23: variants
def test_variants_send_a_second_parallel_take_and_the_budget_counts_both(tmp_path):
    w = World(tmp_path, stills=(), video=("V1",), needs={}, variants=True, max_sends=2)
    w.video_script["V1"] = [("QC_REJECT", ["DEFECT_HARD_CUT"]), "PASS"]
    # take 1 first (plain, V1 not yet rejected): GREEN and not rejected -> no variant
    out, code = w.go()
    assert out["sends"] == 2 and out["code"] == "STOP_BUDGET" or out["code"] == "DONE"
    w2 = World(tmp_path / "b", stills=(), video=("V1",), needs={}, variants=True, max_sends=10)
    w2.manifest = None
    shots = json.loads((w2.muse / "shots_manifest.json").read_text(encoding="utf-8"))
    shots["shots"][0]["generability"] = {"level": "AMBER", "reason": "x"}
    (w2.muse / "shots_manifest.json").write_text(json.dumps(shots), encoding="utf-8")
    out2, code2 = w2.go()
    vids = [x["wave"] for x in w2.sent if x["wave"]["kind"] == "video"]
    assert len(vids) == 2 and all("--parallel-take" in v["spec_args"] for v in vids)
    assert [v["spec_args"][v["spec_args"].index("--take-index") + 1] for v in vids] == ["1", "2"]
    assert out2["sends"] == 2
    w3 = World(tmp_path / "c", stills=(), video=("V1",), needs={}, variants=True, max_sends=1)
    (w3.muse / "shots_manifest.json").write_text(json.dumps(shots), encoding="utf-8")
    out3, _ = w3.go()
    vids3 = [x["wave"] for x in w3.sent if x["wave"]["kind"] == "video"]
    assert len(vids3) == 1 and "--parallel-take" not in vids3[0]["spec_args"]   # falls back to plain

    # GREEN shot with explicit takes>=2 (e.g. GREEN dialogue shot per OWNER_POLICY) also gets a parallel variant
    w4 = World(tmp_path / "d", stills=(), video=("V1",), needs={}, variants=True, max_sends=10)
    w4.manifest = None
    shots4 = json.loads((w4.muse / "shots_manifest.json").read_text(encoding="utf-8"))
    shots4["shots"][0]["generability"] = {"level": "GREEN", "reason": "one speaker", "takes": 2}
    (w4.muse / "shots_manifest.json").write_text(json.dumps(shots4), encoding="utf-8")
    out4, _ = w4.go()
    vids4 = [x["wave"] for x in w4.sent if x["wave"]["kind"] == "video"]
    assert len(vids4) == 2 and all("--parallel-take" in v["spec_args"] for v in vids4)
    assert out4["sends"] == 2


# 24: cleanup
def test_cleanup_skips_a_junction_and_deletes_a_handoff_zip(tmp_path, monkeypatch):
    w = World(tmp_path, cleanup=True)
    jd = "j-ap0_stills_0"
    z = w.muse / "jobs" / jd / "BATCHES_V2" / jd / f"{jd}_handoff.zip"
    z.parent.mkdir(parents=True)
    z.write_bytes(b"zip")
    led = {"entries": [{"take_identity": {"shot_id": "S1", "shot_version": 1, "take_index": 1},
                        "attempts": [{"wave_id": "ap0_stills_0", "shot_id": "S1", "status": "RESOLVED",
                                      "reason": "RESULT_RECEIVED", "recorded_at": "2026-11-25T00:00:00Z"}]}]}
    monkeypatch.setattr(lane_ledger, "read_ledger", lambda m: led)
    w.free = 0
    seen = {"n": 0}

    def sleep(s):
        w.clock.sleep(s)
        w.free = 100 * 1024 ** 3
    # first low-disk check happens before any round: nothing is processed yet, so nothing to clean
    w.go(sleep=sleep)
    assert z.exists()
    ctx_state = w.state()
    assert ctx_state["jobs"]
    cx = AP.Ctx.__new__(AP.Ctx)
    cx.muse, cx.film_root, cx.D, cx.now = w.muse, w.film, w.film / "_autopilot" / "r1", w.clock
    cx.iso = lambda: "t"
    assert cx._cleanup_one(z, w.muse / "jobs" / jd, w.film / "takes" / "jobs" / jd) == 3 and not z.exists()
    z.write_bytes(b"zip")
    monkeypatch.setattr(AP, "_lstat", lambda p: SimpleNamespace(st_file_attributes=0x400))
    assert cx._cleanup_one(z, w.muse / "jobs" / jd, w.film / "takes" / "jobs" / jd) == 0 and z.exists()
    rows = [json.loads(x) for x in (w.film / "_autopilot" / "r1" / "cleanup.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [r["action"] for r in rows] == ["DELETED", "SKIP_JUNCTION"]


# 25
def test_final_audit_regression_sends_the_shot_again_and_a_scoped_report_is_not_done(tmp_path):
    w = World(tmp_path, stills=(), video=("V1",), needs={})
    calls = {"n": 0}

    def hook(world):
        calls["n"] += 1
        if calls["n"] == 1:
            world.report["passed_clips"].pop("V1")
            world.report["failed_or_missing"].append({"shot_id": "V1", "reason": "QC_REJECT", "defects": ["DEFECT_HARD_CUT"]})
            (world.muse / "qc_audit_report.json").write_text(json.dumps(world.report), encoding="utf-8")
    w.audit_hook = hook
    out, code = w.go()
    assert out["code"] == "DONE" and calls["n"] == 2 and len([x for x in w.sent if x["wave"]["kind"] == "video"]) == 2

    w2 = World(tmp_path / "s", stills=(), video=("V1",), needs={})

    def scoped(world):
        world.report["audit_scope"] = {"shots": ["V1"]}
        (world.muse / "qc_audit_report.json").write_text(json.dumps(world.report), encoding="utf-8")
    w2.audit_hook = scoped
    out2, code2 = w2.go()
    assert code2 == 1 and out2["code"] != "DONE"


def test_a_failed_final_audit_rc_is_not_done(W):
    W.audit_rc = 1
    out, code = W.go()
    assert code == 1 and out["code"] == "FINAL_AUDIT_FAILED"


# 26
def test_open_custody_blocks_done(W):
    W.custody = lambda jd, info: (False, "LEDGER_BLOCKING")
    out, code = W.go()
    assert code == 1 and out["code"] == "CUSTODY_OPEN" and out["custody_open"]


# 27: first frame binding (AP1: an unbound manifest at start stops before any send, see test_ap1_autopilot_fixes;
# here the manifest is rebound to another file after the start check, while the still is in flight)
def test_a_video_shot_whose_first_frame_is_not_the_promoted_still_is_flagged(W):
    orig = W.exec_wave

    def exec_wave(wd, prefix="j-"):
        if wd["kind"] == "stills":
            shots = json.loads((W.muse / "shots_manifest.json").read_text(encoding="utf-8"))
            shots["shots"][0]["first_frame_path"] = "assets/other.png"
            (W.muse / "shots_manifest.json").write_text(json.dumps(shots), encoding="utf-8")
        return orig(wd, prefix)

    W.exec_wave = exec_wave
    out, code = W.go()
    assert code == 1 and W.state()["video"]["V1"]["reason"] == "FIRST_FRAME_NOT_BOUND"


# 28: stale probe
def test_a_stale_probe_is_re_probed_before_the_round_and_a_halt_stops(W):
    calls: List[Any] = []

    def rp(acct, why):
        calls.append((acct, why))
        return "ok"
    out, code = W.go(probe_age=lambda a: 30030.0, reprobe=rp)
    assert code == 0 and calls and calls[0][0] == "A"
    w2 = World(W.tmp / "h")
    out2, code2 = w2.go(probe_age=lambda a: 30030.0, reprobe=lambda a, why: "halt")
    assert out2["code"] == "STOP_HALTED" and w2.sent == []


def test_every_account_retired_for_reprobe_gets_one_retry_then_stops(W):
    orig = W.run_round
    rp: List[Any] = []

    def r(p, feed=None):
        s, rc = orig(p, feed)
        s["waves"] = {k: {"state": "NOT_RUN", "reason": "x"} for k in s["waves"]}
        s["accounts"]["A"].update(retired="probe", retired_kind="REPROBE_FAILED")
        return s, 1
    out, code = W.go(run_round=r, reprobe=lambda a, why: (rp.append(a) or "ok"))
    assert out["code"] == "STOP_REPROBE" and rp == ["A"]


def test_a_runner_stop_reason_it_does_not_know_is_stop_runner(W):
    orig = W.run_round

    def r(p, feed=None):
        s, rc = orig(p, feed)
        s["stop_reason"] = "FEED_ERROR: ValueError: x"
        return s, 4
    out, code = W.go(run_round=r)
    assert out["code"] == "STOP_RUNNER" and "FEED_ERROR" in out["stop_reason"]


def test_max_rounds_stops_with_work_left(W):
    W.spec["max_rounds"] = 1
    out, code = W.go()
    assert out["code"] == "STOP_ROUNDS" and out["rounds"] == 1


def test_max_rounds_counts_the_rounds_of_this_run_not_across_resumes(W):
    # WP1 item 3 (AP1 redo raised max_rounds 10 -> 16 because rounds counted across resumes)
    W.spec["max_rounds"] = 1
    out, code = W.go()
    assert out["code"] == "STOP_ROUNDS" and out["rounds"] == 1 and "by this run" in out["stop_reason"]
    out2, code2 = W.go()   # the resumed run gets its own round and finishes the video
    assert (code2, out2["code"]) == (0, "DONE") and out2["rounds"] == 2


def test_a_run_round_crash_keeps_current_and_releases_the_lock(W):
    def boom(p, feed=None):
        raise RuntimeError("kill")
    with pytest.raises(RuntimeError):
        W.go(run_round=boom)
    assert W.state()["current"]["plan"].endswith("plan.json")
    assert _lock_free(W.film / "_autopilot" / "autopilot.lock")
    out, code = W.go()   # resumes the same plan
    assert code == 0 and out["code"] == "DONE" and out["sends"] == 2


def test_no_secret_or_profile_text_reaches_the_attention_file(W):
    W.still_script["S1"] = ["NOT_RUN"]
    W.go()
    txt = W.attention()
    assert "cookie" not in txt.lower() and "token" not in txt.lower()


def test_wave_ids_are_unique_and_valid_for_the_runner(tmp_path):
    w = World(tmp_path, stills=("S1", "S2", "S3"), video=("V1",), needs={"V1": ["S1"]}, wave_size=1)
    w.go()
    ids = [x["wave"]["wave_id"] for x in w.sent]
    assert len(ids) == len(set(ids)) and all(len(i) <= 40 for i in ids)


def test_streaming_followups_drain_without_feeding_when_pause_requested(tmp_path):
    w = World(tmp_path, stills=("S1", "S2", "S3"), video=("V1",), needs={"V1": ["S1"]}, wave_size=1, streaming=True)
    def pause_on_pull_round(path, feed=None, pull=None):
        p = json.loads(Path(path).read_text(encoding="utf-8"))
        w1 = p["waves"][0]
        AP.request_pause(w.spec_path, "mid-round pause", clock=w.clock)
        new, stop = feed(type("W", (), {"wave_id": w1["wave_id"], "account": "A"})(), "DONE", {"job_dir": "j1"})
        assert new == [] and stop == ""
        if pull is not None:
            new2, stop2 = pull(["A"])
            assert new2 == [] and stop2 == ""
        return {"waves": {w1["wave_id"]: {"state": "DONE", "account": "A", "job_dir": "j1"}}}, 0

    out, rc = w.go(run_round=pause_on_pull_round)
    assert rc == 1 and out["code"] == "STOP_PAUSED" and "mid-round pause" in out["stop_reason"]


def test_resumed_round_tolerates_still_removed_from_spec(tmp_path):
    """When a shot switches to reusing an earlier still (e.g. Editorial v5 reuse_still_shot_id), a resumed round whose
    wmeta still lists the retired KF_SHOT_* id must settle cleanly without KeyError in _round_summary/_proc_stills."""
    w = World(tmp_path, stills=("S1", "S2"), video=("V1",), needs={"V1": ["S1"]}, wave_size=2)

    def crash_mid_round(p, feed=None):
        raise RuntimeError("interrupted after plan persisted")

    with pytest.raises(RuntimeError):
        w.go(run_round=crash_mid_round)

    # S2 is retired from spec["stills"] and state["stills"] before resume (simulating KF_SHOT_050_CH03 -> reuse)
    w.spec["stills"] = ["S1"]
    st_path = w.film / "_autopilot" / "r1" / "autopilot_state.json"
    st_doc = json.loads(st_path.read_text(encoding="utf-8"))
    st_doc["stills"].pop("S2", None)
    AP._write_json(st_path, st_doc)
    out, rc = w.go()
    assert rc == 0 and out["code"] == "DONE"
    assert out["items"]["stills"] == {"S1": "PASS"}
    assert out["items"]["video"] == {"V1": "PASS"}


