"""THROUGHPUT_WP1 item 5 (scheduler): balanced packing, pull-mode follow-ups, spec prune, retry variants, early re-key,
Phase A still ordering. Tmp dirs and fakes only: no Muse, no network, no account."""
from __future__ import annotations

import json
import math
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from film_pipeline.agentic import lane_autopilot as AP  # noqa: E402
from film_pipeline.agentic import lane_runner as LR  # noqa: E402
from test_lane_runner import (Fake, _only_live_pid_is_alive, entry, journal_files, journal_of,  # noqa: E402,F401
                              make_plan, run, seed_journal, wave)
from test_s1_autopilot import World  # noqa: E402


@pytest.fixture(autouse=True)
def _no_real_probe_db(monkeypatch):
    monkeypatch.setenv("AFP_AUTOPILOT_NO_PROBE_CHECK", "1")
    monkeypatch.setenv("AFP_MIN_FREE_GB", "1")


# -- 5a: pack_sizes -------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("n,free,cap,want", [
    (9, 5, 6, [2, 2, 2, 2, 1]),   # the AP1 case: 5 waves on 5 free accounts, not [6, 3]
    (9, 1, 6, [5, 4]),            # one free account: still never above the cap
    (3, 5, 6, [1, 1, 1]),         # never more waves than ids
    (13, 2, 6, [5, 4, 4]),        # the cap bounds the wave count from below
    (12, 2, 6, [6, 6]),
    (1, 5, 6, [1]),
    (0, 5, 6, []),
    (7, 0, 6, [4, 3]),            # 0 free counts as 1
])
def test_pack_sizes_balances_over_free_accounts(n, free, cap, want):
    assert AP.pack_sizes(n, free, cap) == want


def test_pack_sizes_never_yields_an_empty_or_oversized_wave():
    for n in range(0, 31):
        for free in range(0, 9):
            for cap in range(1, 7):
                sizes = AP.pack_sizes(n, free, cap)
                assert sum(sizes) == n and all(0 < z <= cap for z in sizes), (n, free, cap, sizes)
                if n:
                    assert len(sizes) == max(min(max(free, 1), n), math.ceil(n / cap))
                    assert max(sizes) - min(sizes) <= 1


def test_named_ids_is_word_bounded():
    reason = "SPEC_FAILED KF_LEAD_FACE_WEAK: S402: lead face 9% of frame"
    assert LR.named_ids(reason, ["S402", "S40", "S4020", "S402__dp"]) == {"S402"}
    assert LR.named_ids("", ["S402"]) == set()


# -- 5b: runner pull -------------------------------------------------------------------------------------------------
def _waves(tmp: Path, *wids: str) -> List[LR.Wave]:
    return make_plan(tmp, [wave(w) for w in wids])["waves"]


def _runner(plan, fake, **kw):
    return LR.LaneRunner(plan, runner=fake, sleep=lambda s: None, base_env={}, **kw)


def test_runner_waits_for_an_owed_pull_and_runs_the_pulled_wave(tmp_path):
    plan = make_plan(tmp_path, [wave("w1")], accounts=("A", "B"))
    fed, pulls, live, peak = [], [], [0], [0]
    lock = threading.Lock()

    def feed(w, state, detail):
        fed.append(w.wave_id)
        return [], ""   # pull mode: the feed only processes

    def pull(idle):
        with lock:
            live[0] += 1
            peak[0] = max(peak[0], live[0])
        try:
            pulls.append(list(idle))
            assert set(idle) <= {"A", "B"}
            # the pulled wave exists only once w1 was fed: the run must not end between the feed and this pull
            return (_waves(tmp_path, "p1") if fed == ["w1"] else []), ""
        finally:
            with lock:
                live[0] -= 1

    out = _runner(plan, Fake(), feed=feed, pull=pull).run()
    assert out["waves"]["p1"]["state"] == "DONE" and out["waves"]["w1"]["state"] == "DONE"
    assert not out["stop_reason"] and fed == ["w1", "p1"]
    assert peak[0] == 1                       # one pull at a time
    assert 1 <= len(pulls) <= len(fed) + 1    # one pull per state change (start + each feed), never a busy loop


