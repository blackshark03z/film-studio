"""WP SO4 guard tests G-PACE: a scoped send cooldown, the upload-done poll and parallel re-probe. Fixtures and fakes only:
no real Muse send, no browser, no provider, no ~/.afp (the isolation plugin owns the halt and state dirs)."""
from __future__ import annotations

import asyncio
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, List

import pytest

from film_pipeline.agentic import lane_runner as LR
from film_pipeline.agentic import send_pacing as SP
from film_pipeline.agentic.broker import AdmitRequest, Broker, Child
from film_pipeline.production import halt as H

from test_lane_runner import Fake, make_plan, wave

NO_CAPS = {"machine_caps": {}, "provider_caps": {}}
PROFILE = {"muse": {"cooldown_s": 15}, "muse:m2": {"cooldown_s": 0}, "flow": {"cooldown_s": 1}}


@pytest.fixture(autouse=True)
def _host_free_space_is_not_an_input(monkeypatch):
    monkeypatch.setattr(LR, "_free_bytes", lambda path: 500 * 1024 ** 3)


def _req(key: str, provider: str, account: str, now: float, unit: str = "muse_requests") -> AdmitRequest:
    return AdmitRequest(lease_key=key, children=[Child(f"{key}#0", 1.0, take_id=f"{key}#0", shot_key=f"{key}#0:v1")],
                        unit=unit, provider=provider, account_id=account, film_id="f", holder="h", now=now)


def _pool(tmp_path: Path, name: str = "pool.sqlite3", **kw: Any) -> Broker:
    b = Broker(tmp_path / name, min_reserve_credits=0.0, **NO_CAPS, **kw)
    b.register_account("m1", provider="muse", quota_mode="probed")
    b.register_account("m2", provider="muse", quota_mode="probed")
    b.register_account("f1", 500.0, provider="flow")
    for m in ("m1", "m2"):
        b.record_probe(m, 80.0)
    return b


def _send(b: Broker, key: str, provider: str, account: str, now: float, settle_at: float) -> Dict[str, Any]:
    unit = "credits" if provider == "flow" else "muse_requests"
    out = b.admit(_req(key, provider, account, now, unit))
    assert out["ok"], out
    lease = out["lease"]
    return b.finish_child(key, lease_token=lease["lease_token"], child_key=f"{key}#0", outcome="PASSED",
                          spent=1.0, now=settle_at)


def _cooldowns(b: Broker) -> Dict[str, float]:
    with sqlite3.connect(b.db_path) as conn:
        return dict(conn.execute("SELECT account_id, cooldown_until FROM accounts"))


# ---- profile + flags ----------------------------------------------------------------------------------------------

def test_profile_parse_and_resolve():
    prof, why = SP.parse_profile({"Muse": {"cooldown_s": 15}, "MUSE:m2": {"cooldown_s": 0}})
    assert why == "" and prof == {"muse": {"cooldown_s": 15.0}, "muse:m2": {"cooldown_s": 0.0}}
    assert SP.resolve_cooldown_s("muse", "m2", 60.0, prof) == 0.0       # account entry first
    assert SP.resolve_cooldown_s("muse", "m1", 60.0, prof) == 15.0      # then the provider entry
    assert SP.resolve_cooldown_s("MUSE", "m9", 60.0, prof) == 15.0
    assert SP.resolve_cooldown_s("flow", "f1", 60.0, {"flow": {"cooldown_s": 1}}) == 60.0   # Flow is never scoped
    assert SP.resolve_cooldown_s("muse", "m1", 60.0, None) == 60.0
    for bad in ({"muse": {"cooldown_s": -1}}, {"muse": {"cooldown_s": float("nan")}}, {"muse": {"cooldown_s": True}},
                {"muse": {"cooldown_s": "5"}}, {"muse": 5}, ["muse"], "{not json", {"": {"cooldown_s": 1}}):
        got, why = SP.parse_profile(bad)
        assert got is None and why, bad   # one bad entry rejects the whole profile: today's value stays
    # astra r1: a huge int, absurd nesting and an empty account id must neither raise nor widen an override
    for raw in ('{"muse": {"cooldown_s": 1' + "0" * 400 + '}}', "[" * 1200 + "]" * 1200,
                '{"muse:": {"cooldown_s": 0}}', {"muse: ": {"cooldown_s": 0}}):
        got, why = SP.parse_profile(raw)
        assert got is None and why, raw[:30] if isinstance(raw, str) else raw
    assert SP.load_profile({SP.COOLDOWN_FLAG: "1", SP.PROFILE_ENV: "[" * 1200 + "]" * 1200}) is None


