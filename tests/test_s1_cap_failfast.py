"""gpt1min finding 2: a budget cap refusal at acquire is deterministic for that wave; it fails the wave on the first
refusal (no max_wave_attempts retries), and the other waves still run. Fakes only (tmp dirs)."""
from __future__ import annotations

import threading

import pytest

from test_lane_runner import Fake, TOKEN, make_plan, run, wave

LR_MAX = 6   # max_wave_attempts default


@pytest.mark.parametrize("code", ["BUDGET_EXCEEDED", "BUDGET_DAILY_EXCEEDED"])
def test_a_cap_refusal_fails_its_wave_on_the_first_try(tmp_path, code):
    fake = Fake()
    calls = []

    def acquire(a, w):
        calls.append(w)
        if w == "w1":
            return {"ok": False, "code": code, "reason": "9 spent + 5 > cap 9"}
        return {"ok": True, "code": "OK", "lease": {"lease_token": TOKEN}}
    fake.acquire = acquire
    # one account: no sibling wave is RUNNING when w1 is refused, so the refusal is final
    out = run(make_plan(tmp_path, [wave("w1"), wave("w2")], accounts=("A",)), fake)
    assert out["waves"]["w1"]["state"] == "FAILED" and out["waves"]["w2"]["state"] == "DONE"
    assert calls.count("w1") == 1, calls
    assert code in out["waves"]["w1"]["reason"]


def _sibling_world(cap_frees: bool):
    """Interim review R2: w1 is refused for the cap while w2 (another account) is RUNNING with a live reservation."""
    fake = Fake()
    calls = []
    refused = threading.Event()

    def acquire(a, w):
        calls.append(w)
        if w == "w1" and (not refused.is_set() or not cap_frees):
            refused.set()
            return {"ok": False, "code": "BUDGET_EXCEEDED", "reason": "8 spent + 2 > cap 9"}
        return {"ok": True, "code": "OK", "lease": {"lease_token": TOKEN}}

    def producer_rc(a, w):
        if w == "w2":
            assert refused.wait(timeout=30)   # w2 stays RUNNING until w1 has been refused once
        return 0
    fake.acquire, fake.producer_rc = acquire, producer_rc
    return fake, calls


def test_a_cap_refusal_while_a_sibling_runs_retries_after_the_sibling_settles(tmp_path):
    fake, calls = _sibling_world(cap_frees=True)
    plan = make_plan(tmp_path, [wave("w2", accounts=["B"]), wave("w1", accounts=["A"])])
    out = run(plan, fake)
    assert out["waves"]["w1"]["state"] == "DONE" and out["waves"]["w2"]["state"] == "DONE", out["waves"]
    assert calls.count("w1") == 2, calls


def test_a_cap_refusal_that_persists_after_the_sibling_fails_the_wave(tmp_path):
    fake, calls = _sibling_world(cap_frees=False)
    # enough account waits that the wave attempt limit, not the account, ends a slow sibling race
    plan = make_plan(tmp_path, [wave("w2", accounts=["B"]), wave("w1", accounts=["A"])], max_account_waits=10)
    out = run(plan, fake)
    assert out["waves"]["w1"]["state"] == "FAILED" and "BUDGET_EXCEEDED" in out["waves"]["w1"]["reason"]
    assert out["waves"]["w2"]["state"] == "DONE"
    assert 2 <= calls.count("w1") <= LR_MAX, calls