def test_runner_pull_error_and_invalid_pull_stop_the_run(tmp_path):
    plan = make_plan(tmp_path, [wave("w1")], accounts=("A",))

    def boom(idle):
        raise ValueError("bad pull")
    out = _runner(plan, Fake(), feed=lambda w, s, d: ([], ""), pull=boom).run()
    assert out["stop_reason"].startswith("PULL_ERROR: ValueError: bad pull")

    plan = make_plan(tmp_path, [wave("w1")], accounts=("A",))
    calls = []

    def dup(idle):
        calls.append(1)
        return _waves(tmp_path, "w1"), ""   # an id that already exists
    out = _runner(plan, Fake(), feed=lambda w, s, d: ([], ""), pull=dup).run()
    assert out["stop_reason"].startswith("PULL_INVALID: a fed wave id already exists")


def test_runner_without_pull_is_unchanged_and_pull_needs_a_feed(tmp_path):
    plan = make_plan(tmp_path, [wave("w1"), wave("w2")])
    r = _runner(plan, Fake(), feed=lambda w, s, d: ([], ""))
    assert r.pull is None and not r._pull_owed()
    assert r.run()["counts"]["DONE"] == 2
    r = _runner(make_plan(tmp_path, [wave("w1")]), Fake(), pull=lambda idle: (_waves(tmp_path, "p9"), ""))
    out = r.run()
    assert r.pull is None and "p9" not in out["waves"] and out["counts"]["DONE"] == 1


def test_idle_accounts_leave_out_accounts_owed_to_queued_waves(tmp_path):
    plan = make_plan(tmp_path, [wave("w1"), wave("w2")], accounts=("A", "B", "C"))
    r = _runner(plan, Fake(), feed=lambda w, s, d: ([], ""), pull=lambda idle: ([], ""))
    r.waves["w1"].state, r.waves["w1"].account = "RUNNING", "A"
    assert r._idle_accounts() == ["B"]   # C is owed to the queued w2


# -- 5b: runner spec prune ------------------------------------------------------------------------------------------
class PruneFake(Fake):
    """The spec refuses the ids in ``refuse`` by name (as KF_LEAD_FACE_WEAK does) and accepts the rest."""

    def __init__(self, refuse=()) -> None:
        super().__init__()
        self.refuse = set(refuse)
        self.specs: List[List[str]] = []
        self.at_acquire: List[Dict[str, Any]] = []
        self.logs: Path = Path(".")

        def acquire(acct, wave_id):
            self.at_acquire.extend(journal_of(self.logs))   # what custody holds before the lease
            return {"ok": True, "code": "OK", "lease": {"lease_token": "tok"}}
        self.acquire = acquire

    def __call__(self, argv, cwd, env, stdin_text, err_path):
        a = list(argv)
        if a[2] == "muse_studio.cli" and a[3] == "lane-design":
            ids = self._opt(a, "--ids").split(",")
            with self.lock:
                self.specs.append(ids)
            bad = [i for i in ids if i in self.refuse]
            if bad:
                return 3, json.dumps({"ok": False, "code": "KF_LEAD_FACE_WEAK", "broker_children": [],
                                      "reason": "; ".join(f"{i}: lead face too small" for i in bad)})
            return 0, json.dumps({"ok": True, "code": "OK", "broker_children": [f"K{i}" for i in ids]})
        return super().__call__(argv, cwd, env, stdin_text, err_path)


def _prune_run(tmp: Path, refuse, **extra):
    tmp.mkdir(parents=True, exist_ok=True)
    fake = PruneFake(refuse)
    fake.logs = tmp / "logs"
    out = run(make_plan(tmp, [wave("w1")], accounts=("A",), **extra), fake)
    return out, fake


def test_spec_prune_drops_only_the_named_shot_before_any_lease(tmp_path):
    out, fake = _prune_run(tmp_path, {"s1"}, spec_prune=True)
    row = out["waves"]["w1"]
    assert row["state"] == "DONE" and row["spec_dropped"] == ["s1"]
    assert row["spec_dropped_reason"].startswith("SPEC_FAILED KF_LEAD_FACE_WEAK") and "s1:" in row["spec_dropped_reason"]
    assert fake.specs == [["s1", "s2"], ["s2"]]
    # H1 (Codex pre-review): the custody entry written before the lease already names the dropped shot
    (e,) = [x for x in fake.at_acquire if x.get("wave_id") == "w1"]
    assert e["spec_dropped"] == ["s1"]


def test_spec_prune_naming_every_id_or_switched_off_fails_the_wave(tmp_path):
    out, fake = _prune_run(tmp_path / "a", {"s1", "s2"}, spec_prune=True)
    assert out["waves"]["w1"]["state"] == "FAILED" and fake.specs == [["s1", "s2"]] and not fake.of("acquire")
    out, fake = _prune_run(tmp_path / "b", {"s1"})   # spec_prune defaults to False: today's behaviour
    assert out["waves"]["w1"]["state"] == "FAILED" and fake.specs == [["s1", "s2"]]
    assert "spec_dropped" not in out["waves"]["w1"] and not fake.of("acquire")


