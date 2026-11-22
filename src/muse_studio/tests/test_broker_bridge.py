"""Round B step A1: `core/broker_bridge.py` against a FAKE broker CLI.

The fake is a scratch module in a pytest tmp dir, put on `PYTHONPATH` and selected by repointing the bridge's `-m`
target. No real broker, no account, no send. The fake records what it received (argv, environment, stdin) in a dump
file so the token-never-leaks assertions look at the child's own view.
"""
import json
import logging
import os
import sys
import time
from pathlib import Path

import pytest

from muse_studio.core import broker_bridge as bb
from muse_studio.core.account_manager import AccountManager
from muse_studio.core.lane_leases import _os_file_lock
from muse_studio.core.send_halt import halt_file_lock

_FAKE_MODULE = "fake_" + "broker_cli"  # built at runtime; the package under test is never named here

_FAKE_SOURCE = r'''
import json, os, subprocess, sys, time

mode = os.environ["FAKE_MODE"]
raw_in = sys.stdin.readline()
with open(os.environ["FAKE_DUMP"], "w", encoding="utf-8") as fh:
    json.dump({"argv": sys.argv[1:], "env": dict(os.environ), "stdin": raw_in}, fh)


def emit(obj, code, indent=2):
    print(json.dumps(obj, indent=indent))
    sys.exit(code)


def token():
    try:
        return json.loads(raw_in)["lease_token"]
    except Exception:
        return ""


OK = {"ok": True, "code": "OK", "reason": ""}
if mode == "ok":
    emit({**OK, "phase": "SUBMITTING", "children": []}, 0)
elif mode == "ok_compact":
    emit(OK, 0, indent=None)
elif mode == "not_sent":
    emit({"ok": False, "code": "NOT_SENT_PROVEN", "reason": "halted", "cause": "PRODUCTION_HALT",
          "possibly_sent": False}, 1)
elif mode == "nsp_possibly_sent":
    emit({"ok": False, "code": "NOT_SENT_PROVEN", "reason": "x", "possibly_sent": True}, 1)
elif mode == "nsp_no_flag":
    emit({"ok": False, "code": "NOT_SENT_PROVEN", "reason": "x"}, 1)
elif mode == "refused":
    emit({"ok": False, "code": "ALREADY_SUBMITTING", "reason": "lost reply", "possibly_sent": True}, 1)
elif mode == "refused_echo_token":
    emit({"ok": False, "code": "LEASE_LOST", "reason": "bad token " + token(), "possibly_sent": True,
          "extra": {"t": token()}}, 1)
elif mode == "lane_refused":
    emit({"ok": False, "code": "TAKE_IDENTITY_EXISTS", "reason": "exists"}, 3)
elif mode == "lane_unknown_refusal":
    emit({"ok": False, "code": "LEASE_LOST", "reason": "not a lane code"}, 3)
elif mode == "lost_reply":
    sys.exit(0)
elif mode == "crash":
    sys.exit(139)
elif mode == "garbage":
    print("hello, not json")
    sys.exit(0)
elif mode == "two_objects":
    print(json.dumps(OK) + "\n" + json.dumps(OK))
    sys.exit(0)
elif mode == "array":
    print("[1, 2]")
    sys.exit(0)
elif mode == "non_utf8":
    sys.stdout.buffer.write(b"\xff\xfe\x00")
    sys.exit(0)
elif mode == "unknown_code":
    emit({"ok": False, "code": "WEIRD_NEW_CODE", "reason": "?"}, 1)
elif mode == "exit_mismatch":
    emit(OK, 1)
elif mode == "ok_code_mismatch":
    emit({"ok": False, "code": "OK", "reason": ""}, 0)
elif mode == "broker_error":
    emit({"ok": False, "code": "ERROR", "reason": "boom"}, 3)
elif mode == "timeout":
    beat = (
        "import sys, time\n"
        "while True:\n"
        "    open(sys.argv[1], 'w').write(repr(time.time()))\n"
        "    time.sleep(0.1)\n"
    )
    subprocess.Popen([sys.executable, "-c", beat, os.environ["FAKE_BEAT"]])
    time.sleep(120)
else:
    emit({"ok": False, "code": "USAGE", "reason": "fake: unknown mode"}, 2)
'''

