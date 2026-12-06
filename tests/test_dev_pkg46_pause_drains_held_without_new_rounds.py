"""Dev Package #46: `autopilot_pause.json` must never launch new rounds while draining `held` jobs.

Regression test for the live E8 (`round_224 -> round_227`) bug where `AP.request_pause()` wrote
`autopilot_pause.json`, a round ended with 1 `AMBIGUOUS` (`held`) wave while other items remained
`PENDING`, `pause_if_safe()` returned `False` (waiting for `held`), and `Ctx.run()` proceeded to
call `self.pick(...)` and launch brand-new rounds forever instead of draining `held` and stopping
cleanly with `STOP_PAUSED`.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from film_pipeline.agentic import lane_autopilot as AP  # noqa: E402
from test_s1_autopilot import World  # noqa: E402


@pytest.fixture(autouse=True)
def _no_real_probe_db(monkeypatch):
    monkeypatch.setenv("AFP_AUTOPILOT_NO_PROBE_CHECK", "1")
    monkeypatch.setenv("AFP_MIN_FREE_GB", "1")


def test_pause_requested_mid_round_with_held_wave_drains_held_without_starting_new_rounds(tmp_path: Path) -> None:
    w = World(tmp_path, stills=("S1",), video=("V1",), accounts=["acc_1"], streaming=False)
    w.still_script["S1"] = ["LANE_CUSTODY_AMBIGUOUS"]
    cleared = {"n": 0}

    def custody(jd, info):
        cleared["n"] += 1
        return (cleared["n"] > 1, "")

    w.custody = custody

    orig_run_round = w.run_round

    def run_round_and_pause(plan_path: Path, *args, **kwargs):
        out = orig_run_round(plan_path, *args, **kwargs)
        AP.request_pause(w.spec_path, "upgrade_runtime_between_rounds", clock=w.clock)
        return out

    w.run_round = run_round_and_pause  # type: ignore[method-assign]

    def lane_cmd(argv):
        w.lane_calls.append(list(argv))
        if "pool_runner" in argv[2]:
            (w.muse / "assets" / "setups" / "S1.png").write_bytes(b"new-S1")
        return 0, "{}"

    out, rc = w.go(lane_cmd=lane_cmd)
    assert rc == 1
    assert out["code"] == "STOP_PAUSED"
    assert "upgrade_runtime_between_rounds" in out["stop_reason"]
    # S1 became held in round 1 while V1 remained PENDING; pause drained S1's hold and stopped BEFORE starting V1!
    assert [s["wave"]["ids"] for s in w.sent] == [["S1"]]
    saved_st = json.loads(Path(out["state_path"]).read_text(encoding="utf-8"))
    assert saved_st["video"]["V1"]["status"] == "PENDING"
