"""STUDIO_LANE_MODE=1 (runtime lane mode): a send without lane flags would skip the broker CHECK_GO, so it is refused.

In-process, scratch AFP_STATE_DIR / MUSE_DATA_DIR under tmp_path; no browser, no network. The engine builder is a
tripwire: a guard that lets a standalone send through is visible without starting anything."""
import json

import pytest

from muse_studio import pool_runner
from muse_studio.core.parallel_pool_engine import ParallelPoolEngine


class _Reached(BaseException):
    """Raised by a tripwire: the guard let the run past."""


@pytest.fixture()
def env(tmp_path, monkeypatch):
    state = tmp_path / "afp-state"
    state.mkdir()
    monkeypatch.setenv("AFP_STATE_DIR", str(state))
    monkeypatch.setenv("MUSE_DATA_DIR", str(tmp_path / "muse-data"))
    monkeypatch.setenv("MUSE_HALT_FILE", str(tmp_path / "muse_halt.json"))
    monkeypatch.delenv("AFP_HALT_FILE", raising=False)
    monkeypatch.delenv("MUSE_LEASES_FILE", raising=False)
    monkeypatch.delenv("STUDIO_LANE_MODE", raising=False)

    def tripwire(*_a, **_k):
        raise _Reached()

    monkeypatch.setattr(pool_runner, "_build_engine", tripwire)
    return tmp_path


def _code(capsys):
    return json.loads(capsys.readouterr().out)["code"]


@pytest.mark.parametrize("argv", [["videos", "proj_dir"], ["keyframes", "proj_dir"],
                                  ["capacity", "--verify-unchecked"]])
def test_lane_mode_refuses_standalone_sends(env, monkeypatch, capsys, argv):
    monkeypatch.setenv("STUDIO_LANE_MODE", "1")
    assert pool_runner.main(argv) == 1               # refused before the engine is built (no _Reached)
    assert _code(capsys) == "LANE_MODE_STANDALONE_REFUSED"


@pytest.mark.parametrize("argv", [["videos", "proj_dir", "--simulate"], ["keyframes", "proj_dir", "--simulate"],
                                  ["capacity"], ["capacity", "--simulate"]])
def test_lane_mode_does_not_refuse_simulate_or_plain_capacity(env, monkeypatch, argv):
    monkeypatch.setenv("STUDIO_LANE_MODE", "1")
    with pytest.raises(_Reached):                    # past this guard (and the allocator guard): reached the engine build
        pool_runner.main(argv)


def test_lane_mode_partial_lane_flags_still_refused_by_the_lane_path(env, monkeypatch, capsys):
    monkeypatch.setenv("STUDIO_LANE_MODE", "1")
    (env / "afp-state" / "allocator_owner.json").write_text(json.dumps({"owner": "afp-broker", "claim_epoch": 1}))
    assert pool_runner.main(["videos", "proj_dir", "--batch-request", "br.json"]) == 1
    assert _code(capsys) == "LANE_ARGS_INCOMPLETE"


@pytest.mark.parametrize("argv", [["videos", "proj_dir"], ["keyframes", "proj_dir"], ["capacity"],
                                  ["capacity", "--verify-unchecked"]])
def test_without_lane_mode_standalone_is_unchanged(env, argv):
    with pytest.raises(_Reached):
        pool_runner.main(argv)


@pytest.mark.parametrize("method", ["run_videos", "run_keyframes"])
def test_engine_refuses_a_standalone_real_send_under_lane_mode(monkeypatch, tmp_path, method):
    monkeypatch.setenv("STUDIO_LANE_MODE", "1")
    engine = object.__new__(ParallelPoolEngine)      # never initialised: the guard must fire before any engine state
    with pytest.raises(RuntimeError, match="LANE_MODE_STANDALONE_REFUSED"):
        getattr(engine, method)(project_dir=tmp_path)


@pytest.mark.parametrize("method", ["run_videos", "run_keyframes"])
def test_engine_guard_lets_simulate_and_unset_env_through(monkeypatch, tmp_path, method):
    engine = object.__new__(ParallelPoolEngine)

    async def fake_run_with_lane(self, fn, **kw):
        return {"status": "OK"}

    monkeypatch.setattr(ParallelPoolEngine, "_run_with_lane", fake_run_with_lane)
    monkeypatch.setenv("STUDIO_LANE_MODE", "1")
    assert getattr(engine, method)(project_dir=tmp_path, simulate=True) == {"status": "OK"}
    monkeypatch.delenv("STUDIO_LANE_MODE")
    assert getattr(engine, method)(project_dir=tmp_path) == {"status": "OK"}
