"""Round B step B4 (AFP side): contract `afp-muse-lane/1` s11, one halt across Muse and AFP.

A REAL broker (SQLite + the `film_pipeline.cli` child the bridge spawns) on scratch dirs, and Muse's real `send_halt` in
this process for the Muse half. No browser, no Muse send, no network; every path is under the test root (the isolation
plugin gives each test its own AFP_STATE_DIR, AFP_HALT_FILE and MUSE_HALT_FILE).
"""
from __future__ import annotations

import json
import threading

import pytest

from film_pipeline.agentic import broker_api as api
from film_pipeline.agentic import lane_intake as LI
from film_pipeline.agentic.broker import AdmitRequest, Broker, Child
from film_pipeline.production import halt as H
from muse_studio.core import broker_bridge as bb
from muse_studio.core import send_halt
from s2_lite_support import make_world

NO_CAPS = {"machine_caps": {}, "provider_caps": {}}


def http(key, take, shot, **kw):
    kw.setdefault("holder", "h")
    return AdmitRequest(lease_key=key, children=[Child(take, 1.0, take_id=take, shot_key=shot)], film_id="f",
                        needs_account=False, provider="http-test", **kw)


@pytest.fixture(autouse=True)
def muse_lane():
    send_halt._reset_memory()
    send_halt.set_lane_id("LANE_B4A")
    yield
    send_halt.set_lane_id(None)
    send_halt._reset_memory()


def block(account="acc_b4", batch="B1"):
    """Muse's side of a block: disable Enter, publish under the lock (returns the publication status)."""
    return send_halt.publish_halt(send_halt.halt_info(RuntimeError("BLOCKED: captcha"), account, batch))


def marker(name, **body):
    H.pending_dir().mkdir(parents=True, exist_ok=True)
    path = H.pending_dir() / f"{name}.json"
    path.write_text(json.dumps({"provider": "muse", "account_id": "m1", "reason": "captcha", "ts": "t", **body}),
                    encoding="utf-8")
    return path


def history():
    return [json.loads(line) for line in H.history_path().read_text(encoding="utf-8").splitlines()]


def lane_intake(w, **kw):
    return LI.intake_job(w.job["job_key"], store=w.store, broker_db=w.broker.db_path, run_muse_steps=False, **kw)


def alarms(w):
    return [e["state"] for e in w.store.events(job_key=w.job["job_key"]) if e["kind"] == "ALARM"]


# ---- write order -----------------------------------------------------------------------------------------------------------
def test_halt_between_gate_and_commit(tmp_path, monkeypatch):
    """The broker check has read every signal and not yet committed SUBMITTING: Muse cannot publish in between (the
    check holds the machine halt-file lock), so its publication times out into a marker. The check legitimately
    commits; after that every gate refuses and the locked publication lands."""
    monkeypatch.setenv("MUSE_HALT_LOCK_TIMEOUT_S", "0.3")
    broker = Broker(tmp_path / "pool.sqlite3", **NO_CAPS)
    lease = broker.admit(http("H1", "t1", "g1:v1"))["lease"]
    read, go_on, result = threading.Event(), threading.Event(), {}
    real = Broker._stop_refusal

    def slow(self):
        out = real(self)
        read.set()
        go_on.wait(10)
        return out

    monkeypatch.setattr(Broker, "_stop_refusal", slow)
    worker = threading.Thread(target=lambda: result.update(
        broker.before_enter("H1", lease_token=lease["lease_token"], child_key="t1")))
    worker.start()
    assert read.wait(10)
    status = block()   # between the check's read and its commit
    go_on.set()
    worker.join(10)
    monkeypatch.setattr(Broker, "_stop_refusal", real)
    assert status == "HALT_PUBLICATION_PENDING" and not send_halt.halt_path().exists()
    assert result["go"], "a check that read no halt before the publication attempt is a legitimately admitted send"
    assert len(list(H.pending_dir().glob("LANE_B4A-*.json"))) == 1   # the marker was written before any retry
    refused = broker.admit(http("H2", "t2", "g2:v1"))
    assert refused["code"] == "HALT_PENDING"
    assert send_halt.finish_publication(window_s=5) == "PUBLISHED"   # lock free: the locked publication lands
    assert broker.admit(http("H3", "t3", "g3:v1"))["code"] == "PRODUCTION_HALT"