def test_profile_file_and_flag_gate(tmp_path, monkeypatch):
    f = tmp_path / "pace.json"
    f.write_text('{"muse": {"cooldown_s": 20}}', encoding="utf-8")
    env = {SP.COOLDOWN_FLAG: "1", SP.PROFILE_ENV: str(f)}
    assert SP.load_profile(env) == {"muse": {"cooldown_s": 20.0}}
    assert SP.load_profile({SP.PROFILE_ENV: str(f)}) is None                   # flag off: profile ignored
    assert SP.load_profile({SP.COOLDOWN_FLAG: "1", SP.PROFILE_ENV: "{oops"}) is None
    for name in (SP.COOLDOWN_FLAG, SP.UPLOAD_POLL_FLAG, SP.REPROBE_FLAG):
        assert SP.flag(name, {}) is False and SP.flag(name, {name: "0"}) is False and SP.flag(name, {name: "on"})


# ---- WP slice2 fixes: AFP_PACING_REPROBE_V1 is default ON, "0" is the off switch ------------------------------------

@pytest.mark.parametrize("value,expected", [(None, True), ("", True), ("1", True), ("on", True),
                                            ("0", False), ("false", False), ("off", False), ("no", False), (" 0 ", False)])
def test_reprobe_default_on_with_explicit_off_switch(value, expected):
    env = {} if value is None else {SP.REPROBE_FLAG: value}
    assert SP.reprobe_enabled(env) is expected


def test_reprobe_off_switch_reaches_the_plan(tmp_path, monkeypatch):
    monkeypatch.delenv(SP.REPROBE_FLAG, raising=False)
    monkeypatch.delenv(SP.COOLDOWN_FLAG, raising=False)
    assert make_plan(tmp_path, [wave("w1")])["world_rules"]["send_pacing_v1"] == {"reprobe_parallel": True}   # default ON
    monkeypatch.setenv(SP.REPROBE_FLAG, "0")
    off = make_plan(tmp_path, [wave("w1")])
    assert "send_pacing_v1" not in (off.get("world_rules") or {})
    monkeypatch.delenv(SP.REPROBE_FLAG)                                   # the switch set only in plan.env counts too
    off_env = make_plan(tmp_path, [wave("w1")], env={SP.REPROBE_FLAG: "0"})
    assert "send_pacing_v1" not in (off_env.get("world_rules") or {})


# ---- G-PACE: scoped value per provider/account, Flow unchanged ---------------------------------------------------------

def test_scoped_cooldown_per_provider_and_account_flow_unchanged(tmp_path):
    b = _pool(tmp_path, cooldown_s=60.0, cooldown_profile=SP.parse_profile(PROFILE)[0])
    t = 1_000_000.0
    _send(b, "k1", "muse", "m1", t, t + 5)
    _send(b, "k2", "muse", "m2", t, t + 5)
    _send(b, "k3", "flow", "f1", t, t + 5)
    cd = _cooldowns(b)
    assert cd["m1"] == t + 5 + 15            # the Muse provider value
    assert cd["m2"] == 0.0                   # the account entry (0 = no cooldown)
    assert cd["f1"] == t + 5 + 60            # Flow: the global value, its profile key ignored
    assert b.cooldown_for("muse", "m1") == 15.0 and b.cooldown_for("flow", "f1") == 60.0
    # the broker refuses m1 inside its (shorter) cooldown and admits it after
    assert not b.admit(_req("k4", "muse", "m1", t + 10))["ok"]
    assert b.admit(_req("k5", "muse", "m1", t + 21))["ok"]


def test_a_flow_cooldown_is_not_touched_by_the_flag_env(tmp_path, monkeypatch):
    monkeypatch.setenv(SP.COOLDOWN_FLAG, "1")
    monkeypatch.setenv(SP.PROFILE_ENV, '{"muse": {"cooldown_s": 1}, "flow": {"cooldown_s": 1}}')
    b = _pool(tmp_path, cooldown_s=60.0)   # the profile comes from the env: every constructor resolves it the same way
    assert b.cooldown_profile == {"muse": {"cooldown_s": 1.0}, "flow": {"cooldown_s": 1.0}}
    t = 1_000_000.0
    _send(b, "k1", "flow", "f1", t, t + 2)
    assert _cooldowns(b)["f1"] == t + 2 + 60
    from film_pipeline.agentic import broker_api
    assert broker_api._broker(tmp_path / "pool.sqlite3").cooldown_for("muse", "m1") == 1.0   # the API bridge too


def test_a_zero_global_cooldown_pool_never_gets_a_profile(tmp_path, monkeypatch):
    monkeypatch.setenv(SP.COOLDOWN_FLAG, "1")
    monkeypatch.setenv(SP.PROFILE_ENV, '{"muse": {"cooldown_s": 30}}')
    assert Broker(tmp_path / "r.sqlite3", cooldown_s=0.0, **NO_CAPS).cooldown_profile is None   # a rehearsal pool


# ---- G-PACE: flag OFF is byte-identical ------------------------------------------------------------------------------

