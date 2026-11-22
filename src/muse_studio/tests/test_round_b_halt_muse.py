"""Round B step B4 (Muse side): contract `afp-muse-lane/1` s11, one halt across Muse and AFP.

A Muse block takes the halt-file lock, writes `muse_halt.json`, releases the lock, THEN calls the broker `halt` verb
through `core/broker_bridge.py` (a REAL broker CLI in a child process on scratch dirs: no browser, no send, no network,
nothing outside tmp). A failed or UNCERTAIN call is never silent: Muse still exits 4 and AFP intake sets the AFP halt.
The `halt_publication` names are one set: PUBLISHED, HALT_PUBLICATION_PENDING, HALT_PENDING_UNWRITTEN.
"""
import json
import os
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from muse_studio.tests import _halt_env  # noqa: F401  (scratch MUSE_HALT_FILE / AFP_STATE_DIR without the conftest)

import muse_studio.core.headless_muse_client as hmc
import muse_studio.pool_runner as pool_runner
from muse_studio.core import broker_bridge as bb
from muse_studio.core import send_halt
from muse_studio.core.headless_muse_client import BlockedException, HaltedException

NAME_SET = {"PUBLISHED", "HALT_PUBLICATION_PENDING", "HALT_PENDING_UNWRITTEN"}


@pytest.fixture(autouse=True)
def lane(monkeypatch, tmp_path):
    """One Muse lane in this process, a clean halt state before and after, a scratch lease registry."""
    monkeypatch.setenv("MUSE_LEASES_FILE", str(tmp_path / "lane_leases.json"))
    send_halt._reset_memory()
    send_halt.set_lane_id("LANE_B4A")
    yield "LANE_B4A"
    send_halt.set_lane_id(None)
    send_halt._reset_memory()


def _info(account="acc_b4", batch="B1"):
    return send_halt.halt_info(BlockedException("BLOCKED: captcha"), account, batch)


def _afp_halt():
    from film_pipeline.production import halt as H
    return H.read_halt()


def _lock_is_free() -> bool:
    """True when neither halt-file lock (Muse writer lock, machine AFP lock) is held by anybody."""
    try:
        with send_halt.halt_file_lock(timeout_s=0.0):
            return True
    except send_halt.HaltLockTimeout:
        return False


def _recording_probe():
    calls = []

    def probe():
        calls.append({"lock_free": _lock_is_free(), "muse_halt_exists": send_halt.halt_path().is_file()})

    return calls, bb.add_call_probe(probe)


def _markers():
    pdir = send_halt.pending_dir()
    return sorted(p.name for p in pdir.glob("*.json")) if pdir.is_dir() else []


# ---- the single name set ----------------------------------------------------------------------------------------
def test_halt_publication_names_are_one_set():
    assert {send_halt.PUBLISHED, send_halt.HALT_PUBLICATION_PENDING, send_halt.HALT_PENDING_UNWRITTEN} == NAME_SET
    import film_pipeline.agentic.lane_intake as LI
    assert LI.HALT_PUBLICATION_PENDING == send_halt.HALT_PUBLICATION_PENDING
    assert LI.HALT_PENDING_UNWRITTEN == send_halt.HALT_PENDING_UNWRITTEN
    assert set(LI.HALT_NOT_PUBLISHED) | {send_halt.PUBLISHED} == NAME_SET


# ---- order: Muse publishes first, the bridge call comes after the lock release ----------------------------------------
def test_halt_order_muse_first():
    calls, remove = _recording_probe()
    try:
        assert send_halt.publish_halt(_info()) == "PUBLISHED"
        assert calls == [] and send_halt.broker_halt() is None  # nothing is sent to the broker inside the publication
        assert send_halt.halt_path().is_file() and _afp_halt() is None
        assert send_halt.finish_publication(window_s=2) == "PUBLISHED"
        assert calls == [{"lock_free": True, "muse_halt_exists": True}]  # file first, lock released, then the bridge
        assert send_halt.broker_halt() == "OK"
        afp = _afp_halt()
        assert afp is not None and "muse/acc_b4" in afp["reason"]  # the real broker set the AFP halt
        assert afp.get("source") == "lane:muse"
        assert send_halt.finish_publication(window_s=2) == "PUBLISHED" and len(calls) == 1  # idempotent
    finally:
        remove()


