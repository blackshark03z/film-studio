"""Round B step B5 (wiring): the allocator claim guards `lane open` and `pool_runner` (contract section 11, single mode).

In-process, scratch AFP_STATE_DIR / MUSE_DATA_DIR / MUSE_HALT_FILE under tmp_path; no browser, no network, no real
account. "Nothing written" is checked on the lease registry, lane.json and the state dir. The engine builder and the
lane token reader are replaced by tripwires, so a guard that lets a run through is visible without starting anything.
"""
import hashlib
import json
import os
from pathlib import Path

import pytest

from muse_studio import lane, pool_runner
from muse_studio.core import allocator_claim as ac


class _Reached(BaseException):  # BaseException: lane.main swallows plain Exceptions
    """Raised by a tripwire: the guard let the run past the claim check."""


@pytest.fixture()
def env(tmp_path, monkeypatch):
    state = tmp_path / "afp-state"
    state.mkdir()
    data = tmp_path / "muse-data"
    data.mkdir()
    monkeypatch.setenv("AFP_STATE_DIR", str(state))
    monkeypatch.setenv("MUSE_DATA_DIR", str(data))
    monkeypatch.setenv("MUSE_HALT_FILE", str(tmp_path / "muse_halt.json"))
    monkeypatch.delenv("AFP_HALT_FILE", raising=False)
    monkeypatch.delenv("MUSE_LEASES_FILE", raising=False)

    def tripwire(*_a, **_k):
        raise _Reached()

    monkeypatch.setattr(pool_runner, "_build_engine", tripwire)
    monkeypatch.setattr(pool_runner.lane_producer, "read_token_stdin", tripwire)
    monkeypatch.setattr(lane, "_registry", tripwire)
    return {"state": state, "data": data, "project": tmp_path / "proj", "leases": tmp_path / "leases.json",
            "tmp": tmp_path}


def _claim(env, body):
    (env["state"] / "allocator_owner.json").write_bytes(body if isinstance(body, bytes) else json.dumps(body).encode())


def _snapshot(env):
    """Every file under the scratch roots with its content hash: any write, create or touch changes it."""
    snap = {}
    for root in (env["state"], env["data"], env["project"], env["leases"]):
        paths = [root] if root.is_file() else sorted(root.rglob("*")) if root.is_dir() else []
        for p in paths:
            snap[str(p)] = hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else "dir"
    return snap


def _open_argv(env, *extra):
    env["project"].mkdir(exist_ok=True)
    return ["open", "--lane", "L1", "--project", str(env["project"]), "-n", "1", "--leases-file", str(env["leases"]),
            *extra]


def _pool(*argv):
    return pool_runner.main(["videos", "proj_dir", "--max-rounds", "1", *argv])


def _lane_mode(*extra):
    return _pool("--batch-request", "br.json", "--film-project", "film", "--account", "acc_1", *extra)


def _lane_out(capsys):
    return json.loads(capsys.readouterr().out)


def test_alloc_is_broker(env, capsys):
    _claim(env, {"owner": "afp-broker", "claim_epoch": 1})
    before = _snapshot(env)
    # lane open: refused with the contract code, before any write (no lane.json, no lease registry)
    assert lane.main(_open_argv(env)) == 1
    out = _lane_out(capsys)
    assert out["error"] == "ALLOCATOR_IS_BROKER"
    assert not (env["project"] / "lane.json").exists() and not env["leases"].exists()
    # standalone real-send pool_runner: refused before the engine (and so any browser) is built
    for sub in ("videos", "keyframes"):
        assert pool_runner.main([sub, "proj_dir"]) == 1
        refused = _lane_out(capsys)
        assert refused["status"] == "REFUSED" and refused["code"] == "ALLOCATOR_IS_BROKER"
    assert pool_runner.main(["capacity", "--verify-unchecked"]) == 1
    assert _lane_out(capsys)["code"] == "ALLOCATOR_IS_BROKER"
    # --simulate is never refused: both entry points get past the guard
    with pytest.raises(_Reached):
        _pool("--simulate")
    with pytest.raises(_Reached):
        lane.main(_open_argv(env, "--simulate"))
    # lane mode with the claim naming afp-broker is allowed past the guard (the token read is the next step)
    with pytest.raises(_Reached):
        _lane_mode()
    assert _snapshot(env) == before


