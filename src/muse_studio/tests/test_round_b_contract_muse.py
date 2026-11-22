"""Round B step B6 (Muse side): gaps found by `docs/muse/ROUND_B_TEST_COVERAGE.md` against the "Round B tests" list of the
lane contract (section 14). In-process, scratch AFP_STATE_DIR / MUSE_DATA_DIR / MUSE_HALT_FILE under tmp_path; no browser, no
network, no real account. The engine builder is replaced by a stub or a tripwire, so a send that gets through is visible
without starting anything.
"""
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from muse_studio.tests import _halt_env  # noqa: F401  (scratch MUSE_HALT_FILE / AFP_STATE_DIR without the conftest)

import muse_studio.pool_runner as pool_runner
from muse_studio import lane
from muse_studio.core import broker_bridge as bb
from muse_studio.core import send_halt
from muse_studio.core.headless_muse_client import BlockedException
from muse_studio.tests.test_round_b_alloc import _Reached, _lane_mode, _lane_out, _open_argv, _pool, env  # noqa: F401


@pytest.fixture()
def lane_a(monkeypatch, tmp_path):
    monkeypatch.setenv("MUSE_LEASES_FILE", str(tmp_path / "lane_leases.json"))
    send_halt._reset_memory()
    send_halt.set_lane_id("LANE_B6A")
    yield
    send_halt.set_lane_id(None)
    send_halt._reset_memory()


def _info():
    return send_halt.halt_info(BlockedException("BLOCKED: captcha"), "acc_b6", "B1")


# ---- Halt: the lock is held past the timeout, the lane exits 4 with a durable marker ---------------------------------------
def test_halt_lock_timeout_lane_exits_4_with_a_pending_marker_and_sends_nothing_more(monkeypatch, capsys, lane_a):
    monkeypatch.setenv("MUSE_HALT_LOCK_TIMEOUT_S", "0.2")
    monkeypatch.setenv("MUSE_HALT_PENDING_WINDOW_S", "0.5")
    calls = []
    remove = bb.add_call_probe(lambda: calls.append(1))

    def blocked_run(**kw):
        send_halt.publish_halt(_info())
        return {"status": "HALTED", "halted": _info()}

    engine = SimpleNamespace(lane=SimpleNamespace(lane_id="LANE_B6A"), run_videos=blocked_run)
    monkeypatch.setattr(pool_runner, "_build_engine", lambda args: engine)
    try:
        with send_halt.halt_file_lock(timeout_s=10.0):   # another holder keeps the halt-file lock past the timeout
            rc = pool_runner.main(["videos", str(Path(os.environ["AFP_STATE_DIR"]) / "proj"), "--max-rounds", "1"])
            assert send_halt.send_stop()["signal"] == "MEMORY", "the lane stays alive refusing every send"
    finally:
        remove()
    out = json.loads(capsys.readouterr().out)
    assert rc == 4 and out["halt_publication"] == "HALT_PUBLICATION_PENDING" and out["broker_halt"] is None
    assert not send_halt.halt_path().exists(), "no halt file may be written without the lock"
    assert [p.name for p in send_halt.pending_dir().glob("*.json")] == [f"LANE_B6A-{send_halt.INCARNATION_ID}.json"]
    assert calls == [] and send_halt.broker_halt() is None
    send_halt._reset_memory()   # a new process: the durable marker alone keeps every gate refusing
    stop = send_halt.send_stop()
    assert stop is not None and stop["signal"] == "halt_pending"


# ---- Allocator (v8): no claim file -> lane mode refuses; standalone runs as today ---------------------------------------------
def test_an_absent_claim_refuses_lane_mode_while_standalone_is_not_refused(env, capsys):  # noqa: F811
    from muse_studio.core import allocator_claim as ac
    claim = env["state"] / "allocator_owner.json"
    assert not claim.exists()
    # the seam: standalone real send is not refused, lane mode (require_broker_owner) is
    assert ac.allocator_refusal(False) is None and ac.allocator_refusal(True) is None
    with pytest.raises(ac.AllocatorRefused):
        ac.require_broker_owner()
    # the entry points: standalone pool_runner and `lane open` reach the engine/registry tripwires
    with pytest.raises(_Reached):
        _pool()
    with pytest.raises(_Reached):
        lane.main(_open_argv(env))
    # lane mode refuses before the token is read or the engine is built
    assert _lane_mode() == 1
    out = _lane_out(capsys)
    assert out["status"] == "REFUSED" and out["code"] == "ALLOCATOR_UNKNOWN"
    assert not claim.exists(), "the guard never creates the claim"


# ---- B7a: the Muse halt is resumed by intake and cleared together with the AFP halt ----------------------------------
def test_a_pending_publication_is_resumed_then_cleared_with_the_afp_halt(monkeypatch, tmp_path, capsys, lane_a):
    """Intake's `halt-resume` writes the Muse halt (the lock is free again); `halt clear` then clears the AFP halt and
    the Muse halt through `clear-halt`. Both CLIs run in this process on the scratch halt files."""
    import json as _json

    from film_pipeline import cli as afp_cli
    from film_pipeline.production import halt as H
    from muse_studio import cli as muse_cli

    job = tmp_path / "job"
    job.mkdir()
    (job / "lane_result.json").write_text(_json.dumps({"status": "HALTED", "halt_publication": "HALT_PUBLICATION_PENDING",
                                                      "halted": _info()}), encoding="utf-8")
    H.set_halt("Muse lane stopped: HALT_PUBLICATION_PENDING", source="lane-intake:muse")
    assert muse_cli.main(["halt-resume", "--job-dir", str(job)]) == 0 and send_halt.halt_path().is_file()
    capsys.readouterr()

    def muse_clear():
        rc = muse_cli.main(["clear-halt"])
        return rc == 0, f"exit {rc}"

    monkeypatch.setattr(afp_cli, "_muse_clear_halt", muse_clear)
    assert afp_cli.main(["halt", "clear", "--by", "human:owner", "--reason", "reviewed"]) == 0
    text = capsys.readouterr().out
    out = _json.loads(text[text.index("{", text.index("}") + 1):] if text.count("{") > 1 else text)
    assert out["ok"] is True and out["muse_cleared"] is True
    assert not send_halt.halt_path().exists() and not H.is_halted()