def test_the_bridge_is_never_called_from_standalone_muse():
    send_halt.set_lane_id(None)
    calls, remove = _recording_probe()
    try:
        assert send_halt.publish_halt(_info()) == "PUBLISHED"
        assert send_halt.finish_publication(window_s=1) == "PUBLISHED"
    finally:
        remove()
    assert calls == [] and send_halt.broker_halt() is None and _afp_halt() is None


# ---- broker unreachable: the halt file stays, the failure is recorded, exit 4 stays ------------------------------------
def test_halt_broker_unreachable(monkeypatch):
    monkeypatch.setattr(bb, "_CLI_MODULE", "no_such_broker_cli_b4")  # the child dies at import: no output, UNCERTAIN
    assert send_halt.publish_halt(_info()) == "PUBLISHED"
    assert send_halt.finish_publication(window_s=1) == "PUBLISHED"
    assert send_halt.broker_halt() == "BROKER_HALT_FAILED"
    assert send_halt.halt_path().is_file(), "the Muse halt must survive a failed broker call"
    assert _afp_halt() is None, "the bridge never reached the broker, so AFP intake must set the AFP halt (exit 4)"
    assert send_halt.send_stop() is not None or send_halt.halt_path().is_file()
    # a later attempt (still unreachable) is retried, not swallowed as done
    assert send_halt.notify_broker(timeout_s=5) == "BROKER_HALT_FAILED"
    monkeypatch.undo()
    assert send_halt.notify_broker(timeout_s=30) == "OK" and _afp_halt() is not None


def test_halt_broker_timeout_is_uncertain_and_never_raises(monkeypatch, tmp_path):
    monkeypatch.setattr(bb, "_CLI_MODULE", "film_pipeline.cli")
    monkeypatch.setattr(bb, "DEFAULT_TIMEOUT_S", 0.01)  # the child cannot even start in 10 ms: tree-killed, UNCERTAIN
    assert send_halt.publish_halt(_info()) == "PUBLISHED"
    assert send_halt.finish_publication(window_s=1) == "PUBLISHED"
    assert send_halt.broker_halt() == "BROKER_HALT_FAILED"


def test_a_probe_that_sees_a_muse_lock_is_a_defect_not_a_broker_failure():
    def probe():
        assert _lock_is_free(), "a Muse lock is held during the bridge call"

    remove = bb.add_call_probe(probe)
    try:
        assert send_halt.publish_halt(_info()) == "PUBLISHED"
        with send_halt.halt_file_lock(timeout_s=1.0):
            with pytest.raises(AssertionError):
                send_halt.notify_broker(timeout_s=5)
    finally:
        remove()


# ---- lock timeout: marker before any retry, no broker call until the locked publication succeeds ----------------------
def test_halt_lock_timeout_marker(monkeypatch):
    monkeypatch.setenv("MUSE_HALT_LOCK_TIMEOUT_S", "0.2")
    calls, remove = _recording_probe()
    try:
        with send_halt.halt_file_lock(timeout_s=5.0):  # another holder keeps the halt-file lock
            assert send_halt.publish_halt(_info()) == "HALT_PUBLICATION_PENDING"
            assert _markers() == [f"LANE_B4A-{send_halt.INCARNATION_ID}.json"]
            assert not send_halt.halt_path().exists()
            assert send_halt.send_stop()["signal"] == "MEMORY"
            assert send_halt.finish_publication(window_s=0.5) == "HALT_PUBLICATION_PENDING"  # window ends, still held
            assert calls == [] and send_halt.broker_halt() is None, "no broker call while publication is pending"
        marker = json.loads((send_halt.pending_dir() / _markers()[0]).read_text(encoding="utf-8"))
        assert marker["provider"] == "muse" and marker["account_id"] == "acc_b4"
        assert set(marker) <= {"provider", "account_id", "reason", "batch_id", "ts"}, "a marker carries no secrets"
        # the lock is free again: the retry publishes, releases, then tells the broker
        assert send_halt.finish_publication(window_s=5) == "PUBLISHED"
    finally:
        remove()
    assert calls == [{"lock_free": True, "muse_halt_exists": True}]
    assert send_halt.broker_halt() == "OK" and _afp_halt() is not None
    assert len(_markers()) == 1, "the pending marker stays until the Owner clears it with --include-pending"