TOKEN = "tok-" + "9f3c1d7ab2e84c05b6a1d2c3e4f50789"
LEASE = "lease-1"


class Fake:
    def __init__(self, tmp: Path):
        self.dump = tmp / "dump.json"
        self.beat = tmp / "beat.txt"

    def seen(self) -> dict:
        return json.loads(self.dump.read_text(encoding="utf-8"))


@pytest.fixture
def fake(tmp_path, monkeypatch) -> Fake:
    pkg = tmp_path / "fakecli"
    pkg.mkdir()
    (pkg / f"{_FAKE_MODULE}.py").write_text(_FAKE_SOURCE, encoding="utf-8")
    f = Fake(tmp_path)
    monkeypatch.setenv("PYTHONPATH", str(pkg) + os.pathsep + os.environ.get("PYTHONPATH", ""))
    monkeypatch.setenv("FAKE_DUMP", str(f.dump))
    monkeypatch.setenv("FAKE_BEAT", str(f.beat))
    monkeypatch.setattr(bb, "_CLI_MODULE", _FAKE_MODULE)
    return f


def _check(timeout_s=30.0):
    return bb.check(lease_key=LEASE, lease_token=TOKEN, child_keys=["c1", "c2"], epoch=3, incarnation="inc-1",
                    timeout_s=timeout_s)


def _mode(monkeypatch, mode: str) -> None:
    monkeypatch.setenv("FAKE_MODE", mode)


# ------------------------------------------------------------------------------------------------ outcomes


def test_ok(fake, monkeypatch):
    _mode(monkeypatch, "ok")
    r = _check()
    assert r.outcome is bb.Outcome.OK and r.ok and r.code == "OK"
    assert r.data["phase"] == "SUBMITTING"
    assert not r.possibly_sent


def test_ok_compact_single_line(fake, monkeypatch):
    _mode(monkeypatch, "ok_compact")
    assert _check().ok


def test_not_sent_proven_only_from_check(fake, monkeypatch):
    _mode(monkeypatch, "not_sent")
    r = _check()
    assert r.outcome is bb.Outcome.NOT_SENT_PROVEN and r.not_sent_proven
    assert r.code == "NOT_SENT_PROVEN" and r.data["cause"] == "PRODUCTION_HALT"
    # the same answer to a mark() is not a proof: it is UNCERTAIN (never NOT_SENT)
    m = bb.mark(lease_key=LEASE, lease_token=TOKEN, child_key="c1", state="AMBIGUOUS", timeout_s=30)
    assert m.outcome is bb.Outcome.UNCERTAIN and m.reason == "unexpected_not_sent_proven"
    assert not m.not_sent_proven


@pytest.mark.parametrize("mode", ["nsp_possibly_sent", "nsp_no_flag"])
def test_not_sent_proven_needs_possibly_sent_false(fake, monkeypatch, mode):
    _mode(monkeypatch, mode)
    r = _check()
    assert r.outcome is bb.Outcome.UNCERTAIN and not r.not_sent_proven
    assert r.reason == "unexpected_not_sent_proven"


def test_refused_carries_the_code_and_is_possibly_sent(fake, monkeypatch):
    _mode(monkeypatch, "refused")
    r = _check()
    assert r.outcome is bb.Outcome.REFUSED and r.code == "ALREADY_SUBMITTING"
    assert r.possibly_sent and not r.ok and not r.not_sent_proven


@pytest.mark.parametrize("mode, reason", [
    ("lost_reply", "empty_stdout"),
    ("crash", "empty_stdout"),
    ("garbage", "not_json"),
    ("two_objects", "not_exactly_one_json_object"),
    ("array", "json_not_an_object"),
    ("non_utf8", "stdout_not_utf8"),
    ("unknown_code", "unknown_code"),
    ("exit_mismatch", "exit_code_mismatch"),
    ("ok_code_mismatch", "ok_code_mismatch"),
    ("broker_error", "broker_error"),
])
def test_anything_odd_is_uncertain_never_not_sent(fake, monkeypatch, mode, reason):
    _mode(monkeypatch, mode)
    r = _check()
    assert r.outcome is bb.Outcome.UNCERTAIN, (mode, r)
    assert r.reason == reason
    assert r.possibly_sent and not r.ok and not r.not_sent_proven