def test_halt_order_muse_first(tmp_path):
    """Muse writes muse_halt.json and releases the lock; the broker is told after. In between, every gate refuses."""
    broker = Broker(tmp_path / "pool.sqlite3", **NO_CAPS)
    lease = broker.admit(http("H1", "t1", "g1:v1"))["lease"]
    assert block() == "PUBLISHED" and not H.is_halted()   # the AFP halt does not exist yet ...
    assert broker.admit(http("H2", "t2", "g2:v1"))["code"] == "PRODUCTION_HALT"   # ... the Muse file already stops it
    check = api.check_before_enter("H1", lease["lease_token"], "t1", db=broker.db_path)
    assert check["code"] == "NOT_SENT_PROVEN" and check["cause"] == "PRODUCTION_HALT"
    assert send_halt.finish_publication(window_s=2) == "PUBLISHED" and send_halt.broker_halt() == "OK"
    assert H.is_halted() and "muse/acc_b4" in H.halt_reason()
    # both halts must be cleared: the AFP clear alone leaves the Muse file refusing
    H.clear_halt("human:owner", "reviewed the captcha")
    assert H.stop_signals()[0] == "PRODUCTION_HALT" and "Muse halt file" in H.stop_signals()[1]
    send_halt.clear_halt()
    assert H.stop_signals() == ("", "")


def test_halt_order_afp_first(tmp_path):
    """The AFP halt is set first (another lane, the Owner): Muse's gate already refuses; the Muse block still
    publishes its own file, the broker keeps the FIRST AFP halt and appends the second warning."""
    H.set_halt("flow warning on another account", source="test")
    assert send_halt.send_stop()["signal"] == "AFP_HALT"
    assert block() == "PUBLISHED"
    assert send_halt.finish_publication(window_s=2) == "PUBLISHED" and send_halt.broker_halt() == "OK"
    halt = H.read_halt()
    assert halt["reason"] == "flow warning on another account"
    assert any("muse/acc_b4" in e.get("reason", "") for e in halt["events"])
    H.clear_halt("human:owner", "reviewed both warnings")
    assert H.stop_signals()[0] == "PRODUCTION_HALT", "the Muse file still halts after the AFP clear"
    send_halt.clear_halt()
    assert H.stop_signals() == ("", "")


# ---- the broker cannot be told ------------------------------------------------------------------------------------------------
def test_halt_broker_unreachable(tmp_path, monkeypatch):
    """Muse published but the bridge call failed (UNCERTAIN): BROKER_HALT_FAILED, exit 4, and AFP intake sets the AFP
    halt from the lane's exit code 4."""
    w = make_world(tmp_path, n=1)
    w.clean_run()
    monkeypatch.setattr(bb, "_CLI_MODULE", "no_such_broker_cli_b4")
    assert block() == "PUBLISHED"
    assert send_halt.finish_publication(window_s=1) == "PUBLISHED"
    assert send_halt.broker_halt() == "BROKER_HALT_FAILED" and not H.is_halted()
    assert send_halt.halt_path().is_file()   # every gate keeps refusing meanwhile
    assert H.stop_signals()[0] == "PRODUCTION_HALT"
    monkeypatch.undo()
    out = lane_intake(w, lane_exit_code=4)   # the lane exits 4 whatever the broker said
    assert out["post"].get("halt_set") is True and H.is_halted() and "lane" in H.halt_reason()


# ---- lock timeout, markers -----------------------------------------------------------------------------------------------------
def test_halt_lock_timeout_marker(tmp_path, monkeypatch):
    monkeypatch.setenv("MUSE_HALT_LOCK_TIMEOUT_S", "0.2")
    w = make_world(tmp_path, n=1)
    w.clean_run()
    with api.halt_file_lock(timeout_s=5.0):   # the machine halt-file lock is held (a broker check, say)
        assert block() == "HALT_PUBLICATION_PENDING"
    names = [p.name for p in H.pending_dir().glob("*.json")]
    assert names == [f"LANE_B4A-{send_halt.INCARNATION_ID}.json"] and not send_halt.halt_path().exists()
    refused = Broker(tmp_path / "other.sqlite3", **NO_CAPS).admit(http("H9", "t9", "g9:v1"))
    assert refused["code"] == "HALT_PENDING" and names[0] in refused["reason"]
    # the lane gave up after its window: lane_result says so, intake sets the AFP halt and alarms
    w.write_lane_result([w.lane_child(0)], status="HALTED", halt_publication="HALT_PUBLICATION_PENDING")
    out = lane_intake(w, lane_exit_code=4)
    assert out["post"].get("halt_set") is True and H.is_halted()
    assert alarms(w) == ["MUSE_HALT_PUBLICATION_PENDING"]


def test_halt_pending_unwritten(tmp_path):
    """Lock held AND no marker could be written: the lane exits 4 with HALT_PENDING_UNWRITTEN. Nothing on disk says
    so, so intake must set the AFP halt from lane_result alone, even without the exit code."""
    w = make_world(tmp_path, n=1)
    w.clean_run()
    w.write_lane_result([w.lane_child(0)], status="HALTED", halt_publication="HALT_PENDING_UNWRITTEN")
    out = lane_intake(w, lane_stopper=lambda reason: {"matched": [], "killed": [], "failed": [], "error": ""})   # B7a
    # no exit code passed: the named halt_publication is the signal
    assert out["post"].get("halt_set") is True and H.is_halted()
    assert alarms(w) == ["MUSE_HALT_PENDING_UNWRITTEN"]
    assert w.store.find_job(w.job["job_key"])["halt_set"] == 1