def _run_sequence(b: Broker) -> List[Any]:
    t = 1_000_000.0
    _send(b, "k1", "muse", "m1", t, t + 5)
    _send(b, "k2", "flow", "f1", t, t + 7)
    out = b.admit(_req("k3", "muse", "m2", t))
    b.finish_child("k3", lease_token=out["lease"]["lease_token"], child_key="k3#0", outcome="NOT_SENT", spent=0.0,
                   cooldown_s=0.0, now=t + 9)
    with sqlite3.connect(b.db_path) as conn:   # every row except the wall-clock `updated_at` / `at` stamps
        return [sorted((k, v) for k, v in dict(r).items() if k not in ("updated_at", "at", "created_at", "leased_at",
                                                                       "settled_at", "lease_token", "probed_at"))
                for tbl in ("accounts", "leases", "lease_children", "reservations")
                for r in _rows(conn, tbl)]


def _rows(conn: sqlite3.Connection, table: str) -> List[sqlite3.Row]:
    conn.row_factory = sqlite3.Row
    return conn.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()


def test_flag_off_behaviour_is_byte_identical(tmp_path, monkeypatch):
    for name in (SP.COOLDOWN_FLAG, SP.PROFILE_ENV):
        monkeypatch.delenv(name, raising=False)
    plain = _run_sequence(_pool(tmp_path, "a.sqlite3", cooldown_s=60.0, cooldown_profile=None))
    env_off = _run_sequence(_pool(tmp_path, "b.sqlite3", cooldown_s=60.0))               # nothing set in the env
    monkeypatch.setenv(SP.PROFILE_ENV, '{"muse": {"cooldown_s": 1}}')                    # a profile with the flag OFF
    profile_flag_off = _run_sequence(_pool(tmp_path, "c.sqlite3", cooldown_s=60.0))
    empty = _run_sequence(_pool(tmp_path, "d.sqlite3", cooldown_s=60.0, cooldown_profile={}))
    assert plain == env_off == profile_flag_off == empty
    assert plain == _run_sequence(_pool(tmp_path, "e.sqlite3", cooldown_s=60.0, cooldown_profile=None))


def test_load_plan_flags_off_leave_the_plan_as_before(tmp_path, monkeypatch):
    monkeypatch.delenv(SP.COOLDOWN_FLAG, raising=False)
    monkeypatch.setenv(SP.REPROBE_FLAG, "0")     # reprobe is default ON (WP slice2 fixes); "0" is the off switch
    plan = make_plan(tmp_path, [wave("w1")])
    assert "send_pacing_v1" not in (plan.get("world_rules") or {}) and "reprobe_parallel" not in plan
    monkeypatch.setenv(SP.COOLDOWN_FLAG, "1")
    assert make_plan(tmp_path, [wave("w1")])["world_rules"]["send_pacing_v1"] == {"halt_poll": True}
    monkeypatch.delenv(SP.COOLDOWN_FLAG)   # astra r1: the flag set only in plan.env must start the halt poll too
    assert make_plan(tmp_path, [wave("w1")], env={SP.COOLDOWN_FLAG: "1"})["world_rules"]["send_pacing_v1"]         == {"halt_poll": True}
    monkeypatch.setenv(SP.COOLDOWN_FLAG, "1")
    monkeypatch.setenv(SP.REPROBE_FLAG, "1")
    assert make_plan(tmp_path, [wave("w1")])["world_rules"]["send_pacing_v1"] == {"halt_poll": True,
                                                                                   "reprobe_parallel": True}


# ---- G-PACE: cooldown_until is checked outside the probe ----------------------------------------------------------------

def test_cooldown_until_is_checked_before_and_outside_the_probe(tmp_path):
    b = _pool(tmp_path, cooldown_s=60.0, cooldown_profile=SP.parse_profile(PROFILE)[0])
    t = time.time()
    _send(b, "k1", "muse", "m1", t, t + 5)
    old = t - 8 * 3600                                   # the probe is older than probe_max_age_s (6 h): stale
    with sqlite3.connect(b.db_path) as conn:
        conn.execute("UPDATE accounts SET probed_at = ? WHERE account_id = 'm1'", (old,))
    out = b.admit(_req("k2", "muse", "m1", t + 6))       # stale probe AND cooling down: the cooldown is the refusal
    assert not out["ok"] and "cools down" in out["reason"] and not out.get("reprobe"), out
    after = b.admit(_req("k3", "muse", "m1", t + 5 + 16))   # cooldown over: now the stale probe decides
    assert not after["ok"] and "re-probe requested" in after["reason"] and after.get("reprobe"), after
    until = _cooldowns(b)["m1"]
    b.record_probe("m1", 70.0)                           # a probe never writes, clears or shortens cooldown_until
    assert _cooldowns(b)["m1"] == until


# ---- G-PACE: acquire -> submit replay against cooldown_until (decides SO4c) ----------------------------------------------

