"""WP S (iii): one overdue job must not stop the run. With WAVE_SCHEDULER_V1 on the held job never blocks the other shots;
this file pins the two pieces that were still missing: the producer gives up waiting BEFORE the producer_timeout_s kill (a
kill leaves no lane_result.json, so recover-result is NOT_APPLICABLE and the job stays held forever), and a held job that
later clears is consumed so the run ends DONE (not STOP_HELD)."""
from __future__ import annotations

import json

import pytest

from film_pipeline.agentic import lane_runner as LR
from test_lane_runner import Fake, make_speed_plan, run, wave
from test_wave_scheduler_v1 import World, _flag, _video_sizes


def _producer_env(fake):
    (prod,) = fake.of("pool_runner")
    return prod["env"]


def test_the_producer_wait_is_capped_below_the_kill_timeout(tmp_path):
    fake = Fake()
    run(make_speed_plan(tmp_path, [wave("w1")], accounts=("A",), producer_timeout_s=900), fake)
    cap = int(_producer_env(fake)["MUSE_WAIT_CAP_S"])
    assert 0 < cap < 900 and cap == LR.producer_wait_cap_s(900) == 810


def test_no_cap_without_a_producer_timeout_or_when_the_operator_set_one(tmp_path):
    fake = Fake()
    run(make_speed_plan(tmp_path, [wave("w1")], accounts=("A",)), fake)
    assert "MUSE_WAIT_CAP_S" not in _producer_env(fake)
    fake = Fake()
    run(make_speed_plan(tmp_path, [wave("w1")], accounts=("A",), producer_timeout_s=900,
                        producer_env={"MUSE_WAIT_CAP_S": "123"}), fake)
    assert _producer_env(fake)["MUSE_WAIT_CAP_S"] == "123"


@pytest.mark.parametrize("timeout,cap", [(60, 30), (30, 1), (900, 810), (2700, 2430), (10, 1)])
def test_cap_leaves_the_producer_time_to_write_its_own_result(timeout, cap):
    assert LR.producer_wait_cap_s(timeout) == cap


def test_the_muse_client_wait_never_outlasts_the_cap(monkeypatch):
    from muse_studio.core.headless_muse_client import HeadlessMuseClient as H
    for k in ("MUSE_VIDEO_TIMEOUT_S", "MUSE_KF_TIMEOUT_S", "MUSE_WAIT_CAP_S"):
        monkeypatch.delenv(k, raising=False)
    assert H.compute_adaptive_timeout(6) == 1740 and H.compute_adaptive_timeout(4, False) == 780
    monkeypatch.setenv("MUSE_WAIT_CAP_S", "100")
    assert H.compute_adaptive_timeout(6) == 100 and H.compute_adaptive_timeout(4, False) == 100
    monkeypatch.setenv("MUSE_VIDEO_TIMEOUT_S", "900")   # the operator override is capped too
    assert H.compute_adaptive_timeout(6) == 100
    monkeypatch.setenv("MUSE_WAIT_CAP_S", "5000")        # a cap above the wait changes nothing
    assert H.compute_adaptive_timeout(6) == 900
    monkeypatch.setenv("MUSE_WAIT_CAP_S", "abc")
    assert H.compute_adaptive_timeout(6) == 900


def test_a_held_overdue_job_that_later_clears_ends_the_run_done_with_the_rest_passed(tmp_path):
    w = _flag(World(tmp_path, stills=(), video=("V1", "V2", "V3"), needs={}, wave_size=1))
    w.video_script["V1"] = ["LANE_CUSTODY_AMBIGUOUS"]
    seen = {"n": 0}

    def custody(jd, info):
        if "V1" in (info.get("slots") or []):
            seen["n"] += 1
            return seen["n"] > 2, ""
        return True, ""
    w.custody = custody

    def lane_cmd(argv):
        w.lane_calls.append(list(argv))
        if "pool_runner" in argv[2] and "recover-result" in argv:
            w.report["failed_or_missing"] = [x for x in w.report["failed_or_missing"] if x.get("shot_id") != "V1"]
            w.report["passed_clips"]["V1"] = "x.mp4"
            (w.muse / "qc_audit_report.json").write_text(json.dumps(w.report), encoding="utf-8")
            return 0, "{}"
        return 0, "{}"
    out, code = w.go(lane_cmd=lane_cmd)
    sent = [i for x in _video_sizes(w) for i in x]
    assert sent.count("V1") == 1                                            # never resent over the held slot
    assert (code, out["code"]) == (0, "DONE") and not out["held"], out
    assert w.state()["video"]["V2"]["status"] == "PASS" and w.state()["video"]["V3"]["status"] == "PASS"
    assert any("--reconcile-late-result" in c for c in w.lane_calls)
