"""gpt1min finding 2: a budget cap refusal at acquire is deterministic for that wave; it fails the wave on the first
refusal (no max_wave_attempts retries), and the other waves still run. Fakes only (tmp dirs)."""
from __future__ import annotations

import pytest

from test_lane_runner import Fake, TOKEN, make_plan, run, wave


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
    out = run(make_plan(tmp_path, [wave("w1"), wave("w2")]), fake)
    assert out["waves"]["w1"]["state"] == "FAILED" and out["waves"]["w2"]["state"] == "DONE"
    assert calls.count("w1") == 1, calls
    assert code in out["waves"]["w1"]["reason"]