def test_replay_spec_before_acquire_already_overlaps_the_cooldown(tmp_path):
    """The lane runner dequeues a wave and runs the account-bound spec BEFORE it acquires (``_attempt``), so the spec time
    already overlaps the cooldown. Replay of one account: settle at t0, the next wave's spec takes S s, then acquire. The
    idle gap SO4c could remove is max(0, cooldown - S): zero once the spec is as long as the cooldown."""
    rows = []
    for cd in (15.0, 60.0):
        for spec_s in (5.0, 15.0, 40.0, 70.0):
            b = _pool(tmp_path, f"r{int(cd)}_{int(spec_s)}.sqlite3", cooldown_s=cd)
            t0 = 1_000_000.0
            _send(b, "k1", "muse", "m1", t0, t0)
            out = b.admit(_req("k2", "muse", "m1", t0 + spec_s))
            gap = 0.0 if out["ok"] else max(0.0, _cooldowns(b)["m1"] - (t0 + spec_s))
            rows.append((cd, spec_s, out["ok"], gap))
            assert out["ok"] == (spec_s >= cd) and gap == max(0.0, cd - spec_s)
    # recorded in WP_SO4_SEND_PACING.md section 5: SO4c (spec after eligibility) removes only max(0, cooldown - spec_s)
    assert (15.0, 15.0, True, 0.0) in rows and (60.0, 40.0, False, 20.0) in rows


# ---- G-PACE: a challenge halts every waiting worker ------------------------------------------------------------------------

def _waiting_runner(tmp_path: Path, monkeypatch, *, flag: bool) -> LR.LaneRunner:
    monkeypatch.setattr(LR, "PACE_HALT_POLL_S", 0.05)
    if flag:
        monkeypatch.setenv(SP.COOLDOWN_FLAG, "1")
    else:
        monkeypatch.delenv(SP.COOLDOWN_FLAG, raising=False)
    plan = make_plan(tmp_path, [wave("w1"), wave("w2")], accounts=("A", "B", "C"))
    return LR.LaneRunner(plan, runner=Fake(), base_env={})   # the real _idle_sleep, no injected sleep


def _wait_all(r: LR.LaneRunner, secs: float) -> List[float]:
    took: List[float] = []

    def go() -> None:
        t0 = time.monotonic()
        r._sleep(secs)
        took.append(time.monotonic() - t0)

    ts = [threading.Thread(target=go, daemon=True) for _ in range(3)]
    for t in ts:
        t.start()
    return took, ts


def test_a_challenge_halts_every_waiting_worker_flag_on(tmp_path, monkeypatch):
    r = _waiting_runner(tmp_path, monkeypatch, flag=True)
    b = _pool(tmp_path, cooldown_s=60.0)
    took, ts = _wait_all(r, 30.0)
    time.sleep(0.2)
    assert not r.stop_event.is_set() and all(t.is_alive() for t in ts)   # all three are waiting
    b.account_warning("m1", "a CAPTCHA appeared", kind="CAPTCHA")        # another process: broker quarantine + halt
    for t in ts:
        t.join(10)
    assert not any(t.is_alive() for t in ts) and max(took) < 5.0, took    # every waiting worker ended at once
    assert r.stop_event.is_set() and "PRODUCTION_HALT" in r.stop_reason
    acct = next(a for a in b.snapshot()["accounts"] if a["account_id"] == "m1")
    assert acct["status"] == "COOLDOWN_QUARANTINE"                        # the account stays excluded, for the Owner
    assert H.is_halted()


def test_a_challenge_does_not_end_a_wait_with_the_flag_off(tmp_path, monkeypatch):
    r = _waiting_runner(tmp_path, monkeypatch, flag=False)
    H.set_halt("CAPTCHA on another account", source="test")
    took, ts = _wait_all(r, 0.4)
    for t in ts:
        t.join(10)
    assert not r.stop_event.is_set() and min(took) >= 0.39               # today's behaviour: the wait runs its time


# ---- G-PACE: the upload poll falls back to the cap --------------------------------------------------------------------------

def _hm():
    from muse_studio.core import headless_muse_client as HM
    return HM


class _Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def now(self) -> float:
        return self.t

    async def sleep(self, s: float) -> None:
        self.t += s


def _wait(probe, cap, **kw):
    c = _Clock()
    return asyncio.run(_hm().wait_for_upload(probe, cap, sleep=c.sleep, now=c.now, **kw))


def test_upload_poll_ends_early_on_positive_evidence_but_never_before_the_floor():
    c = _Clock()
    out = asyncio.run(_hm().wait_for_upload(lambda: True, 60.0, sleep=c.sleep, now=c.now))
    assert out["mode"] == "poll" and out["waited_s"] == 3.0 and out["cap_s"] == 60.0   # min_s floor, 2 stable polls