def test_a_pruned_wave_is_credited_on_resume_with_the_kept_children_only(tmp_path):
    waves = [wave("w1")]
    failing = Fake()
    failing.producer_rc = lambda a, w: 1
    prior = run(make_plan(tmp_path, waves, accounts=("A",), spec_prune=True), failing)
    assert prior["waves"]["w1"]["state"] == "FAILED"
    state_file = tmp_path / "logs" / "runner_state.json"
    recorded = state_file.read_text(encoding="utf-8")
    for stale in journal_files(tmp_path / "logs"):
        stale.unlink()

    def resume(**kw):
        state_file.write_text(recorded, encoding="utf-8")
        for stale in journal_files(tmp_path / "logs"):
            stale.unlink()
        seed_journal(tmp_path / "logs", entry("w1", "A", **kw))
        fake = Fake()
        fake.intake_override = lambda w, n: {"ok": True, "code": "OK", "state": "SETTLED",
                                             "children": [{"slot_id": "s2", "state": "REGISTERED"}]}
        return run(make_plan(tmp_path, waves, accounts=("A",), resume=True, spec_prune=True), fake), fake

    out, fake = resume(spec_dropped=["s1"], spec_dropped_reason="SPEC_FAILED KF_LEAD_FACE_WEAK: s1: small")
    assert out["resumed"]["waves_skipped"] == ["w1"] and fake.of("pool_runner") == []
    assert out["waves"]["w1"]["spec_dropped"] == ["s1"]
    out, fake = resume()   # no prune on record: one child for a two-shot wave is not this wave's custody
    assert "w1" not in out["resumed"]["waves_skipped"] and fake.of("pool_runner")


# -- autopilot: pull mode end to end --------------------------------------------------------------------------------
NINE = tuple(f"V{i}" for i in range(1, 10))


class PullWorld(World):
    """World with five accounts and a serial runner that pulls (start + after each feed) like LaneRunner does: idle =
    the accounts not owed to a queued wave."""

    def __init__(self, tmp: Path, **kw: Any) -> None:
        super().__init__(tmp, **kw)
        self.spec.update(accounts=list("ABCDE"), streaming=True)
        self.pulls: List[Any] = []

    def run_round(self, plan_path, feed=None, pull=None):
        plan = json.loads(Path(plan_path).read_text(encoding="utf-8"))
        queue = list(plan["waves"])
        self.rounds.append([w["wave_id"] for w in queue])
        accts = list(plan["accounts"])
        rows: Dict[str, Any] = {}
        stop = [self.stop_reason]

        def take(new):
            queue.extend({"wave_id": w.wave_id, "kind": w.kind, "ids": list(w.ids), "spec_args": list(w.spec_args)}
                         for w in new)

        def do_pull():
            if pull is None or stop[0]:
                return
            idle = accts[:max(0, len(accts) - len(queue))]
            new, pstop = pull(list(idle))
            self.pulls.append((idle, [list(w.ids) for w in new]))
            take(new)
            stop[0] = stop[0] or pstop

        do_pull()
        while queue and not stop[0]:
            wd = queue.pop(0)
            row = self.exec_wave(wd)
            rows[wd["wave_id"]] = row
            if feed is not None:
                new, fstop = feed(SimpleNamespace(wave_id=wd["wave_id"], account="A"), row.get("state") or "DONE",
                                  {k: v for k, v in row.items() if k != "state"})
                assert pull is None or not new   # pull mode: a feed never pushes follow-ups
                take(new)
                stop[0] = stop[0] or fstop
            do_pull()
        for wd in queue:
            rows[wd["wave_id"]] = {"state": "NOT_RUN", "reason": "stopped"}
        return ({"stop_reason": stop[0], "waves": rows,
                 "accounts": {a: {"retired": "", "retired_kind": "", "quota_out": False} for a in accts}},
                4 if stop[0] else 0)


def _nine(tmp: Path, **kw: Any) -> PullWorld:
    return PullWorld(tmp, stills=("S1",), video=NINE, needs={v: ["S1"] for v in NINE}, **kw)