def test_oserror_on_spawn_is_uncertain(fake, monkeypatch):
    def boom(*a, **k):
        raise FileNotFoundError("no interpreter")

    monkeypatch.setattr(bb.subprocess, "Popen", boom)
    r = _check()
    assert r.outcome is bb.Outcome.UNCERTAIN and r.reason == "spawn_failed"
    assert TOKEN not in repr(r)


def test_timeout_kills_the_whole_tree_and_is_uncertain(fake, monkeypatch):
    _mode(monkeypatch, "timeout")
    t0 = time.monotonic()
    r = _check(timeout_s=4.0)
    assert time.monotonic() - t0 < 30
    assert r.outcome is bb.Outcome.UNCERTAIN and r.reason == "timeout"
    assert fake.beat.exists(), "the grandchild never started: the tree-kill check would prove nothing"
    time.sleep(1.0)  # let any survivor write again, then compare two reads
    first = fake.beat.read_text()
    time.sleep(0.6)
    assert fake.beat.read_text() == first, "the grandchild survived the timeout"


# ------------------------------------------------------------------------------------------------ verbs


def test_check_argv_and_stdin(fake, monkeypatch):
    _mode(monkeypatch, "ok")
    _check()
    seen = fake.seen()
    assert seen["argv"] == ["broker", "check", "--token-stdin", "--lease-key", LEASE, "--child", "c1", "--child", "c2",
                            "--epoch", "3", "--incarnation", "inc-1"]
    assert json.loads(seen["stdin"]) == {"lease_token": TOKEN}


def test_mark_argv(fake, monkeypatch):
    _mode(monkeypatch, "ok")
    r = bb.mark(lease_key=LEASE, lease_token=TOKEN, child_key="c1", state="not_sent", epoch=3, incarnation="inc-1",
                reason="ENTER_NOT_ISSUED: closed", timeout_s=30)
    assert r.ok
    assert fake.seen()["argv"] == ["broker", "mark", "--token-stdin", "--lease-key", LEASE, "--child", "c1", "--state",
                                   "NOT_SENT", "--spent", "0.0", "--epoch", "3", "--incarnation", "inc-1", "--reason",
                                   "ENTER_NOT_ISSUED: closed"]


def test_mark_refuses_submitting_and_check_needs_children():
    with pytest.raises(ValueError):
        bb.mark(lease_key=LEASE, lease_token=TOKEN, child_key="c1", state="SUBMITTING")
    with pytest.raises(ValueError):
        bb.check(lease_key=LEASE, lease_token=TOKEN, child_keys=[], epoch=1, incarnation="i")
    with pytest.raises(ValueError) as err:
        bb.check(lease_key=LEASE, lease_token="  ", child_keys=["c"], epoch=1, incarnation="i")
    assert TOKEN not in str(err.value)


def test_halt_has_no_token_and_no_stdin_payload(fake, monkeypatch):
    _mode(monkeypatch, "ok")
    r = bb.halt(provider="muse", account_id="acct-1", reason="captcha seen", kind="CAPTCHA", timeout_s=30)
    assert r.ok
    seen = fake.seen()
    assert seen["argv"] == ["broker", "halt", "--provider", "muse", "--account", "acct-1", "--reason", "captcha seen",
                            "--kind", "CAPTCHA"]
    assert "--token-stdin" not in seen["argv"] and seen["stdin"] == ""


