"""WAVE_SCHEDULER_V1 (docs/production/WAVE_SCHEDULER_V1.md): packing, redo pooling, timeout requeue, held-long, flag-OFF."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from film_pipeline.agentic import wave_scheduler as WS  # noqa: E402
from test_wp1_scheduler import NINE, PullWorld, _no_real_probe_db  # noqa: E402,F401
from test_s1_autopilot import World  # noqa: E402


def _flag(w: World, on: Any = True) -> World:
    (w.muse / "story_bible.json").write_text(json.dumps({"world_rules": {"wave_scheduler_v1": on}}), encoding="utf-8")
    return w


def _video_sizes(w: World) -> List[List[str]]:
    return [list(x["wave"]["ids"]) for x in w.sent if x["wave"]["kind"] == "video"]


def _plans(w: World) -> Dict[str, bytes]:
    root = w.film / "_autopilot" / "r1"
    return {p.parent.name: p.read_bytes() for p in sorted(root.glob("round_*/plan.json"))}


# ---- pure packing ---------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("n,cap,last,want", [
    (0, 6, True, []), (1, 6, True, [1]), (9, 6, True, [5, 4]), (20, 6, True, [5, 5, 5, 5]), (6, 6, True, [6]),
    (1, 6, False, []), (2, 6, False, []), (3, 6, False, [3]), (7, 6, False, [6]), (9, 6, False, [6, 3]),
    (13, 6, False, [6, 6]), (5, 4, False, [4]), (6, 4, False, [4, 2]), (31, 6, False, [6, 6, 6, 6, 6]),
])
def test_full_sizes(n, cap, last, want):
    got = WS.full_sizes(n, cap, last)
    assert got == want
    assert all(0 < z <= cap for z in got) and sum(got) <= n and (sum(got) == n or not last)


def test_min_fill_is_half_a_batch():
    assert (WS.min_fill(6), WS.min_fill(4), WS.min_fill(1)) == (3, 2, 1)


def test_enabled_needs_a_literal_true():
    assert WS.enabled({"world_rules": {"wave_scheduler_v1": True}})
    assert not any(WS.enabled(b) for b in ({}, None, [], {"world_rules": {"wave_scheduler_v1": "true"}},
                                            {"world_rules": {"wave_scheduler_v1": 1}}, {"world_rules": []}))


# ---- autopilot under the flag ---------------------------------------------------------------------------------------
def test_flag_on_packs_nine_ready_shots_into_two_batches_not_five(tmp_path):
    w = _flag(PullWorld(tmp_path, stills=("S1",), video=NINE, needs={v: ["S1"] for v in NINE}))
    out, code = w.go()
    assert (code, out["code"]) == (0, "DONE"), out
    assert sorted(len(x) for x in _video_sizes(w)) == [4, 5]          # flag OFF: [2, 2, 2, 2, 1]
    assert sorted(i for x in _video_sizes(w) for i in x) == sorted(NINE)


def test_flag_on_round_plans_run_speed_t_with_the_timeout_and_without_the_round_full_qc(tmp_path):
    w = _flag(PullWorld(tmp_path, stills=(), video=("V1", "V2"), needs={}))
    w.spec["world_rules"] = {"other_rule": 1}
    out, code = w.go()
    assert code == 0, out
    for raw in _plans(w).values():
        plan = json.loads(raw)
        assert plan["world_rules"] == {"other_rule": 1, "speed_t_v1": True}
        assert plan["producer_timeout_s"] == WS.DEFAULT_PRODUCER_TIMEOUT_S and plan["qc_full_audit"] is False
    assert any(c[3] == "qc-audit" for c in w.muse_calls)               # the one full QC: final_audit


def test_flag_on_keeps_a_spec_producer_timeout(tmp_path):
    w = _flag(PullWorld(tmp_path, stills=(), video=("V1",), needs={}, producer_timeout_s=900))
    w.go()
    assert {json.loads(p)["producer_timeout_s"] for p in _plans(w).values()} == {900}


def test_redos_are_pooled_into_one_batch_and_no_single_shot_batch_while_work_is_in_flight(tmp_path):
    vids = tuple(f"V{i}" for i in range(1, 9))
    w = _flag(PullWorld(tmp_path, stills=(), video=vids, needs={}))
    w.video_script["V1"] = [("QC_REJECT", ["DEFECT_HARD_CUT"]), "PASS"]
    w.video_script["V5"] = [("QC_REJECT", ["DEFECT_HARD_CUT"]), "PASS"]
    out, code = w.go()
    assert (code, out["code"]) == (0, "DONE"), out
    sizes = _video_sizes(w)
    assert sizes[:2] == [list(vids[:4]), list(vids[4:])]               # 8 at the start: [4, 4]
    assert sizes[2:] == [["V1", "V5"]]                                 # V1 waited for V5: one pooled redo batch
    assert [["V1"]] not in [new for _, new in w.pulls]                  # V1 alone was held, not queued
    assert not any("--parallel-take" in x["wave"]["spec_args"] for x in w.sent)   # one take per redo (retry variants off)
    st = w.state()
    assert st["video"]["V1"]["attempts"] == 2 and st["video"]["V5"]["attempts"] == 2


def test_wave_min_fill_one_turns_the_hold_off(tmp_path):
    vids = tuple(f"V{i}" for i in range(1, 9))
    w = _flag(PullWorld(tmp_path, stills=(), video=vids, needs={}, wave_min_fill=1))
    w.video_script["V1"] = [("QC_REJECT", ["DEFECT_HARD_CUT"]), "PASS"]
    out, code = w.go()
    assert code == 0, out
    assert [new for _, new in w.pulls if new][-1] == [["V1"]]           # queued behind V5-V8, not held to the end
    assert _video_sizes(w)[2] == ["V1"]


class TimeoutWorld(PullWorld):
    """The first wave of V1 is cut by producer_timeout_s (exit 124) and the intake classifies it as failed."""

    def __init__(self, tmp: Path, **kw: Any) -> None:
        super().__init__(tmp, **kw)
        self.timed_out = False

    def exec_wave(self, wd, prefix="j-"):
        if wd["kind"] == "video" and "V1" in wd["ids"] and not self.timed_out:
            self.timed_out = True
            row = super().exec_wave(wd, prefix)
            self.report["passed_clips"].pop("V1", None)
            self.report["failed_or_missing"].append({"shot_id": "V1", "reason": "PRODUCER_TIMEOUT", "defects": []})
            (self.muse / "qc_audit_report.json").write_text(json.dumps(self.report), encoding="utf-8")
            row.update(state="FAILED", exit_code=124, reason="LANE_PRODUCER_FAILED: exit 124",
                       children=[(i, "FAILED") if i == "V1" else (i, c) for i, c in row["children"]])
            return row
        return super().exec_wave(wd, prefix)


def test_a_timed_out_shot_is_requeued_into_the_next_pooled_batch(tmp_path):
    w = _flag(TimeoutWorld(tmp_path, stills=(), video=("V1", "V2", "V3"), needs={}))
    out, code = w.go()
    assert (code, out["code"]) == (0, "DONE"), out
    sizes = _video_sizes(w)
    assert sizes[0] == ["V1", "V2", "V3"] and sizes[1:] == [["V1"]]    # last wave: nothing else can join
    assert w.state()["video"]["V1"]["attempts"] == 2


def test_a_held_job_past_its_limit_never_resends_and_the_rest_of_the_film_goes_on(tmp_path):
    w = _flag(World(tmp_path, stills=(), video=("V1", "V2"), needs={}, wave_size=1))
    w.video_script["V1"] = ["LANE_CUSTODY_AMBIGUOUS"]
    held_job = []

    def custody(jd, info):
        if "V1" in (info.get("slots") or []):
            held_job.append(jd)
            return False, ""
        return True, ""
    w.custody = custody
    out, code = w.go()
    sent = [i for x in _video_sizes(w) for i in x]
    assert sent.count("V1") == 1                                       # never resent over the held slot
    assert "V2" in sent and out["code"] == "STOP_HELD" and out["held"] == ["V1"]
    assert w.state()["video"]["V2"]["status"] == "PASS"
    assert [c[3] for c in w.muse_calls].count("qc-audit") == 1          # the stop still gets its one full QC (H2)


def _audits(w: World) -> int:
    return [c[3] for c in w.muse_calls].count("qc-audit")


def test_a_stop_with_no_pass_shot_still_runs_one_full_qc(tmp_path):
    w = _flag(World(tmp_path, stills=(), video=("V1",), needs={}))
    w.video_script["V1"] = ["LANE_CUSTODY_AMBIGUOUS"]
    w.custody = lambda jd, info: (False, "")
    out, code = w.go()
    assert out["code"] == "STOP_HELD" and _audits(w) == 1               # Codex r2 H: zero PASS is no excuse


def test_flag_off_stop_with_no_pass_runs_no_full_qc_as_before(tmp_path):
    w = World(tmp_path, stills=(), video=("V1",), needs={})
    w.video_script["V1"] = ["LANE_CUSTODY_AMBIGUOUS"]
    w.custody = lambda jd, info: (False, "")
    out, code = w.go()
    assert out["code"] == "STOP_HELD" and _audits(w) == 0


def test_a_disk_stop_runs_no_full_qc(tmp_path):
    w = _flag(World(tmp_path, stills=(), video=("V1", "V2"), needs={}, wave_size=1, max_disk_wait_s=0))
    real = w.exec_wave

    def exec_wave(wd, prefix="j-"):
        row = real(wd, prefix)
        w.free = 0   # the disk floor is crossed after the first send
        return row
    w.exec_wave = exec_wave
    out, code = w.go()
    assert out["code"] == "STOP_DISK" and w.state()["video"]["V1"]["status"] == "PASS"
    assert _audits(w) == 0                                              # Codex r2 M: no clip copies past the floor


def test_flag_on_writes_the_wall_breakdown(tmp_path):
    w = _flag(PullWorld(tmp_path, stills=(), video=("V1", "V2"), needs={}))
    w.go()
    doc = json.loads((w.film / "_autopilot" / "r1" / "wall_breakdown.json").read_text(encoding="utf-8"))
    assert doc["video_batch_sizes"] == {"2": 1} and doc["single_shot_video_batches"] == 0
    assert set(doc["summary_min"]) == {"idle", "video_wait", "stills", "qc", "assemble"}


def test_wall_breakdown_attribution_and_slot_use():
    rows = [{"stage": "lane_producer", "kind": "video", "wave_id": "w1", "start": "1970-01-01T00:00:00Z",
             "end": "1970-01-01T00:10:00Z"},
            {"stage": "assemble", "start": "1970-01-01T00:20:00Z", "end": "1970-01-01T00:30:00Z"}]
    doc = WS.breakdown(rows, {"w1": {"kind": "video", "ids": ["a", "b", "c"]}}, 0.0, 2400.0, 5, 120.0)
    assert doc["summary_min"] == {"idle": 20.0, "video_wait": 10.0, "stills": 0.0, "qc": 0.0, "assemble": 10.0}
    assert doc["wall_min_per_film_min"]["total"] == 20.0
    assert doc["slot_utilisation"] == round(600 * 3 / (5 * 6 * 2400), 3)
    assert doc["mean_slots_per_video_batch"] == 3.0


# ---- flag OFF ---------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("bible", [None, {"world_rules": {"wave_scheduler_v1": False}}, {"world_rules": {}}])
def test_flag_off_plans_and_waves_are_unchanged(tmp_path, bible):
    def run(sub: str, with_bible: bool):
        w = PullWorld(tmp_path / sub, stills=("S1",), video=NINE, needs={v: ["S1"] for v in NINE})
        w.video_script["V2"] = [("QC_REJECT", ["DEFECT_HARD_CUT"]), "PASS"]
        if with_bible and bible is not None:
            (w.muse / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
        out, code = w.go()
        plans = {k: v.replace(str(tmp_path / sub).encode(), b"ROOT").replace(
            json.dumps(str(tmp_path / sub))[1:-1].encode(), b"ROOT") for k, v in _plans(w).items()}
        return out["code"], _video_sizes(w), plans, (w.film / "_autopilot" / "r1" / "wall_breakdown.json").exists()
    base, flagged = run("a", False), run("b", True)
    assert base == flagged
    assert sorted(len(x) for x in base[1][:5]) == [1, 2, 2, 2, 2] and base[3] is False
    for raw in base[2].values():
        plan = json.loads(raw)
        assert "producer_timeout_s" not in plan and "qc_full_audit" not in plan and "world_rules" not in plan