def test_pull_mode_packs_nine_shots_over_five_free_accounts(tmp_path):
    w = _nine(tmp_path)
    out, code = w.go()
    assert (code, out["code"]) == (0, "DONE"), out
    assert all(out["items"]["video"][v] == "PASS" for v in NINE)
    vids = [x["wave"] for x in w.sent if x["wave"]["kind"] == "video"]
    assert sorted((len(x["ids"]) for x in vids), reverse=True) == [2, 2, 2, 2, 1]
    assert sorted(i for x in vids for i in x["ids"]) == sorted(NINE)
    assert all(x["wave"]["ids"] for x in w.sent)                       # no 0-child wave
    (built,) = [p for p in w.pulls if p[1]]                            # one pull built all five, on five idle accounts
    assert len(built[0]) == 5 and len(built[1]) == 5
    assert w.pulls[0][1] == []                                         # the first pull: S1 in flight, nothing ready


def test_push_mode_round_runner_without_pull_keeps_the_old_packing(tmp_path):
    w = World(tmp_path, stills=("S1",), video=NINE, needs={v: ["S1"] for v in NINE}, streaming=True,
              accounts=list("ABCDE"))
    out, code = w.go()
    assert (code, out["code"]) == (0, "DONE")
    vids = [x["wave"] for x in w.sent if x["wave"]["kind"] == "video"]
    assert [len(x["ids"]) for x in vids] == [6, 3]                     # World.run_round has no pull: push, cap chunks


def test_pull_mode_crash_after_fed_waves_are_saved_resumes_without_a_second_send(tmp_path, monkeypatch):
    w = _nine(tmp_path)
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
    assert st["current"] is not None and len(st["fed_waves"]) == 5
    assert not any(x["wave"]["kind"] == "video" for x in w.sent)       # the crash came before the pull returned
    out, code = w.go()
    assert (code, out["code"]) == (0, "DONE"), out
    sent_ids = [i for x in w.sent if x["wave"]["kind"] == "video" for i in x["wave"]["ids"]]
    assert sorted(sent_ids) == sorted(NINE)                            # each shot sent once: the replay re-runs F1's waves
    assert sorted(x["wave_id"] for x in st["fed_waves"]) == sorted(
        x["wave"]["wave_id"] for x in w.sent if x["wave"]["kind"] == "video")


def test_on_pull_with_no_idle_account_builds_nothing(tmp_path):
    w = _nine(tmp_path)
    seen = []

    def run_round(plan_path, feed=None, pull=None):
        seen.append(pull([]))
        return w.run_round(plan_path, feed=feed, pull=pull)
    out, code = w.go(run_round=run_round)
    assert seen[0] == ([], "") and code == 0


def test_free_count_reads_the_broker_check_and_survives_its_errors():
    ctx = SimpleNamespace(free_check=lambda a: ["A", "C", "Z"])
    assert AP.Ctx.free_count(ctx, ["A", "B", "C"]) == 2
    ctx.free_check = lambda a: []
    assert AP.Ctx.free_count(ctx, ["A", "B"]) == 1                    # never 0: one wave can always be built

    def boom(a):
        raise OSError("db locked")
    ctx.free_check = boom
    assert AP.Ctx.free_count(ctx, ["A", "B", "C"]) == 3


# -- autopilot: a spec-dropped shot ---------------------------------------------------------------------------------
class DropWorld(World):
    def exec_wave(self, wd, prefix="j-"):
        if wd["kind"] == "video" and "V1" in wd["ids"] and not getattr(self, "dropped", False):
            self.dropped = True
            row = super().exec_wave({**wd, "ids": [i for i in wd["ids"] if i != "V1"]}, prefix)
            self.sent[-1] = {"wave": wd}
            return {**row, "spec_dropped": ["V1"], "spec_dropped_reason": "SPEC_FAILED KF_LEAD_FACE_WEAK: V1: small face"}
        return super().exec_wave(wd, prefix)


def test_a_spec_dropped_shot_is_refunded_and_flagged_and_its_mates_settle(tmp_path):
    w = DropWorld(tmp_path, stills=("S1",), video=("V1", "V2"), needs={"V1": ["S1"], "V2": ["S1"]})
    out, code = w.go()
    st = w.state()
    assert st["video"]["V1"]["status"] == "FLAGGED" and st["video"]["V1"]["attempts"] == 0
    assert st["video"]["V1"]["reason"].startswith("SPEC_FAILED KF_LEAD_FACE_WEAK")
    assert st["video"]["V2"]["status"] == "PASS" and code == 1