def test_upload_poll_falls_back_to_the_cap():
    never = _wait(lambda: False, 12.0)
    assert (never["mode"], never["waited_s"]) == ("cap", 12.0)
    def boom():
        raise RuntimeError("page closed")
    err = _wait(boom, 12.0)
    assert (err["mode"], err["waited_s"]) == ("cap", 12.0) and err["errors"] > 0
    flaky = iter([True, False] * 50)    # never two in a row: not stable, so the cap decides
    assert _wait(lambda: next(flaky), 12.0)["mode"] == "cap"
    assert _wait(lambda: "yes", 12.0)["mode"] == "cap"   # only an explicit True is evidence


def test_upload_poll_shadow_records_but_waits_the_whole_cap():
    out = _wait(lambda: True, 20.0, shadow=True)
    assert out["mode"] == "shadow" and out["waited_s"] == 20.0 and out["poll_done_s"] == 3.0


def test_upload_poll_mode_flag_and_cap_unchanged():
    HM = _hm()
    assert HM.upload_poll_mode({}) == "off" and HM.upload_poll_mode({HM.UPLOAD_POLL_FLAG: "0"}) == "off"
    assert HM.upload_poll_mode({HM.UPLOAD_POLL_FLAG: "shadow"}) == "shadow"
    assert HM.upload_poll_mode({HM.UPLOAD_POLL_FLAG: "1"}) == "on"
    assert HM.upload_settle_seconds(16_000_000) == 3.0 + 4.0 * 16   # the cap is today's blind sleep, untouched
    assert SP.UPLOAD_POLL_FLAG == HM.UPLOAD_POLL_FLAG


class _Page:
    def __init__(self, res: Dict[str, Any]) -> None:
        self.res, self.handlers = res, {}

    def on(self, ev, fn):
        self.handlers[ev] = fn

    def remove_listener(self, ev, fn):
        self.handlers.pop(ev, None)

    async def evaluate(self, js, arg):
        return self.res


class _Req:
    def __init__(self, method: str = "POST") -> None:
        self.method = method


def test_upload_probe_needs_a_finished_upload_request_chip_and_no_busy():
    HM = _hm()

    def verdict(res, events=("start", "finish")):
        page = _Page(res)
        probe, detach = HM.make_upload_probe(page, "b1.zip")
        req = _Req()
        for ev in events:
            if ev == "start":
                page.handlers["request"](req)
            elif ev == "finish":
                page.handlers["requestfinished"](req)
            elif ev == "fail":
                page.handlers["requestfailed"](req)
            elif ev == "other":   # another POST (not ours) finishing must not count
                page.handlers["requestfinished"](_Req())
        out = asyncio.run(probe())
        detach()
        assert not page.handlers
        return out
    ok = {"chip": True, "busy": False}
    assert verdict(ok) is True
    assert verdict({"chip": False, "busy": False}) is False       # no chip: no positive evidence
    assert verdict({"chip": True, "busy": True}) is False         # a progress indicator
    assert verdict(ok, events=("start",)) is False                # upload request still in flight
    assert verdict(ok, events=()) is False                        # no upload request seen at all: cap
    assert verdict(ok, events=("start", "fail")) is False         # a failed upload must not look done
    assert verdict(ok, events=("start", "fail", "other")) is False
    assert verdict(ok, events=("other",)) is False                # an unrelated request finishing is no evidence
    assert verdict(None) is False


class _SizedReq:
    """A Playwright-like request: method, url (may carry a query string with secrets), body bytes, secret headers."""
    def __init__(self, url: str, method: str = "POST", body: int | None = 0, headers: Dict[str, str] | None = None) -> None:
        self.url, self.method = url, method
        self.post_data_buffer = None if body is None else b"x" * body
        self.headers = headers or {"authorization": "Bearer SECRET", "cookie": "sid=SECRET"}


def _sized_probe(zip_size: int, res=None):
    HM = _hm()
    page = _Page(res or {"chip": True, "busy": False})
    probe, detach = HM.make_upload_probe(page, "b1.zip", min_body_bytes=zip_size)
    return page, probe, detach


def _run(page, probe, *events):
    for ev, req in events:
        page.handlers[ev](req)
    return asyncio.run(probe())


def test_upload_probe_slice2_unrelated_small_post_is_no_evidence():
    page, probe, _ = _sized_probe(1_000_000)
    ping = _SizedReq("https://muse.example/api/ping?token=SECRET", body=200)
    assert _run(page, probe, ("request", ping), ("requestfinished", ping)) is False     # the ~10 s periodic POST
    ev = probe.evidence()
    assert ev["matched"] is None and ev["ignored"] == [{"path": "/api/ping", "method": "POST", "body_bytes": 200}]


