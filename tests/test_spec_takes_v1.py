"""SPEC_TAKES_V1 (docs/production/WAVE_SCHEDULER_V1.md section 7): spare take 2 on idle accounts, inside the caps."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from film_pipeline.agentic import lane_autopilot as AP  # noqa: E402
from film_pipeline.agentic import spec_takes as SP  # noqa: E402
from test_wp1_scheduler import NINE, PullWorld, _no_real_probe_db  # noqa: E402,F401
from test_wave_scheduler_v1 import _plans, _video_sizes  # noqa: E402

SEVEN = tuple(f"V{i}" for i in range(1, 8))


def _bible(w: PullWorld, **rules: Any) -> PullWorld:
    (w.muse / "story_bible.json").write_text(json.dumps({"world_rules": rules}), encoding="utf-8")
    return w


def _on(w: PullWorld, **extra: Any) -> PullWorld:
    return _bible(w, wave_scheduler_v1=True, spec_takes_v1=True, **extra)


def _framing(w: PullWorld, framing: Dict[str, str]) -> None:
    p = w.muse / "shots_manifest.json"
    doc = json.loads(p.read_text(encoding="utf-8"))
    for s in doc["shots"]:
        if s["shot_id"] in framing:
            s["framing"] = framing[s["shot_id"]]
    p.write_text(json.dumps(doc), encoding="utf-8")


def _arg(wave: Dict[str, Any], flag: str) -> str:
    a = wave["spec_args"]
    return a[a.index(flag) + 1] if flag in a else ""


def _vwaves(w: PullWorld) -> List[Dict[str, Any]]:
    return [x["wave"] for x in w.sent if x["wave"]["kind"] == "video"]


def _take(wave: Dict[str, Any]) -> str:
    return _arg(wave, "--take-index")


# ---- pure helpers -----------------------------------------------------------------------------------------------------
def test_enabled_needs_a_literal_true():
    assert SP.enabled({"world_rules": {"spec_takes_v1": True}})
    assert not any(SP.enabled(b) for b in ({}, None, [], {"world_rules": {"spec_takes_v1": "true"}},
                                            {"world_rules": {"spec_takes_v1": 1}}, {"world_rules": []}))


@pytest.mark.parametrize("shot,want", [
    ({"framing": "Medium close-up", "dialogue": "Come home."}, "dialogue:mcu"),
    ({"framing": "wide shot", "dialogue": ""}, "silent:wide"),
    ({"framing": "medium close-up over-the-shoulder", "dialogue": "Yes"}, "dialogue:ots"),
    ({"framing": "close-up insert"}, "silent:insert"),
    ({"framing": "dutch tilt"}, SP.OTHER), ({}, SP.OTHER),
])
def test_shot_class(shot, want):
    assert SP.shot_class(shot) == want


def test_pass_rates_take_only_valid_overrides():
    rates = SP.pass_rates({"world_rules": {SP.OVERRIDE_KEY: {"silent:wide": 0.9, "silent:ms": 2, "x": True, "y": "0.1"}}})
    assert rates["silent:wide"] == 0.9 and rates["silent:ms"] == SP.DEFAULT_PASS_RATES["silent:ms"]
    assert "x" not in rates and "y" not in rates
    assert SP.max_rate({}) == SP.DEFAULT_MAX_RATE and SP.max_rate({"world_rules": {SP.MAX_RATE_KEY: 0.3}}) == 0.3
    assert SP.max_rate({"world_rules": {SP.MAX_RATE_KEY: -1}}) == SP.DEFAULT_MAX_RATE


def test_rank_lowest_rate_first_stable_and_drops_at_the_ceiling():
    r = {"a": 0.3, "b": 0.1, "c": 0.3, "d": 0.8}.get
    assert SP.rank(["a", "b", "c", "d"], r, 0.8) == ["b", "a", "c"]


def test_measure_counts_per_type_and_overall():
    got = SP.measure([("silent:wide", True), ("silent:wide", False), ("dialogue:mcu", False)])
    assert got == {"*": (3, 1, 0.33), "dialogue:mcu": (1, 0, 0.0), "silent:wide": (2, 1, 0.5)}


# ---- autopilot under the flag -----------------------------------------------------------------------------------------
def test_round_start_puts_a_spare_take2_on_an_idle_account(tmp_path):
    w = _on(PullWorld(tmp_path, stills=(), video=("V1", "V2"), needs={}))
    out, code = w.go()
    assert (code, out["code"]) == (0, "DONE"), out
    t1, sp = _vwaves(w)
    assert (_take(t1), _take(sp)) == ("1", "2")
    assert "--parallel-take" in t1["spec_args"] and "--parallel-take" in sp["spec_args"]   # D25: both opt in
    assert _arg(t1, "--shot-version") == _arg(sp, "--shot-version")
    assert all(len(set(x["ids"])) == len(x["ids"]) for x in _vwaves(w))                  # never 2 takes in 1 batch
    st = w.state()
    assert {v: st["video"][v]["attempts"] for v in ("V1", "V2")} == {"V1": 2, "V2": 2}   # the spare is attempt 2
    assert st["metrics"]["spare_slots"] == 2 and st["sends"] == 4
    assert st["variants_sent_today"]["n"] == 2
    assert all(out["items"]["video"][v] == "PASS" for v in ("V1", "V2"))


def test_pull_puts_spares_of_the_wave_still_in_flight_on_the_freed_account(tmp_path):
    w = _on(PullWorld(tmp_path, stills=(), video=SEVEN, needs={}))
    w.spec["accounts"] = ["A", "B"]
    out, code = w.go()
    assert (code, out["code"]) == (0, "DONE"), out
    waves = _vwaves(w)
    first, second = waves[0]["ids"], waves[1]["ids"]
    assert all(len(x["ids"]) <= 6 and len(set(x["ids"])) == len(x["ids"]) for x in waves)   # batch cap, 1 take/shot
    spares = [x for x in waves if _take(x) == "2"]
    assert len(spares) == 1 and sorted(spares[0]["ids"]) == sorted(second)   # wave 1 settled: its spares dropped
    st = w.state()
    assert all(st["video"][v]["attempts"] == 1 for v in first) and all(st["video"][v]["attempts"] == 2 for v in second)
    assert st["metrics"]["spares_dropped"] == len(first)


def test_a_take1_that_settles_before_any_idle_account_drops_its_spare(tmp_path):
    w = _on(PullWorld(tmp_path, stills=(), video=("V1",), needs={}))
    w.spec["accounts"] = ["A"]
    out, code = w.go()
    assert out["code"] == "DONE"
    assert [_take(x) for x in _vwaves(w)] == ["1"]
    st = w.state()
    assert st["video"]["V1"]["attempts"] == 1 and "spare_ok" not in st["video"]["V1"]
    assert st["metrics"]["spares_dropped"] == 1 and "spare_slots" not in st["metrics"]


def test_the_spare_counts_against_max_attempts(tmp_path):
    w = _on(PullWorld(tmp_path, stills=(), video=("V1",), needs={}, max_attempts_per_shot=2))
    w.video_script["V1"] = [("QC_REJECT", ["DEFECT_HARD_CUT"]), "PASS"]
    out, _ = w.go()
    assert [_take(x) for x in _vwaves(w)] == ["1", "2"]               # both takes rejected: no 3rd send
    assert out["items"]["video"]["V1"] in ("CAPPED", "FLAGGED")        # (the router escalates at the cap)
    assert w.state()["video"]["V1"]["attempts"] == 2


def test_no_spare_when_the_cap_leaves_no_room(tmp_path):
    w = _on(PullWorld(tmp_path, stills=(), video=("V1",), needs={}, max_attempts_per_shot=1))
    w.go()
    assert [_take(x) for x in _vwaves(w)] == ["1"] and "--parallel-take" not in _vwaves(w)[0]["spec_args"]


def test_spares_respect_max_sends_and_go_to_the_lowest_pass_rate_first(tmp_path):
    w = _on(PullWorld(tmp_path, stills=(), video=("V1", "V2"), needs={}, max_sends=3))
    _framing(w, {"V1": "wide shot", "V2": "medium close-up"})          # measured 0.32 vs 0.08
    w.go()
    spares = [x["ids"] for x in _vwaves(w) if _take(x) == "2"]
    assert spares == [["V2"]] and w.state()["sends"] <= 3


def test_a_shot_type_at_the_ceiling_gets_no_spare_and_no_parallel_flag(tmp_path):
    w = _on(PullWorld(tmp_path, stills=(), video=("V1",), needs={}), spec_take_max_pass_rate=0.3)
    _framing(w, {"V1": "wide shot"})
    w.go()
    assert [_take(x) for x in _vwaves(w)] == ["1"] and "--parallel-take" not in _vwaves(w)[0]["spec_args"]


def test_no_spare_while_the_quota_is_probed(tmp_path, monkeypatch):
    orig = AP.Ctx.build

    def build(self, *a, **k):
        res = orig(self, *a, **k)
        self.st["quota"]["probe"] = True
        return res
    monkeypatch.setattr(AP.Ctx, "build", build)
    w = _on(PullWorld(tmp_path, stills=(), video=("V1",), needs={}))
    w.go()
    assert [_take(x) for x in _vwaves(w)] == ["1"]


def test_no_spare_when_the_broker_cannot_be_read(tmp_path, monkeypatch):
    def broken(accts):
        raise RuntimeError("db locked")
    monkeypatch.delenv("AFP_AUTOPILOT_NO_PROBE_CHECK")
    monkeypatch.setattr(AP, "_default_free_check", lambda db: broken)
    monkeypatch.setattr(AP, "_default_probe_age", lambda db: (lambda acct: None))
    w = _on(PullWorld(tmp_path, stills=(), video=("V1",), needs={}))
    out, _ = w.go()
    assert out["code"] == "DONE" and [_take(x) for x in _vwaves(w)] == ["1"]   # real waves still go; no spare


def test_a_held_shot_gets_no_spare(tmp_path, monkeypatch):
    orig = AP.Ctx._spares

    def spares(self, extra):
        self._held_ids = lambda: {"V1"}
        try:
            return orig(self, extra)
        finally:
            del self._held_ids
    monkeypatch.setattr(AP.Ctx, "_spares", spares)
    w = _on(PullWorld(tmp_path, stills=(), video=("V1", "V2"), needs={}))
    w.go()
    assert [x["ids"] for x in _vwaves(w) if _take(x) == "2"] == [["V2"]]


def test_a_spare_that_never_left_gives_back_only_its_own_attempt(tmp_path):
    w = _on(PullWorld(tmp_path, stills=(), video=("V1",), needs={}))
    real = w.exec_wave

    def exec_wave(wd, prefix="j-"):
        if _take(wd) == "2":
            w.sent.append({"wave": wd})
            return {"state": "NOT_RUN", "reason": "account retired"}
        return real(wd, prefix)
    w.exec_wave = exec_wave
    out, _ = w.go()
    st = w.state()
    assert out["items"]["video"]["V1"] == "PASS"                       # decided from the take 1 that did go
    assert st["video"]["V1"]["attempts"] == 1 and st["metrics"]["spares_refunded"] == 1
    assert st["video"]["V1"]["sent_fingerprint"] is not None


def test_a_custody_unsent_spare_is_refunded_and_the_take1_verdict_stands(tmp_path):
    w = _on(PullWorld(tmp_path, stills=(), video=("V1",), needs={}))
    w.video_script["V1"] = [("QC_REJECT", ["DEFECT_HARD_CUT"]), "PASS"]
    real = w.exec_wave

    def exec_wave(wd, prefix="j-"):
        row = real(wd, prefix)
        if _take(wd) == "2":
            row = {**row, "custody_unsent": list(wd["ids"]), "children": []}
        return row
    w.exec_wave = exec_wave
    out, _ = w.go()
    st = w.state()
    takes = [_take(x) for x in _vwaves(w)]
    assert takes[:2] == ["1", "2"] and takes[2] == "1"                 # rejected -> one redo (attempt 2), no resend
    assert out["items"]["video"]["V1"] == "PASS" and st["metrics"]["spares_refunded"] == 1

# ---- Codex round 1 -------------------------------------------------------------------------------------------------
def test_measure_counts_an_unknown_framing_once():
    assert SP.measure([("*", True), ("silent:wide", False)])["*"] == (2, 1, 0.5)


def test_an_uncertain_ledger_attempt_at_the_same_version_blocks_the_spare(tmp_path, monkeypatch):
    orig = AP.Ctx._spares

    def spares(self, extra):
        real = self._ledger_attempts

        def ledger():
            atts, why = real()
            ver = self.video["V1"]["shot_version"]
            return list(atts) + [{"_shot": "V1", "_version": ver, "status": "AMBIGUOUS"}], why
        self._ledger_attempts = ledger
        try:
            return orig(self, extra)
        finally:
            del self._ledger_attempts
    monkeypatch.setattr(AP.Ctx, "_spares", spares)
    w = _on(PullWorld(tmp_path, stills=(), video=("V1", "V2"), needs={}))
    w.go()
    assert [x["ids"] for x in _vwaves(w) if _take(x) == "2"] == [["V2"]]


def test_round_start_spares_are_committed_with_the_round_not_before_it(tmp_path, monkeypatch):
    orig = AP.Ctx.start_round
    seen = []

    def disk_spares(ctx):
        disk = json.loads((ctx.D / "autopilot_state.json").read_text(encoding="utf-8"))
        cur = disk.get("current") or {}
        return (any(m.get("spare") for m in disk["wmeta"].values()),
                any((disk["wmeta"].get(x["wave_id"]) or {}).get("spare") for x in cur.get("initial") or []))

    def start_round(self, waves, kind):
        seen.append(disk_spares(self))
        orig(self, waves, kind)
        seen.append(disk_spares(self))
    monkeypatch.setattr(AP.Ctx, "start_round", start_round)
    w = _on(PullWorld(tmp_path, stills=(), video=("V1", "V2"), needs={}))
    out, _ = w.go()
    assert out["code"] == "DONE"
    assert seen[:2] == [(False, False), (True, True)]   # a spare is on disk only with its round and wave definition


def _spec_failed_world(tmp: Path, on: bool) -> PullWorld:
    w = PullWorld(tmp, stills=(), video=("V1",), needs={})
    if on:
        _on(w)
    else:
        _bible(w, wave_scheduler_v1=True)

    def exec_wave(wd, prefix="j-"):
        w.sent.append({"wave": wd})
        return {"state": "FAILED", "reason": "SPEC_FAILED FIRST_FRAME_MISSING"}
    w.exec_wave = exec_wave
    return w


def test_a_spec_refused_take1_is_not_lost_when_its_spare_is_refused_too(tmp_path):
    off = _spec_failed_world(tmp_path / "off", False)
    out_off, _ = off.go()
    on = _spec_failed_world(tmp_path / "on", True)
    out_on, _ = on.go()
    assert [_take(x) for x in _vwaves(on)] == ["1", "2"]               # take 1 row first, then the spare's
    assert out_on["items"]["video"]["V1"] == out_off["items"]["video"]["V1"]
    assert on.state()["video"]["V1"]["attempts"] == off.state()["video"]["V1"]["attempts"]
    assert "spare_t1_row" not in on.state()["video"]["V1"]


def test_leasable_counts_an_unreadable_account_as_not_free(monkeypatch):
    from types import SimpleNamespace
    from film_pipeline.agentic import broker_api

    class Broken:
        cooldown_s = 0.0

        def availability(self, **k):
            raise OSError("db locked")
    monkeypatch.setattr(broker_api, "_broker", lambda db: Broken())
    check = AP._default_free_check(None)
    assert check(["A", "B"]) == ["A", "B"]                              # packing keeps the old fail-open read
    assert AP.Ctx._leasable(SimpleNamespace(free_check=check), ["A", "B"]) == 0
    assert AP.Ctx.free_count(SimpleNamespace(free_check=check), ["A", "B"]) == 2

def test_a_saved_take1_refusal_flags_only_the_shot_it_names(tmp_path):
    def world(sub: str, on: bool) -> PullWorld:
        w = PullWorld(tmp_path / sub, stills=(), video=("V1", "V2"), needs={})
        w.spec["accounts"] = ["A", "B"]
        if on:
            _on(w)
        else:
            _bible(w, wave_scheduler_v1=True)

        real = w.exec_wave

        def exec_wave(wd, prefix="j-"):
            if _take(wd) == "2":
                w.sent.append({"wave": wd})
                return {"state": "NOT_RUN", "reason": "account retired"}
            if "V1" in wd["ids"]:
                w.sent.append({"wave": wd})
                return {"state": "FAILED", "reason": "SPEC_FAILED KF_LEAD_FACE_WEAK: V1: weak face"}
            return real(wd, prefix)
        w.exec_wave = exec_wave
        return w
    on, off = world("on", True), world("off", False)
    out_on, _ = on.go()
    out_off, _ = off.go()
    assert any(_take(x) == "2" for x in _vwaves(on))
    assert out_on["items"]["video"]["V1"] == out_off["items"]["video"]["V1"] == "FLAGGED"
    assert out_on["items"]["video"]["V2"] == out_off["items"]["video"]["V2"] == "PASS"   # its wave mate is refunded


# ---- flag OFF / not on top of WAVE_SCHEDULER_V1 -----------------------------------------------------------------------
def _golden(tmp: Path, sub: str, rules: Any):
    w = PullWorld(tmp / sub, stills=("S1",), video=NINE, needs={v: ["S1"] for v in NINE})
    w.video_script["V2"] = [("QC_REJECT", ["DEFECT_HARD_CUT"]), "PASS"]
    if rules is not None:
        _bible(w, **rules)
    out, code = w.go()
    root = str(tmp / sub)
    plans = {k: v.replace(root.encode(), b"ROOT").replace(json.dumps(root)[1:-1].encode(), b"ROOT")
             for k, v in _plans(w).items()}
    st = w.state()
    return out["code"], _video_sizes(w), plans, {v: st["video"][v]["attempts"] for v in NINE}, st["metrics"].keys()


@pytest.mark.parametrize("base,flagged", [
    ({"wave_scheduler_v1": True}, {"wave_scheduler_v1": True, "spec_takes_v1": False}),
    ({"wave_scheduler_v1": True}, {"wave_scheduler_v1": True, "spec_takes_v1": "true"}),
    (None, {"spec_takes_v1": True}),                                    # never without WAVE_SCHEDULER_V1
    ({"wave_scheduler_v1": False}, {"wave_scheduler_v1": False, "spec_takes_v1": True}),
])
def test_flag_off_is_byte_identical(tmp_path, base, flagged):
    a, b = _golden(tmp_path, "a", base), _golden(tmp_path, "b", flagged)
    assert a[:4] == b[:4]
    assert set(a[4]) == set(b[4]) and not {"spare_slots", "spares_dropped", "spares_refunded"} & set(b[4])
    assert not any(b"--parallel-take" in raw for raw in b[2].values())