# -- 5c: retry variants + early re-key ------------------------------------------------------------------------------
def test_a_rejected_retry_goes_as_two_parallel_takes_when_accounts_are_free(tmp_path):
    w = PullWorld(tmp_path, stills=(), video=("V1",), needs={})
    w.video_script["V1"] = [("QC_REJECT", ["DEFECT_HARD_CUT"]), "PASS"]
    out, code = w.go()
    assert (code, out["code"]) == (0, "DONE"), out
    second = [x["wave"] for x in w.sent if x["wave"]["kind"] == "video"][1:]
    takes = sorted(a["spec_args"][a["spec_args"].index("--take-index") + 1] for a in second)
    assert takes == ["1", "2"] and all("--parallel-take" in a["spec_args"] for a in second)


class UnverifiedVariantWorld(PullWorld):
    """Retry variants: take 1 registers but its QC is never proven; take 2 fails at prepare (no job dir)."""

    def exec_wave(self, wd, prefix="j-"):
        sargs = wd["spec_args"]
        if wd["kind"] == "video" and "--parallel-take" in sargs:
            if sargs[sargs.index("--take-index") + 1] == "2":
                return {"state": "FAILED", "account": "A", "reason": "PREPARE_FAILED: busy"}
            row = super().exec_wave(wd, prefix)
            self.report["passed_clips"].pop("V1", None)   # this wave's QC never refreshed the report
            self.report["failed_or_missing"] = []
            (self.muse / "qc_audit_report.json").write_text(json.dumps(self.report), encoding="utf-8")
            return {**row, "state": "FAILED", "qc_unverified": True, "reason": "QC_UNVERIFIED"}
        return super().exec_wave(wd, prefix)


def test_a_qc_unverified_variant_take_is_not_lost_when_the_sibling_take_settles_last(tmp_path):
    # Codex final review H: take 1 REGISTERED + qc_unverified was skipped while take 2 was pending; take 2's row (no job
    # dir) then read an empty report -> MISSING -> a new version of a shot with a registered take.
    w = UnverifiedVariantWorld(tmp_path, stills=(), video=("V1",), needs={})
    w.video_script["V1"] = [("QC_REJECT", ["DEFECT_HARD_CUT"])]
    out, code = w.go()
    st = w.state()
    assert (st["video"]["V1"]["status"], st["video"]["V1"]["reason"]) == ("FLAGGED", "QC_UNVERIFIED")
    vids = [x["wave"] for x in w.sent if x["wave"]["kind"] == "video"]
    assert len(vids) == 2 and "--parallel-take" in vids[1]["spec_args"]   # first send + take 1; no new version


class UnverifiedHeldVariantWorld(PullWorld):
    """Retry variants: take 1 registers with QC never proven; take 2 is held (custody ambiguous) and reconciled later,
    while the report still holds the first send's HARD_CUT reject."""

    def exec_wave(self, wd, prefix="j-"):
        sargs = wd["spec_args"]
        if wd["kind"] == "video" and "--parallel-take" in sargs:
            self.sent.append({"wave": wd})
            if sargs[sargs.index("--take-index") + 1] == "2":
                return {"state": "DONE", "account": "A", "job_dir": f"{prefix}{wd['wave_id']}",
                        "children": [("V1", "AMBIGUOUS")]}
            return {"state": "FAILED", "account": "A", "job_dir": f"{prefix}{wd['wave_id']}",
                    "children": [("V1", "REGISTERED")], "qc_unverified": True, "reason": "QC_UNVERIFIED"}
        return super().exec_wave(wd, prefix)


def test_a_qc_unverified_variant_take_is_not_lost_when_the_held_sibling_is_reconciled(tmp_path):
    # Codex final review r2 H: the held sibling's reconcile read the stale reject and routed a retry (a new version).
    w = UnverifiedHeldVariantWorld(tmp_path, stills=(), video=("V1",), needs={})
    w.video_script["V1"] = [("QC_REJECT", ["DEFECT_HARD_CUT"])]
    out, code = w.go()
    st = w.state()
    assert (st["video"]["V1"]["status"], st["video"]["V1"]["reason"]) == ("FLAGGED", "QC_UNVERIFIED")
    assert not st["held"]
    vids = [x["wave"] for x in w.sent if x["wave"]["kind"] == "video"]
    assert len(vids) == 3 and all("--parallel-take" in v["spec_args"] for v in vids[1:])   # no new version