def test_upload_probe_counts_a_request_with_body_at_least_the_zip_and_records_it():
    page, probe, _ = _sized_probe(1_000_000)
    up = _SizedReq("https://muse.example/api/upload/part?sig=SECRET", body=1_000_300)
    assert _run(page, probe, ("request", up), ("requestfinished", up)) is True
    assert probe.evidence()["matched"] == {"path": "/api/upload/part", "method": "POST", "body_bytes": 1_000_300}


def test_upload_probe_unknown_body_size_does_not_count_and_endpoint_once_seen_does():
    page, probe, _ = _sized_probe(1_000_000)
    blind = _SizedReq("https://muse.example/api/upload", body=None)
    assert _run(page, probe, ("request", blind), ("requestfinished", blind)) is False
    big = _SizedReq("https://muse.example/api/upload", body=2_000_000)
    assert _run(page, probe, ("request", big), ("requestfinished", big)) is True
    small_same_path = _SizedReq("https://muse.example/api/upload", body=10)      # endpoint seen: same path counts
    assert _run(page, probe, ("request", small_same_path), ("requestfinished", small_same_path)) is True


def test_upload_probe_evidence_never_carries_query_headers_or_cookies():
    import json
    page, probe, _ = _sized_probe(10)
    up = _SizedReq("https://muse.example/api/u?sig=SECRET#frag", body=50)
    _run(page, probe, ("request", up), ("requestfinished", up))
    blob = json.dumps(probe.evidence())
    assert "SECRET" not in blob and "sig" not in blob and "cookie" not in blob.lower() and "frag" not in blob


def test_upload_probe_receipt_masks_path_segments_that_may_be_credentials():
    import json
    page, probe, _ = _sized_probe(10)
    up = _SizedReq("https://muse.example/upload/session/MOCK_TOKEN;jsessionid=MOCK_SESSION/v2/a1b2c3d4e5f6?x=1", body=50)
    _run(page, probe, ("request", up), ("requestfinished", up))
    ev = probe.evidence()
    assert ev["matched"]["path"] == "/upload/session/<id>/v2/<id>"
    assert "MOCK" not in json.dumps(ev) and "jsessionid" not in json.dumps(ev)
    small = _SizedReq("https://muse.example/ping/ABCDEF1234", body=1)
    _run(page, probe, ("request", small), ("requestfinished", small))
    assert probe.evidence()["ignored"][0]["path"] == "/ping/<id>"


def test_upload_probe_receipt_path_keeps_only_known_route_words():
    page, probe, _ = _sized_probe(10)
    tok = _SizedReq("https://muse.example/api/upload/session/abcdefghijklmnop", body=50)   # an all-lowercase token
    _run(page, probe, ("request", tok), ("requestfinished", tok))
    assert probe.evidence()["matched"]["path"] == "/api/upload/session/<id>"


class _Resp:
    def __init__(self, req, status: int) -> None:
        self.request, self.status = req, status


def test_upload_probe_http_error_response_is_a_failed_upload_not_evidence():
    for status in (302, 413, 503):   # a redirect (to a login page) is no success either
        page, probe, _ = _sized_probe(10)
        up = _SizedReq("https://muse.example/api/upload", method="PUT", body=50)
        page.handlers["request"](up)
        page.handlers["response"](_Resp(up, status))
        page.handlers["requestfinished"](up)          # Playwright emits requestfinished for HTTP errors too
        assert asyncio.run(probe()) is False and probe.evidence()["matched"] is None
    page, probe, detach = _sized_probe(10)            # a 2xx response is still evidence
    up = _SizedReq("https://muse.example/api/upload", method="PUT", body=50)
    page.handlers["request"](up)
    page.handlers["response"](_Resp(up, 200))
    page.handlers["requestfinished"](up)
    assert asyncio.run(probe()) is True
    detach()
    assert not page.handlers


def test_upload_probe_preflight_and_head_are_not_evidence_when_a_size_is_required():
    page, probe, _ = _sized_probe(1_000_000)
    pre = _SizedReq("https://muse.example/api/upload", method="OPTIONS", body=0)
    post = _SizedReq("https://muse.example/api/upload", method="POST", body=2_000_000)
    page.handlers["request"](post)
    page.handlers["request"](pre)
    page.handlers["requestfinished"](pre)
    page.handlers["requestfinished"](post)
    assert asyncio.run(probe()) is True
    assert probe.evidence()["matched"] == {"path": "/api/upload", "method": "POST", "body_bytes": 2_000_000}
    assert probe.evidence()["ignored"] == []


def test_upload_probe_endpoint_is_compared_on_the_full_path_not_the_truncated_receipt_path():
    page, probe, _ = _sized_probe(1_000_000)
    long = "/" + "a" * 300
    big = _SizedReq("https://muse.example" + long + "/A", body=2_000_000)
    page.handlers["request"](big)
    other = _SizedReq("https://muse.example" + long + "/B", body=5)       # same first 200 chars, other endpoint
    page.handlers["request"](other)
    page.handlers["requestfinished"](other)
    page.handlers["requestfinished"](big)
    assert asyncio.run(probe()) is True
    assert probe.evidence()["matched"]["body_bytes"] == 2_000_000
    assert probe.evidence()["ignored"][0]["body_bytes"] == 5