def test_halt_pending_published_needs_no_alarm(tmp_path):
    w = make_world(tmp_path, n=1)
    w.clean_run()
    w.write_lane_result([w.lane_child(0)], status="HALTED", halt_publication="PUBLISHED")
    out = lane_intake(w, lane_exit_code=4)
    assert out["post"].get("halt_set") is True and alarms(w) == []


def test_halt_two_lanes(tmp_path, monkeypatch):
    """Two lanes block while the lock is held: two distinct markers; one halt file once the lock is free."""
    monkeypatch.setenv("MUSE_HALT_LOCK_TIMEOUT_S", "0.1")
    with api.halt_file_lock(timeout_s=5.0):
        assert block("acc_a", "BA") == "HALT_PUBLICATION_PENDING"
        send_halt._reset_memory()
        send_halt.set_lane_id("LANE_B4B")
        assert block("acc_b", "BB") == "HALT_PUBLICATION_PENDING"
    inc = send_halt.INCARNATION_ID
    assert sorted(p.name for p in H.pending_dir().glob("*.json")) == [f"LANE_B4A-{inc}.json", f"LANE_B4B-{inc}.json"]
    assert send_halt.finish_publication(window_s=5) == "PUBLISHED"   # lane B publishes; A's marker stays
    assert json.loads(send_halt.halt_path().read_text(encoding="utf-8"))["account_id"] == "acc_b"
    assert send_halt.broker_halt() == "OK" and H.is_halted()
    assert len(list(H.pending_dir().glob("*.json"))) == 2   # markers are the Owner's to clear


# ---- unreadable halt_pending/ ---------------------------------------------------------------------------------------------------
def test_halt_pending_unreadable(tmp_path):
    broker = Broker(tmp_path / "pool.sqlite3", **NO_CAPS)
    lease = broker.admit(http("H1", "t1", "g1:v1"))["lease"]
    H.pending_dir().parent.mkdir(parents=True, exist_ok=True)
    H.pending_dir().write_text("not a directory", encoding="utf-8")   # cannot be listed
    refused = broker.admit(http("H2", "t2", "g2:v1"))
    assert refused["code"] == "HALT_PENDING" and "cannot be listed" in refused["reason"]
    check = api.check_before_enter("H1", lease["lease_token"], "t1", db=broker.db_path)
    assert check["code"] == "NOT_SENT_PROVEN" and check["cause"] == "HALT_PENDING"
    stop = send_halt.send_stop()   # the Muse lane gate agrees
    assert stop["signal"] == "halt_pending" and stop["reason"] == "UNREADABLE"
    H.set_halt("a halt exists", source="test")
    with pytest.raises(RuntimeError, match="cannot be listed"):   # and a clear cannot proceed blind
        H.clear_halt("human:owner", "reviewed", include_pending=True)
    assert H.is_halted()


def test_halt_clear_pending(tmp_path):
    m1 = marker("LANE_B4A-inc1", account_id="acc_a", reason="captcha on a")
    m2 = marker("LANE_B4B-inc2", account_id="acc_b", reason="captcha on b")
    note = H.pending_dir() / "note.txt"
    note.write_text("not a marker", encoding="utf-8")
    with pytest.raises(RuntimeError, match="--include-pending"):   # refuses while markers exist, even with no halt
        H.clear_halt("human:owner", "reviewed")
    assert m1.exists() and m2.exists() and not H.is_halted() and not H.history_path().exists()   # nothing published
    entry = H.clear_halt("human:owner", "reviewed both markers", include_pending=True)
    assert entry["published_pending"] == ["halt_pending/LANE_B4A-inc1", "halt_pending/LANE_B4B-inc2"]
    sources = [h["event"]["source"] for h in history() if h["action"] == "set"]
    assert sources == ["halt_pending:LANE_B4A-inc1", "halt_pending:LANE_B4B-inc2"]   # published BEFORE the clear
    assert history()[-1]["action"] == "clear"
    assert not m1.exists() and not m2.exists() and note.exists()   # only those marker ids were removed
    assert not H.is_halted() and H.stop_signals() == ("", "")


# ---- both halts ------------------------------------------------------------------------------------------------------------------
def test_block_sets_both_halts(tmp_path):
    broker = Broker(tmp_path / "pool.sqlite3", **NO_CAPS)
    assert broker.admit(http("H1", "t1", "g1:v1"))["ok"]
    assert block() == "PUBLISHED" and send_halt.finish_publication(window_s=2) == "PUBLISHED"
    assert send_halt.broker_halt() == "OK"
    assert send_halt.halt_path().is_file() and H.read_muse_halt() is not None   # the Muse halt
    halt = H.read_halt()   # and the AFP halt, set by the broker `halt` verb from lane:muse
    assert halt is not None and halt["source"] == "lane:muse" and "acc_b4" in halt["reason"]
    assert broker.admit(http("H2", "t2", "g2:v1"))["code"] == "PRODUCTION_HALT"
    assert send_halt.send_stop() is not None