def test_retry_variants_off_keeps_a_single_retry(tmp_path):
    w = PullWorld(tmp_path, stills=(), video=("V1",), needs={}, retry_variants=False)
    w.video_script["V1"] = [("QC_REJECT", ["DEFECT_HARD_CUT"]), "PASS"]
    out, code = w.go()
    vids = [x["wave"] for x in w.sent if x["wave"]["kind"] == "video"]
    assert code == 0 and len(vids) == 2 and not any("--parallel-take" in v["spec_args"] for v in vids)


def test_the_second_hard_cut_re_keys_the_still_instead_of_a_blind_third_send(tmp_path):
    w = World(tmp_path, stills=("S1",), video=("V1",), max_attempts_per_shot=3)
    w.video_script["V1"] = [("QC_REJECT", ["DEFECT_HARD_CUT"]), ("QC_REJECT", ["DEFECT_HARD_CUT"]), "PASS"]
    out, code = w.go()
    st = w.state()
    assert (code, out["code"]) == (0, "DONE"), out
    kinds = [x["wave"]["kind"] for x in w.sent]
    assert kinds == ["stills", "video", "video", "stills", "video"]   # the 2nd HARD_CUT restages S1 first
    assert st["stills"]["S1"]["take_index"] == 2
    assert any(a.startswith("early_rekey:HARD_CUT") for a in st["video"]["V1"]["route"]["actions"])


def test_a_repeat_defect_with_a_passed_sharer_keeps_the_router_retry(tmp_path):
    w = World(tmp_path, stills=("S1",), video=("V1", "V2"), needs={"V1": ["S1"], "V2": ["S1"]},
              max_attempts_per_shot=3)
    w.video_script["V1"] = [("QC_REJECT", ["DEFECT_HARD_CUT"]), ("QC_REJECT", ["DEFECT_HARD_CUT"]), "PASS"]
    out, code = w.go()
    st = w.state()
    assert st["video"]["V2"]["status"] == "PASS" and st["video"]["V1"]["status"] == "PASS"
    assert st["stills"]["S1"]["take_index"] == 1                      # no re-key under a PASSed sharer
    assert not any(a.startswith("early_rekey") for a in (st["video"]["V1"].get("route") or {}).get("actions", []))


# -- 5d: Phase A per character --------------------------------------------------------------------------------------
def _turnaround_world(tmp: Path) -> World:
    w = World(tmp, stills=("CHAR_A", "CHAR_A__front", "CHAR_B"), video=(), needs={})
    doc = json.loads((w.muse / "design_stills.json").read_text(encoding="utf-8"))
    for it in doc["items"]:
        if it["shot_id"] == "CHAR_A":
            it["design_kind"] = "anchor"
        elif it["shot_id"] == "CHAR_A__front":
            it.update(design_kind="turnaround", extra_refs=["assets/setups/CHAR_A.png"])
    (w.muse / "design_stills.json").write_text(json.dumps(doc), encoding="utf-8")
    return w


def test_a_turnaround_waits_for_its_anchor_to_pass(tmp_path):
    w = _turnaround_world(tmp_path)
    out, code = w.go()
    assert (code, out["code"]) == (0, "DONE"), out
    waves = [x["wave"]["ids"] for x in w.sent]
    first = next(i for i, ids in enumerate(waves) if "CHAR_A" in ids)
    view = next(i for i, ids in enumerate(waves) if "CHAR_A__front" in ids)
    assert first < view and "CHAR_A__front" not in waves[first] and "CHAR_B" in waves[first]


def test_a_flagged_anchor_flags_its_views_without_a_send(tmp_path):
    w = _turnaround_world(tmp_path)
    w.still_script["CHAR_A"] = ["NOT_RUN"]
    out, code = w.go()
    st = w.state()
    assert st["stills"]["CHAR_A"]["status"] == "FLAGGED"
    assert st["stills"]["CHAR_A__front"]["status"] == "FLAGGED"
    assert st["stills"]["CHAR_A__front"]["reason"] == "STILL_DEP_FLAGGED:CHAR_A"
    assert not any("CHAR_A__front" in x["wave"]["ids"] for x in w.sent)


def test_still_deps_drop_cycles(tmp_path):
    w = World(tmp_path, stills=("P1", "P2"), video=(), needs={})
    doc = json.loads((w.muse / "design_stills.json").read_text(encoding="utf-8"))
    for it in doc["items"]:
        it["extra_refs"] = ["assets/setups/P2.png" if it["shot_id"] == "P1" else "assets/setups/P1.png"]
    (w.muse / "design_stills.json").write_text(json.dumps(doc), encoding="utf-8")
    out, code = w.go()
    assert (code, out["code"]) == (0, "DONE")   # a cycle never deadlocks: both go