@pytest.mark.parametrize("body", [b"", b"{not json", b"[]", b'{"owner": 5}', b'{"owner": "muse-standalone"}'])
def test_alloc_unknown(env, capsys, body):
    _claim(env, body)
    before = _snapshot(env)
    assert lane.main(_open_argv(env)) == 1
    assert _lane_out(capsys)["error"] == "ALLOCATOR_UNKNOWN"
    assert not (env["project"] / "lane.json").exists() and not env["leases"].exists()
    assert _pool() == 1
    out = _lane_out(capsys)
    assert out["status"] == "REFUSED" and out["code"] == "ALLOCATOR_UNKNOWN"
    # lane mode refuses too, before the token is read
    assert _lane_mode() == 1
    assert _lane_out(capsys)["code"] == "ALLOCATOR_UNKNOWN"
    # --simulate is never refused
    with pytest.raises(_Reached):
        _pool("--simulate")
    assert _snapshot(env) == before


def test_alloc_unknown_when_claim_is_a_directory(env, capsys):
    (env["state"] / "allocator_owner.json").mkdir()
    assert _pool() == 1
    assert _lane_out(capsys)["code"] == "ALLOCATOR_UNKNOWN"


def test_alloc_absent(env, capsys):
    before = _snapshot(env)
    # no claim: standalone runs as today (lane open and pool_runner both pass the guard and reach the tripwire)
    with pytest.raises(_Reached):
        lane.main(_open_argv(env))
    with pytest.raises(_Reached):
        _pool()
    with pytest.raises(_Reached):
        pool_runner.main(["capacity"])
    with pytest.raises(_Reached):
        _pool("--simulate")
    # lane mode REQUIRES the claim: absent -> refused before the token is read or the engine is built
    assert _lane_mode() == 1
    out = _lane_out(capsys)
    assert out["status"] == "REFUSED" and out["code"] == "ALLOCATOR_UNKNOWN"
    assert "does not exist" in out["reason"]
    # the guard created nothing, not even the claim file
    assert not (env["state"] / "allocator_owner.json").exists()
    assert _snapshot(env) == before


def test_alloc_never_written(env, capsys):
    states = [None, {"owner": "afp-broker", "claim_epoch": 2}, b"{garbage", b"", {"owner": "x"}]
    claim = env["state"] / "allocator_owner.json"
    for body in states:
        if claim.exists():
            claim.unlink()
        if body is not None:
            _claim(env, body)
        existed = claim.exists()
        raw = claim.read_bytes() if existed else None
        mtime = claim.stat().st_mtime_ns if existed else None
        before = _snapshot(env)
        lane.main(_open_argv(env)) if body is not None else None
        for argv in (["videos", "p"], ["videos", "p", "--simulate"]):
            try:
                pool_runner.main(argv)
            except _Reached:
                pass
        try:
            _lane_mode()
        except _Reached:
            pass
        capsys.readouterr()
        assert claim.exists() is existed
        if existed:
            assert claim.read_bytes() == raw and claim.stat().st_mtime_ns == mtime
        assert _snapshot(env) == before
        assert sorted(os.listdir(env["state"])) == sorted(["allocator_owner.json"] if existed else [])


def test_allocator_claim_module_only_reads():
    """Muse never writes allocator_owner.json: the module opens it read-only and has no write/replace/unlink call."""
    src = Path(ac.__file__).read_text(encoding="utf-8")
    assert 'open(path, "rb")' in src
    for banned in ("write_text", "write_bytes", "os.replace", "os.rename", "unlink", "os.remove", '"w"', '"a"', '"x"'):
        assert banned not in src, banned
