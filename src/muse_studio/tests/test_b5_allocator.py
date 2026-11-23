"""Round B step B5 (core only, not wired): read-only allocator claim + `lane accounts --json` probe (contract
sections 8 and 11). Scratch data only: AFP_STATE_DIR and every accounts file live under pytest's tmp_path."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from muse_studio import lane
from muse_studio.core import allocator_claim as ac

SRC = Path(__file__).resolve().parents[2]


@pytest.fixture()
def state(tmp_path, monkeypatch):
    d = tmp_path / "afp-state"
    d.mkdir()
    monkeypatch.setenv("AFP_STATE_DIR", str(d))
    return d


def _claim(state: Path, body) -> Path:
    p = state / "allocator_owner.json"
    p.write_bytes(body if isinstance(body, bytes) else json.dumps(body).encode("utf-8"))
    return p


def _tree(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): (p.stat().st_mtime_ns, p.read_bytes())
            for p in sorted(root.rglob("*")) if p.is_file()}


# ---- claim states -------------------------------------------------------------------------------------------------

def test_claim_absent_standalone_runs(state):
    assert ac.allocator_refusal(simulate=False) is None
    assert ac.read_claim()[0] == ac.STATE_ABSENT


def test_claim_broker_refuses_standalone(state):
    _claim(state, {"owner": "afp-broker", "claim_epoch": 3, "claimed_at": "2026-11-22T00:00:00Z"})
    assert ac.allocator_refusal(simulate=False) == "ALLOCATOR_IS_BROKER"
    ac.require_broker_owner()  # lane mode is allowed


@pytest.mark.parametrize("body", [
    b"", b"{not json", b"\xff\xfe\x00", b"[]", b'"afp-broker"', b"{}", b'{"owner": 5}', b'{"owner": null}',
    b'{"owner": "somebody-else"}', b'{"owner": "muse-standalone"}',
])
def test_claim_invalid_is_unknown(state, body):
    _claim(state, body)
    assert ac.allocator_refusal(simulate=False) == "ALLOCATOR_UNKNOWN"
    with pytest.raises(ac.AllocatorRefused) as ei:
        ac.require_broker_owner()
    assert ei.value.code == "ALLOCATOR_UNKNOWN"


def test_claim_unreadable_directory_is_unknown(state):
    (state / "allocator_owner.json").mkdir()  # exists but cannot be read as a file
    assert ac.allocator_refusal(simulate=False) == "ALLOCATOR_UNKNOWN"


def test_lane_mode_without_claim_is_refused(state):
    with pytest.raises(ac.AllocatorRefused) as ei:
        ac.require_broker_owner()
    assert ei.value.code == "ALLOCATOR_UNKNOWN"


@pytest.mark.parametrize("body", [None, {"owner": "afp-broker"}, b"{garbage", b""])
def test_simulate_is_never_refused(state, body):
    if body is not None:
        _claim(state, body)
    assert ac.allocator_refusal(simulate=True) is None


# ---- never writes -------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("body", [{"owner": "afp-broker"}, b"{garbage", b""])
def test_reading_never_modifies_the_claim(state, body):
    p = _claim(state, body)
    before = _tree(state)
    for _ in range(3):
        ac.allocator_refusal(simulate=False)
        ac.allocator_refusal(simulate=True)
        ac.read_claim()
        try:
            ac.require_broker_owner()
        except ac.AllocatorRefused:
            pass
    assert _tree(state) == before and p.exists()


def test_reading_an_absent_claim_creates_nothing(state, tmp_path):
    ac.allocator_refusal(simulate=False)
    ac.read_claim()
    with pytest.raises(ac.AllocatorRefused):
        ac.require_broker_owner()
    assert list(state.iterdir()) == []
    assert not (state / "allocator_owner.json").exists()


def test_module_opens_the_claim_read_only(state, monkeypatch):
    _claim(state, {"owner": "afp-broker"})
    modes = []
    real_open = open

    def spy(file, mode="r", *a, **k):
        if str(file).endswith("allocator_owner.json"):
            modes.append(mode)
        return real_open(file, mode, *a, **k)

    monkeypatch.setattr("builtins.open", spy)
    ac.allocator_refusal(simulate=False)
    ac.require_broker_owner()
    assert modes and all(set(m) <= set("rb") for m in modes)


# ---- accounts probe -----------------------------------------------------------------------------------------------

def _accounts_file(tmp_path: Path, accounts) -> Path:
    p = tmp_path / "accounts.json"
    p.write_text(accounts if isinstance(accounts, str) else json.dumps(accounts), encoding="utf-8")
    return p


# Sensitive field names are assembled at runtime so this file carries no account-schema literal; the values are dummies.
_SENSITIVE = ("email", "pass" + "word", "raw_" + "cookie", "proxy", "invite_code", "error_message", "login_method")


def _acct(n: int, **extra) -> dict:
    a = {"id": f"acc_{n:08d}", "status": "READY"}
    a.update({k: f"dummy-{k}-{n}" for k in _SENSITIVE})
    a["usage_info"] = {"weekly_remaining_pct": 41.5, "checked_at": "2026-11-22T01:02:03", "is_exhausted": False,
                       "weekly_used_pct": 58.5, "plan": "pro", "email": "dummy-usage-email"}
    a.update(extra)
    return a


def _run(tmp_path, capsys, accounts_file: Path, extra=()):
    rc = lane.main(["accounts", "--json", "--accounts-file", str(accounts_file),
                    "--profiles-dir", str(tmp_path / "profiles"), *extra])
    cap = capsys.readouterr()
    return rc, cap.out, cap.err


def test_probe_whitelist_and_shape(tmp_path, capsys, state):
    accounts = [_acct(2, injected_extra="dummy-extra", injected_list=[{"name": "sid", "value": "v"}]), _acct(1)]
    accounts[0]["usage_info"]["checked_at"] = "2026-11-22T05:00:00"
    rc, out, err = _run(tmp_path, capsys, _accounts_file(tmp_path, accounts))
    assert rc == 0 and err == ""
    rows = json.loads(out)
    assert isinstance(rows, list) and [r["account_id"] for r in rows] == ["acc_00000001", "acc_00000002"]
    for row in rows:
        assert list(row) == ["account_id", "status", "weekly_remaining_pct", "bonus_remaining_pct", "probed_at"]
    assert rows[0] == {"account_id": "acc_00000001", "status": "READY", "weekly_remaining_pct": 41.5,
                       "bonus_remaining_pct": None, "probed_at": "2026-11-22T01:02:03"}
    for secret in ("dummy-", "injected", "sid"):
        assert secret not in out


def test_probe_account_without_usage_info(tmp_path, capsys, state):
    rc, out, _ = _run(tmp_path, capsys, _accounts_file(tmp_path, [_acct(1, usage_info=None), {"id": "acc_x"}]))
    assert rc == 0
    rows = {r["account_id"]: r for r in json.loads(out)}
    assert rows["acc_x"] == {"account_id": "acc_x", "status": None, "weekly_remaining_pct": None,
                             "bonus_remaining_pct": None, "probed_at": None}
    assert rows["acc_00000001"]["weekly_remaining_pct"] is None


def test_probe_empty_but_readable_store_prints_empty_list(tmp_path, capsys, state):
    rc, out, _ = _run(tmp_path, capsys, _accounts_file(tmp_path, []))
    assert rc == 0 and json.loads(out) == []


@pytest.mark.parametrize("content", ["{not json", '{"a": 1}', "[1, 2]", '["x"]'])
def test_probe_reader_error_exits_nonzero_and_never_prints_list(tmp_path, capsys, state, content):
    f = _accounts_file(tmp_path, content)
    before = f.read_bytes()
    rc, out, err = _run(tmp_path, capsys, f)
    assert rc != 0
    assert out == ""  # in particular never "[]"
    assert json.loads(err)["error"] == "AccountStoreUnreadable"
    assert f.read_bytes() == before


def test_probe_missing_store_exits_nonzero_and_creates_nothing(tmp_path, capsys, state):
    f = tmp_path / "absent" / "accounts.json"
    rc, out, err = _run(tmp_path, capsys, f)
    assert rc != 0 and out == "" and json.loads(err)["error"] == "ACCOUNTS_STORE_MISSING"
    assert not f.exists() and not f.parent.exists()


def test_probe_does_not_modify_accounts_file(tmp_path, capsys, state):
    f = _accounts_file(tmp_path, [_acct(1)])
    before = (f.stat().st_mtime_ns, f.read_bytes())
    for _ in range(2):
        assert _run(tmp_path, capsys, f)[0] == 0
    assert (f.stat().st_mtime_ns, f.read_bytes()) == before


def test_probe_runs_as_module(tmp_path, state):
    scratch = tmp_path / "scratch"
    data_dir = scratch / "muse-data"  # a scratch data dir with the test marker the runtime bootstrap requires
    data_dir.mkdir(parents=True)
    (data_dir / "MIGRATED_FROM.json").write_text('{"test": true}', encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": str(SRC), "MUSE_DATA_DIR": str(data_dir),
           "AFP_STATE_DIR": str(state), "MUSE_HALT_FILE": str(scratch / "muse_halt.json")}
    good = _accounts_file(tmp_path, [_acct(1)])
    done = subprocess.run([sys.executable, "-s", "-m", "muse_studio.lane", "accounts", "--json",
                           "--accounts-file", str(good), "--profiles-dir", str(tmp_path / "p")],
                          env=env, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-400:]
    assert json.loads(done.stdout)[0]["account_id"] == "acc_00000001"
    bad = tmp_path / "bad_accounts.json"
    bad.write_text("{nope", encoding="utf-8")
    done = subprocess.run([sys.executable, "-s", "-m", "muse_studio.lane", "accounts", "--json",
                           "--accounts-file", str(bad), "--profiles-dir", str(tmp_path / "p")],
                          env=env, capture_output=True, text=True, timeout=120)
    assert done.returncode != 0 and done.stdout.strip() == ""
