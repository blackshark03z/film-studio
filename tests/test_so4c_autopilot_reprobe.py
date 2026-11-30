"""WP SO4c autopilot follow-up: parallel stale-probe re-probe + scoped look-ahead in the autopilot (both flag gated).

No real Muse send, no real login: fake runners and fake brokers only."""
from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, List

import pytest

from film_pipeline.agentic import lane_autopilot as AP
from film_pipeline.agentic import lane_runner as LR
from film_pipeline.agentic import send_pacing as SP
from film_pipeline.agentic.broker import Broker
from film_pipeline.production import halt as H
from test_lane_runner import reprobe_fake
from test_s1_autopilot import World, _no_real_probe_db  # noqa: F401  (autouse fixture)

STALE_AGE = 30030.0


@pytest.fixture(autouse=True)
def _flags_off_by_default(monkeypatch):
    for f in (SP.COOLDOWN_FLAG, SP.UPLOAD_POLL_FLAG, SP.PROFILE_ENV):
        monkeypatch.delenv(f, raising=False)
    monkeypatch.setenv(SP.REPROBE_FLAG, "0")   # default ON since WP slice2 fixes: the flag-off tests run with the switch


# ---- flag OFF: today's serial loop -------------------------------------------------------------------------------------

def test_flag_off_keeps_the_serial_loop_byte_for_byte(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("the parallel re-prober must not be touched with the flag off")
    monkeypatch.setattr(LR, "reprobe_accounts_parallel", boom)
    calls: List[Any] = []
    w = World(tmp_path, accounts=["A", "B", "C"])
    out, code = w.go(probe_age=lambda a: STALE_AGE, reprobe=lambda a, why: (calls.append((a, why)), "ok")[1])
    assert code == 0
    assert calls[:3] == [("A", "probe is 30030 s old"), ("B", "probe is 30030 s old"), ("C", "probe is 30030 s old")]


def test_flag_off_a_halt_stops_and_a_retire_result_is_not_a_stop(tmp_path):
    w = World(tmp_path / "h", accounts=["A", "B"])
    out, _ = w.go(probe_age=lambda a: STALE_AGE, reprobe=lambda a, why: "halt")
    assert out["code"] == "STOP_HALTED" and w.sent == []
    w2 = World(tmp_path / "r", accounts=["A", "B"])
    out2, code2 = w2.go(probe_age=lambda a: STALE_AGE, reprobe=lambda a, why: "retire:out of quota")
    assert code2 == 0 and out2["code"] == "DONE"


# ---- flag ON: parallel -------------------------------------------------------------------------------------------------

def test_flag_on_reprobes_every_stale_account_at_once(tmp_path, monkeypatch):
    monkeypatch.setenv(SP.REPROBE_FLAG, "1")
    barrier = threading.Barrier(3, timeout=10)   # three accounts must be inside the re-prober together
    seen: List[str] = []

    def rp(acct, why):
        barrier.wait()
        seen.append(acct)
        return "ok"
    w = World(tmp_path, accounts=["A", "B", "C"])
    out, code = w.go(probe_age=lambda a: STALE_AGE, reprobe=rp)
    assert code == 0 and set(seen) == {"A", "B", "C"} and len(seen) % 3 == 0   # once per round


def test_flag_on_only_stale_accounts_are_reprobed(tmp_path, monkeypatch):
    monkeypatch.setenv(SP.REPROBE_FLAG, "1")
    seen: List[str] = []
    w = World(tmp_path, accounts=["A", "B", "C"])
    out, code = w.go(probe_age=lambda a: STALE_AGE if a == "B" else 10.0,
                     reprobe=lambda a, why: (seen.append(a), "ok")[1])
    assert code == 0 and set(seen) == {"B"}


def test_flag_on_a_halt_stops_before_any_wave_and_skips_unstarted_accounts(tmp_path, monkeypatch):
    monkeypatch.setenv(SP.REPROBE_FLAG, "1")
    started: List[str] = []
    orig = LR.reprobe_accounts_parallel

    def one_worker(reprobe, accts, **kw):   # force one worker so "not yet started" is deterministic
        return orig(reprobe, accts, **{**kw, "max_workers": 1})
    monkeypatch.setattr(LR, "reprobe_accounts_parallel", one_worker)
    w = World(tmp_path, accounts=["A", "B", "C"])
    out, _ = w.go(probe_age=lambda a: STALE_AGE, reprobe=lambda a, why: (started.append(a), "halt")[1])
    assert out["code"] == "STOP_HALTED" and w.sent == [] and started == ["A"]   # B and C never started a login


def test_flag_on_a_failed_login_stays_excluded_through_the_default_path(tmp_path, monkeypatch):
    """Default path = LaneRunner.reprobe_many (strict): A's login fails but its OLD usage_info is fine: not ok."""
    monkeypatch.setenv(SP.REPROBE_FLAG, "1")
    fake = reprobe_fake()
    fake.verify_rc = 1
    fake.rows["A"].update(status="ERROR", weekly_remaining_pct=80.0)
    fake.rows["B"].update(status="READY")
    real = LR.LaneRunner
    made: List[Any] = []

    def factory(plan, **kw):
        r = real(plan, runner=fake, sleep=lambda s: None, base_env={})
        made.append(r)
        return r
    monkeypatch.setattr(LR, "LaneRunner", factory)
    w = World(tmp_path, accounts=["A", "B"])
    ages = {"A": STALE_AGE, "B": STALE_AGE}
    ctx = _ctx(w, ages)
    ctx._stale_probe()
    assert made and made[0].plan["world_rules"]["send_pacing_v1"]["reprobe_parallel"] is True
    assert "A" not in fake.probes                           # the failed account never got a fresh probe
    assert made[0].accounts["A"].retired and not ctx.st["stop"]


def test_flag_on_a_login_challenge_halts_the_autopilot_and_quarantines(tmp_path, monkeypatch):
    monkeypatch.setenv(SP.REPROBE_FLAG, "1")
    fake = reprobe_fake()
    fake.verify_rc = LR.EXIT_HALTED
    halts: List[List[str]] = []
    inner = fake.__call__

    def run_cmd(argv, cwd, env, stdin_text, err_path):
        if len(argv) > 4 and argv[3] == "broker" and argv[4] == "halt":
            halts.append(list(argv))
            return 0, "{}"
        return inner(argv, cwd, env, stdin_text, err_path)
    real = LR.LaneRunner
    monkeypatch.setattr(LR, "LaneRunner", lambda plan, **kw: real(plan, runner=run_cmd, sleep=lambda s: None,
                                                                  base_env={}))
    w = World(tmp_path, accounts=["A", "B"])
    ctx = _ctx(w, {"A": STALE_AGE, "B": STALE_AGE})
    ctx._stale_probe()
    assert ctx.st["stop"] == "STOP_HALTED"
    assert halts and "--account" in halts[0]               # the challenged account is quarantined, not skipped quietly


def test_flag_on_a_standing_machine_halt_starts_no_login(tmp_path, monkeypatch):
    monkeypatch.setenv(SP.REPROBE_FLAG, "1")
    H.set_halt("CAPTCHA on another account", source="test")
    fake = reprobe_fake()
    real = LR.LaneRunner
    monkeypatch.setattr(LR, "LaneRunner", lambda plan, **kw: real(plan, runner=fake, sleep=lambda s: None,
                                                                  base_env={}))
    w = World(tmp_path, accounts=["A", "B"])
    ctx = _ctx(w, {"A": STALE_AGE, "B": STALE_AGE})
    ctx._stale_probe()
    assert ctx.st["stop"] == "STOP_HALTED"
    assert not any("accounts-verify" in c["argv"] for c in fake.calls)   # no login while a halt stands


def _ctx(w: World, ages: Dict[str, float]):
    """An autopilot context built the way run_autopilot builds it, without running any round."""
    captured: List[Any] = []
    orig_go = AP.Ctx.__init__

    def grab(self, *a, **k):
        orig_go(self, *a, **k)
        captured.append(self)
        raise _Built()
    AP.Ctx.__init__ = grab   # type: ignore[method-assign]
    try:
        try:
            w.go(probe_age=lambda a: ages.get(a, 0.0))
        except _Built:
            pass
    finally:
        AP.Ctx.__init__ = orig_go   # type: ignore[method-assign]
    return captured[0]


class _Built(Exception):
    pass


# ---- the look-ahead --------------------------------------------------------------------------------------------------

def _db(tmp_path: Path) -> Path:
    db = tmp_path / "ahead.sqlite3"
    b = Broker(db, min_reserve_credits=0.0, cooldown_s=60.0, machine_caps={}, provider_caps={})
    for m in ("m1", "m2"):
        b.register_account(m, provider="muse", quota_mode="probed")
        b.record_probe(m, 80.0)
    return db


def _set_cd(db: Path, account: str, until: float) -> None:
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE accounts SET cooldown_until=? WHERE account_id=?", (until, account))


def _cd(db: Path) -> Dict[str, float]:
    with sqlite3.connect(db) as conn:
        return dict(conn.execute("SELECT account_id, cooldown_until FROM accounts"))


def _free(db: Path) -> List[str]:
    return AP._default_free_check(str(db))(["m1", "m2"])


def test_look_ahead_flag_off_is_the_global_cooldown(tmp_path, monkeypatch):
    db = _db(tmp_path)
    monkeypatch.setenv("AFP_PACING_PROFILE", '{"muse":{"cooldown_s":5}}')   # a profile alone does nothing: flag is off
    _set_cd(db, "m1", time.time() + 30)        # cooling 30 s: inside the global 60 s look-ahead
    assert _free(db) == ["m1", "m2"]


def test_look_ahead_flag_on_uses_the_scoped_cooldown_per_account(tmp_path, monkeypatch):
    db = _db(tmp_path)
    monkeypatch.setenv(SP.COOLDOWN_FLAG, "1")
    monkeypatch.setenv(SP.PROFILE_ENV, '{"muse":{"cooldown_s":15},"muse:m2":{"cooldown_s":40}}')
    now = time.time()
    _set_cd(db, "m1", now + 30)    # scoped look-ahead 15+1: still cooling
    _set_cd(db, "m2", now + 30)    # account override 40+1: free by then
    assert _free(db) == ["m2"]


def test_look_ahead_never_shortens_a_quarantine_and_writes_nothing(tmp_path, monkeypatch):
    db = _db(tmp_path)
    monkeypatch.setenv(SP.COOLDOWN_FLAG, "1")
    monkeypatch.setenv(SP.PROFILE_ENV, '{"muse":{"cooldown_s":0}}')
    far = time.time() + 7 * 86400
    _set_cd(db, "m1", far)
    before = _cd(db)
    assert _free(db) == ["m2"]                 # the quarantined account stays out whatever the scoped value
    assert _cd(db) == before and before["m1"] == far


# ---- astra r1 fixes -------------------------------------------------------------------------------------------------

def test_flag_on_a_retired_account_is_kept_out_of_the_plan_and_tried_again_next_call(tmp_path, monkeypatch):
    monkeypatch.setenv(SP.REPROBE_FLAG, "1")
    w = World(tmp_path, accounts=["A", "B"])
    ctx = _ctx(w, {"A": STALE_AGE, "B": STALE_AGE})
    verdict = {"A": "retire:login failed", "B": "ok"}
    ctx._reprobe = lambda a, why: verdict[a]
    ctx._stale_probe()
    assert ctx._plan_accounts() == ["B"] and not ctx.st["stop"]
    verdict["A"] = "ok"                                        # recovered: the next call rebuilds the set
    ctx._stale_probe()
    assert ctx._plan_accounts() == ["A", "B"]


def test_flag_off_a_retire_result_leaves_the_plan_alone(tmp_path):
    w = World(tmp_path, accounts=["A", "B"])
    ctx = _ctx(w, {"A": STALE_AGE, "B": STALE_AGE})
    ctx._reprobe = lambda a, why: "retire:login failed"
    ctx._stale_probe()
    assert ctx._plan_accounts() == ["A", "B"]                  # today's behaviour, unchanged


def test_flag_on_injected_reprober_honours_a_standing_machine_halt(tmp_path, monkeypatch):
    monkeypatch.setenv(SP.REPROBE_FLAG, "1")
    H.set_halt("CAPTCHA on another account", source="test")
    called: List[str] = []
    w = World(tmp_path, accounts=["A", "B"])
    ctx = _ctx(w, {"A": STALE_AGE, "B": STALE_AGE})
    ctx._reprobe = lambda a, why: (called.append(a), "ok")[1]
    ctx._stale_probe()
    assert called == [] and ctx.st["stop"] == "STOP_HALTED"


def test_flag_on_accounts_the_lane_refused_are_not_logged_in_again(tmp_path, monkeypatch):
    monkeypatch.setenv(SP.REPROBE_FLAG, "1")
    called: List[str] = []
    w = World(tmp_path, accounts=["A", "B"])
    ctx = _ctx(w, {"A": STALE_AGE, "B": STALE_AGE})
    ctx.st["inactive_accounts"] = ["A"]
    ctx._reprobe = lambda a, why: (called.append(a), "ok")[1]
    ctx._stale_probe()
    assert called == ["B"]


def test_flag_on_a_standing_halt_is_not_blamed_on_an_account(tmp_path, monkeypatch):
    monkeypatch.setenv(SP.REPROBE_FLAG, "1")
    H.set_halt("CAPTCHA on another account", source="test")
    w = World(tmp_path, accounts=["A", "B"])
    ctx = _ctx(w, {"A": STALE_AGE, "B": STALE_AGE})
    ctx._reprobe = lambda a, why: "ok"
    reasons: List[str] = []
    ctx.stop = lambda code, reason, ids=(): reasons.append(reason)   # type: ignore[method-assign]
    ctx._stale_probe()
    assert reasons and "machine-wide halt" in reasons[0] and "re-probe login of" not in reasons[0]