def test_upload_probe_content_length_beats_a_partial_post_data_buffer():
    page, probe, _ = _sized_probe(1_000_000)
    up = _SizedReq("https://muse.example/api/upload", body=4, headers={"content-length": "1048776"})
    assert _run(page, probe, ("request", up), ("requestfinished", up)) is True
    assert probe.evidence()["matched"]["body_bytes"] == 1_048_776


def test_upload_probe_without_a_min_body_keeps_the_old_any_write_rule():
    HM = _hm()
    page = _Page({"chip": True, "busy": False})
    probe, _ = HM.make_upload_probe(page, "b1.zip")
    r = _Req()
    page.handlers["request"](r)
    page.handlers["requestfinished"](r)
    assert asyncio.run(probe()) is True


def test_wait_for_upload_puts_the_probe_evidence_into_the_receipt():
    class P:
        def __call__(self):
            return False
        def evidence(self):
            return {"matched": None, "ignored": []}
    out = _wait(P(), 5.0)
    assert out["evidence"] == {"matched": None, "ignored": []} and out["mode"] == "cap"
    assert "evidence" not in _wait(lambda: False, 5.0)     # a plain probe: receipt exactly as before


def test_upload_poll_a_hung_probe_cannot_outlive_the_cap():
    async def hung():
        await asyncio.sleep(3600)
    out = asyncio.run(_hm().wait_for_upload(hung, 0.3, shadow=True, poll_s=0.05))
    assert out["mode"] == "cap" and out["errors"] >= 1 and out["waited_s"] < 2.0


# ---- G-PACE: parallel re-probe, a failing account stays excluded ----------------------------------------------------------------

def test_reprobe_parallel_runs_together_and_keeps_input_order():
    barrier = threading.Barrier(3, timeout=5)

    def rp(a: str) -> str:
        barrier.wait()   # only returns if all three run at once
        return "ok"
    out = LR.reprobe_accounts_parallel(rp, ["A", "B", "C"], stop_event=threading.Event(), max_workers=3)
    assert list(out) == ["A", "B", "C"] and set(out.values()) == {"ok"}


def test_reprobe_halt_skips_unstarted_accounts_and_a_failure_is_never_ok():
    ev = threading.Event()
    seen: List[str] = []

    def rp(a: str) -> str:
        seen.append(a)
        if a == "B":
            return "halt"
        if a == "C":
            raise RuntimeError("login page gone")
        return "retire:A is out of quota" if a == "A" else "ok"
    out = LR.reprobe_accounts_parallel(rp, ["A", "B", "C", "D"], stop_event=ev, max_workers=1)
    assert out["A"].startswith("retire:") and out["B"] == "halt" and ev.is_set()
    assert out["C"] == "skipped:halt" and out["D"] == "skipped:halt" and seen == ["A", "B"]
    assert all(v != "ok" for v in out.values())
    ev2 = threading.Event()
    crashed = LR.reprobe_accounts_parallel(rp, ["C"], stop_event=ev2, max_workers=2)
    assert crashed["C"].startswith("retire:") and "crashed" in crashed["C"]


def test_reprobe_many_retires_failed_accounts_and_stops_on_halt(tmp_path, monkeypatch):
    monkeypatch.setenv(SP.REPROBE_FLAG, "0")
    plan = make_plan(tmp_path, [wave("w1")], accounts=("A", "B", "C"))
    r = LR.LaneRunner(plan, runner=Fake(), sleep=lambda s: None, base_env={})
    order: List[str] = []
    monkeypatch.setattr(r, "_reprobe", lambda a, why, wid="", **kw: (order.append(a), "retire:out of quota" if a == "B"
                                                              else "ok")[1])
    assert r.reprobe_many(["A", "B", "C"], "preprod") == {"A": "ok", "B": "retire:out of quota", "C": "ok"}
    assert order == ["A", "B", "C"]                                  # flag off: one at a time, as before
    assert r.accounts["B"].retired and not r.accounts["A"].retired and not r.accounts["C"].retired
    # flag on: parallel, same results
    plan2 = make_plan(tmp_path, [wave("w1")], accounts=("A", "B", "C"), reprobe_parallel=True)
    r2 = LR.LaneRunner(plan2, runner=Fake(), sleep=lambda s: None, base_env={})
    monkeypatch.setattr(r2, "_reprobe", lambda a, why, wid="", **kw: "halt" if a == "A" else "ok")
    out = r2.reprobe_many(["A", "B", "C"], "preprod")
    assert out["A"] == "halt" and r2.stop_event.is_set() is True and not any(a.retired for a in r2.accounts.values())


