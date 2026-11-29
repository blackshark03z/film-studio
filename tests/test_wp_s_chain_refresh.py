"""WP S (iv): a take_chaining refresh that cannot START (Windows 0xC0000142 process-init failure) must not stop the run:
bounded retries with a backoff, then only the chained shots wait; the rest of the film goes on."""
from __future__ import annotations

import pytest

from film_pipeline.agentic import lane_autopilot as AP
from test_s1_chaining import Refresh, _chain_world, _video_ids

LOADER = -1073741502   # 0xC0000142 as a signed Windows exit code
SPAWN = {"error": "EXIT_3221225794: ", "transient": True}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("AFP_AUTOPILOT_NO_PROBE_CHECK", "1")
    monkeypatch.setenv("AFP_MIN_FREE_GB", "1")


def _attention(w):
    p = w.film / "_autopilot" / "ATTENTION.md"
    return p.read_text(encoding="utf-8") if p.exists() else ""


def test_the_bridge_marks_a_process_that_could_not_start_as_transient():
    for rc in (LOADER, 3221225794, 125, 127):
        got = AP.take_chaining.refresh("p", cmd=lambda argv, rc=rc: (rc, ""), py="py")
        assert got["error"].startswith(f"EXIT_{rc}") and got["transient"] is True, rc
    got = AP.take_chaining.refresh("p", cmd=lambda argv: (1, ""), py="py")
    assert got["error"].startswith("EXIT_1") and "transient" not in got


def test_a_refresh_that_fails_to_start_three_times_then_works_recovers_without_a_restart(tmp_path, monkeypatch):
    w = _chain_world(tmp_path)
    rf = Refresh(w, [dict(SPAWN), dict(SPAWN), dict(SPAWN), {"applied": ["V2"], "waiting": []}])
    monkeypatch.setattr(AP.take_chaining, "refresh", rf)
    out, code = w.go()
    assert (code, out["code"]) == (0, "DONE"), out
    assert len(rf.calls) == 4 and _video_ids(w) == [["V1", "V3"], ["V2"]]
    assert [s for s in w.clock.sleeps if s in AP.CHAIN_REFRESH_BACKOFF_S][:3] == list(AP.CHAIN_REFRESH_BACKOFF_S)
    assert w.state()["stop"] in ("", None)


def test_a_refresh_that_never_starts_parks_only_the_chain_and_the_rest_goes_on(tmp_path, monkeypatch):
    w = _chain_world(tmp_path)
    rf = Refresh(w, [dict(SPAWN) for _ in range(20)])
    monkeypatch.setattr(AP.take_chaining, "refresh", rf)
    out, code = w.go()
    st = w.state()
    assert st["stop"] in ("", None) and out["code"] != "STOP_CHAIN_REFRESH", out
    assert st["video"]["V1"]["status"] == st["video"]["V3"]["status"] == "PASS"
    assert st["video"]["V2"]["status"] == "FLAGGED" and st["video"]["V2"]["reason"].startswith("CHAIN_REFRESH_FAILED")
    assert _video_ids(w) == [["V1", "V3"]]                        # V2 never went out without its ref
    assert len(rf.calls) <= 2 * (1 + len(AP.CHAIN_REFRESH_BACKOFF_S))   # bounded: no spin
    assert "CHAIN_REFRESH_PARKED" in _attention(w)


def test_a_refresh_that_times_out_is_not_retried_as_a_series_and_only_parks_the_chain(tmp_path, monkeypatch):
    got = AP.take_chaining.refresh("p", cmd=lambda argv: (127, "TimeoutExpired: 600 s"), py="py")
    assert got["transient"] is True and got["timed_out"] is True
    w = _chain_world(tmp_path)
    rf = Refresh(w, [dict(got) for _ in range(20)])
    monkeypatch.setattr(AP.take_chaining, "refresh", rf)
    w.go()
    st = w.state()
    assert st["stop"] in ("", None) and st["video"]["V2"]["status"] == "FLAGGED"
    assert len(rf.calls) <= 4 and not [s for s in w.clock.sleeps if s in AP.CHAIN_REFRESH_BACKOFF_S]


def test_a_refresh_error_that_is_not_a_start_failure_still_stops_the_run(tmp_path, monkeypatch):
    w = _chain_world(tmp_path)
    rf = Refresh(w, [{"error": "MANIFEST_CHANGED"}, {"error": "NO_MANIFEST"}])
    monkeypatch.setattr(AP.take_chaining, "refresh", rf)
    w.go()
    assert w.state()["stop"] == "STOP_CHAIN_REFRESH" and len(rf.calls) == 2