def test_record_attempt_ok_and_refused(fake, monkeypatch):
    payload = {"job": "j1", "children": [{"child_key": "c1"}]}
    _mode(monkeypatch, "ok")
    assert bb.record_attempt(payload, timeout_s=30).ok
    seen = fake.seen()
    assert seen["argv"] == ["lane", "record-attempt"] and json.loads(seen["stdin"]) == payload
    _mode(monkeypatch, "lane_refused")
    r = bb.record_attempt(payload, timeout_s=30)
    assert r.outcome is bb.Outcome.REFUSED and r.code == "TAKE_IDENTITY_EXISTS" and r.possibly_sent
    _mode(monkeypatch, "lane_unknown_refusal")  # a broker code is not a lane code
    assert bb.record_attempt(payload, timeout_s=30).outcome is bb.Outcome.UNCERTAIN
    _mode(monkeypatch, "timeout")
    r = bb.record_attempt(payload, timeout_s=3.0)
    assert r.outcome is bb.Outcome.UNCERTAIN and r.reason == "timeout"


# ------------------------------------------------------------------------------------------------ the token


def test_bridge_token_and_locks_token_never_leaks(fake, monkeypatch, caplog):
    """The token reaches the child on stdin only: not in argv, not in the child's environment, not in any log line, not
    in a result or its data, even when the child echoes it back."""
    assert TOKEN not in os.environ.get("PYTHONPATH", "")
    with caplog.at_level(logging.DEBUG):
        for mode in ("ok", "refused_echo_token", "garbage", "timeout"):
            _mode(monkeypatch, mode)
            r = _check(timeout_s=3.0 if mode == "timeout" else 30.0)
            seen = fake.seen()
            assert TOKEN not in json.dumps(seen["argv"]), mode
            assert not any(TOKEN in v for v in seen["env"].values()), mode
            assert not any(TOKEN in k for k in seen["env"]), mode
            assert json.loads(seen["stdin"]) == {"lease_token": TOKEN}, mode
            assert TOKEN not in repr(r) and TOKEN not in json.dumps(dict(r.data), default=str), mode
    assert TOKEN not in caplog.text
    # the echoed token came back scrubbed
    _mode(monkeypatch, "refused_echo_token")
    r = _check()
    assert r.outcome is bb.Outcome.REFUSED and r.code == "LEASE_LOST"
    assert "[redacted]" in r.reason and r.data["extra"]["t"] == "[redacted]"


# ------------------------------------------------------------------------------------------------ locks


def _muse_locks_free(tmp_path: Path):
    """Probe: every Muse OS lock that can be taken from this process is free (non-blocking try, timeout 0)."""
    monkey_env = os.environ
    leases_lock = Path(monkey_env["MUSE_LEASES_FILE"] + ".lock")
    accounts = AccountManager(Path(monkey_env["MUSE_DATA_DIR"]) / "accounts.json",
                              Path(monkey_env["MUSE_DATA_DIR"]) / "profiles")

    def probe() -> None:
        with halt_file_lock(timeout_s=0.0):
            pass
        with _os_file_lock(leases_lock, timeout_s=0.0):
            pass
        with accounts._os_lock():
            pass

    return probe


def test_bridge_token_and_locks_no_muse_lock_held_during_a_call(fake, monkeypatch, tmp_path):
    _mode(monkeypatch, "ok")
    monkeypatch.setenv("MUSE_ACCOUNTS_LOCK_TIMEOUT_S", "0")
    probe = _muse_locks_free(tmp_path)
    remove = bb.add_call_probe(probe)
    try:
        assert _check().ok  # nothing held: the probe passes and the call runs
        # negative controls: the probe really sees each lock when it is held, so a held lock fails the call
        holders = [
            halt_file_lock(timeout_s=1.0),
            _os_file_lock(Path(os.environ["MUSE_LEASES_FILE"] + ".lock"), timeout_s=1.0),
            AccountManager(Path(os.environ["MUSE_DATA_DIR"]) / "accounts.json",
                           Path(os.environ["MUSE_DATA_DIR"]) / "profiles")._os_lock(),
        ]
        for holder in holders:
            fake.dump.unlink(missing_ok=True)
            with holder:
                with pytest.raises(Exception):
                    _check()
            assert not fake.dump.exists(), "the child was spawned while a Muse lock was held"
    finally:
        remove()
    assert _check().ok  # probe removed, locks released


def test_probe_registry_is_clean_after_removal():
    assert bb._PROBES == []