# ---- astra r1 fixes ---------------------------------------------------------------------------------------------------------

def test_a_worker_waiting_in_next_also_ends_on_a_halt_from_another_process(tmp_path, monkeypatch):
    r = _waiting_runner(tmp_path, monkeypatch, flag=True)
    r.waves["w2"].after = ["w1"]      # w2 is not ready for anyone while w1 is PENDING/RUNNING
    r.waves["w1"].state = "RUNNING"   # w1 is busy elsewhere, so B has nothing to take and waits in _next
    got: List[Any] = []
    t = threading.Thread(target=lambda: got.append(r._next("B")), daemon=True)
    t.start()
    time.sleep(0.3)
    assert t.is_alive() and not r.stop_event.is_set()
    H.set_halt("CAPTCHA on another account", source="test")
    t.join(10)
    assert not t.is_alive() and got == [None] and "PRODUCTION_HALT" in r.stop_reason


def test_reprobe_many_starts_no_login_while_a_halt_stands(tmp_path, monkeypatch):
    plan = make_plan(tmp_path, [wave("w1")], accounts=("A", "B"), reprobe_parallel=True)
    r = LR.LaneRunner(plan, runner=Fake(), sleep=lambda s: None, base_env={})
    called: List[str] = []
    monkeypatch.setattr(r, "_reprobe", lambda a, why, wid="", **kw: (called.append(a), "ok")[1])
    H.set_halt("CAPTCHA on another account", source="test")
    out = r.reprobe_many(["A", "B"], "preprod")
    assert called == [] and set(out.values()) == {"skipped:halt"} and r.stop_event.is_set()


def test_reprobe_many_quarantines_the_account_whose_login_met_a_challenge(tmp_path):
    fake = Fake()
    fake.verify_rc = LR.EXIT_HALTED
    seen: List[List[str]] = []
    inner = fake.__call__

    def run_cmd(argv, cwd, env, stdin_text, err_path):
        if list(argv)[3:5] == ["broker", "halt"] or (len(argv) > 4 and argv[3] == "broker" and argv[4] == "halt"):
            seen.append(list(argv))
            return 0, "{}"
        return inner(argv, cwd, env, stdin_text, err_path)
    plan = make_plan(tmp_path, [wave("w1")], accounts=("A",))
    r = LR.LaneRunner(plan, runner=run_cmd, sleep=lambda s: None, base_env={})
    assert r.reprobe_many(["A"], "preprod") == {"A": "halt"}
    assert seen and "--account" in seen[0] and seen[0][seen[0].index("--account") + 1] == "A"
    assert "muse" in seen[0]


def test_reprobe_many_never_reports_a_failed_login_as_ok(tmp_path):
    from test_lane_runner import reprobe_fake
    fake = reprobe_fake()
    fake.verify_rc = 1                                    # login failed ...
    fake.rows["A"].update(status="ERROR", weekly_remaining_pct=80.0)   # ... but the OLD usage_info is still there
    plan = make_plan(tmp_path, [wave("w1")], accounts=("A",))
    r = LR.LaneRunner(plan, runner=fake, sleep=lambda s: None, base_env={})
    out = r.reprobe_many(["A"], "preprod")
    assert out["A"].startswith("retire:") and r.accounts["A"].retired and fake.probes == []


# ---- WP slice2 fixes (review r1): one resolution of the parallel re-probe switch for load_plan and the autopilot --------------
@pytest.mark.parametrize("proc,plan_env,explicit,want", [
    (None, None, None, True),            # default ON
    ("0", None, None, False),            # process env off switch
    (None, "0", None, False),            # plan env off switch
    ("0", "1", None, True),              # the runner overlays plan env on the process env: effective value is 1
    ("1", "0", None, False),
    ("0", "0", True, True),              # an explicit plan value wins
    (None, None, False, False),
])
def test_s2_reprobe_parallel_resolution(monkeypatch, proc, plan_env, explicit, want):
    if proc is None:
        monkeypatch.delenv(SP.REPROBE_FLAG, raising=False)
    else:
        monkeypatch.setenv(SP.REPROBE_FLAG, proc)
    env = None if plan_env is None else {SP.REPROBE_FLAG: plan_env}
    assert SP.reprobe_parallel(explicit, env) is want


def test_s2_autopilot_honours_the_plan_level_off_switches(monkeypatch):
    from film_pipeline.agentic import lane_autopilot as AP
    monkeypatch.delenv(SP.REPROBE_FLAG, raising=False)
    assert AP._pacing_reprobe_on({}) is True
    assert AP._pacing_reprobe_on({"env": {SP.REPROBE_FLAG: "0"}}) is False
    assert AP._pacing_reprobe_on({"reprobe_parallel": False}) is False