def test_halt_pending_names_are_what_the_lane_reports(monkeypatch):
    monkeypatch.setenv("MUSE_HALT_LOCK_TIMEOUT_S", "0.2")
    with send_halt.halt_file_lock(timeout_s=5.0):
        send_halt.publish_halt(_info())
        res = {"status": "HALTED"}
        monkeypatch.setenv("MUSE_HALT_PENDING_WINDOW_S", "0.3")
        pool_runner._halt_publication(res)
    assert res["halt_publication"] in NAME_SET


# ---- lock held AND the marker dir unwritable: HALT_PENDING_UNWRITTEN, exit 4 ------------------------------------------
def test_halt_pending_unwritten(monkeypatch, capsys):
    monkeypatch.setenv("MUSE_HALT_LOCK_TIMEOUT_S", "0.2")
    monkeypatch.setenv("MUSE_HALT_PENDING_WINDOW_S", "0.5")
    send_halt.afp_state_dir().mkdir(parents=True, exist_ok=True)
    send_halt.pending_dir().write_text("a file where the marker dir should be", encoding="utf-8")  # cannot mkdir/write
    calls, remove = _recording_probe()

    def blocked_run(**kw):
        send_halt.publish_halt(_info())
        return {"status": "HALTED", "halted": _info()}

    engine = SimpleNamespace(lane=SimpleNamespace(lane_id="LANE_B4A"), run_videos=blocked_run)
    monkeypatch.setattr(pool_runner, "_build_engine", lambda args: engine)

    try:
        with send_halt.halt_file_lock(timeout_s=10.0):
            rc = pool_runner.main(["videos", str(Path(os.environ["AFP_STATE_DIR"]) / "proj"), "--max-rounds", "1"])
            assert send_halt.publication_status() == "HALT_PENDING_UNWRITTEN"
            assert send_halt.send_stop()["signal"] == "MEMORY", "the lane stays alive refusing every send"
    finally:
        remove()
    out = json.loads(capsys.readouterr().out)
    assert rc == 4 and out["halt_publication"] == "HALT_PENDING_UNWRITTEN" and out["broker_halt"] is None
    assert calls == [] and send_halt.broker_halt() is None
    assert not send_halt.halt_path().exists()


def test_a_marker_dir_that_is_a_file_is_not_a_written_marker():
    send_halt.afp_state_dir().mkdir(parents=True, exist_ok=True)
    send_halt.pending_dir().write_text("x", encoding="utf-8")
    assert send_halt._write_pending_marker(_info()) is False


def test_halt_pending_unwritten_recovers_when_the_marker_dir_heals(monkeypatch):
    monkeypatch.setenv("MUSE_HALT_LOCK_TIMEOUT_S", "0.1")
    send_halt.afp_state_dir().mkdir(parents=True, exist_ok=True)
    send_halt.pending_dir().write_text("x", encoding="utf-8")
    with send_halt.halt_file_lock(timeout_s=5.0):
        assert send_halt.publish_halt(_info()) == "HALT_PENDING_UNWRITTEN"
    send_halt.pending_dir().unlink()  # the dir becomes writable again; the lock is free: the retry publishes
    assert send_halt.finish_publication(window_s=5) == "PUBLISHED"
    assert send_halt.broker_halt() == "OK"


# ---- an unreadable halt_pending/ refuses the Muse gates --------------------------------------------------------------------
def test_halt_pending_unreadable():
    send_halt.afp_state_dir().mkdir(parents=True, exist_ok=True)
    send_halt.pending_dir().write_text("not a directory", encoding="utf-8")  # cannot be listed
    stop = send_halt.send_stop()
    assert stop is not None and stop["signal"] == "halt_pending" and stop["reason"] == "UNREADABLE"
    with pytest.raises(HaltedException):
        hmc.raise_if_halted("acc_any")  # the Muse lane gate


# ---- two lanes ---------------------------------------------------------------------------------------------------------------
def test_halt_two_lanes():
    """Lane A and lane B both see a block: one halt file (the first incident stays), two markers when the lock is
    contended, and each lane tells the broker once; the AFP halt keeps the first incident too."""
    assert send_halt.publish_halt(_info("acc_a", "BA")) == "PUBLISHED"
    assert send_halt.finish_publication(window_s=2) == "PUBLISHED"
    first = json.loads(send_halt.halt_path().read_text(encoding="utf-8"))
    send_halt._reset_memory()  # lane B is another process
    send_halt.set_lane_id("LANE_B4B")
    assert send_halt.publish_halt(_info("acc_b", "BB")) == "PUBLISHED"
    assert send_halt.finish_publication(window_s=2) == "PUBLISHED"
    again = json.loads(send_halt.halt_path().read_text(encoding="utf-8"))
    assert again["account_id"] == first["account_id"] == "acc_a", "the first incident stays the record"
    assert send_halt.broker_halt() == "OK"
    afp = _afp_halt()
    assert afp is not None and "acc_a" in afp["reason"]
    assert any("acc_b" in e.get("reason", "") for e in afp.get("events", [])), "the second warning is appended"


def test_halt_two_lanes_contended_lock_two_markers(monkeypatch):
    monkeypatch.setenv("MUSE_HALT_LOCK_TIMEOUT_S", "0.1")
    with send_halt.halt_file_lock(timeout_s=5.0):
        assert send_halt.publish_halt(_info("acc_a", "BA")) == "HALT_PUBLICATION_PENDING"
        send_halt._reset_memory()
        send_halt.set_lane_id("LANE_B4B")
        assert send_halt.publish_halt(_info("acc_b", "BB")) == "HALT_PUBLICATION_PENDING"
    assert _markers() == sorted([f"LANE_B4A-{send_halt.INCARNATION_ID}.json", f"LANE_B4B-{send_halt.INCARNATION_ID}.json"])


# ---- the two halts together ---------------------------------------------------------------------------------------------------
def test_block_sets_both_halts(monkeypatch, capsys):
    """A Muse block through the real `pool_runner.main`: exit 4, `muse_halt.json` published AND the AFP halt set."""
    def blocked_run(**kw):
        send_halt.publish_halt(_info())
        return {"status": "HALTED", "halted": _info()}

    engine = SimpleNamespace(lane=SimpleNamespace(lane_id="LANE_B4A"), run_videos=blocked_run)
    monkeypatch.setattr(pool_runner, "_build_engine", lambda args: engine)
    rc = pool_runner.main(["videos", str(Path(os.environ["AFP_STATE_DIR"]) / "proj"), "--max-rounds", "1"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 4 and out["halt_publication"] == "PUBLISHED" and out["broker_halt"] == "OK"
    assert send_halt.halt_path().is_file()
    assert _afp_halt() is not None and send_halt.broker_halt() == "OK"
    assert send_halt.send_stop() is not None  # every Muse gate refuses until the Owner clears BOTH halts


# ---- the halt-file lock is the machine-wide one -------------------------------------------------------------------------------
def test_the_muse_halt_lock_includes_the_afp_lock_and_the_muse_writer_lock():
    from film_pipeline.production import halt as H
    assert send_halt.afp_halt_lock_path() == H.halt_lock_path()
    assert send_halt.halt_lock_path().name == "muse_halt.json.lock"  # the M3 migration freezes the Muse writer on it
    held = threading.Event()
    done = threading.Event()

    def hold_afp():
        with H._halt_file_lock(5.0):
            held.set()
            done.wait(10)

    t = threading.Thread(target=hold_afp)
    t.start()
    try:
        assert held.wait(10)
        with pytest.raises(send_halt.HaltLockTimeout):  # a broker check holding the AFP lock stops Muse's publication
            with send_halt.halt_file_lock(timeout_s=0.3):
                pass
    finally:
        done.set()
        t.join(10)
    assert _lock_is_free()
