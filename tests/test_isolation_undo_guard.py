"""A test that calls ``monkeypatch.undo()`` mid-test (to drop one patch) must keep the per-test isolation.

Before: the isolation fixtures shared the test's MonkeyPatch, so ``undo()`` put AFP_STATE_DIR / AFP_HALT_FILE / MUSE_*
back to the process-wide session paths. Whatever an earlier test of the same run left there (a halt, say) then leaked
into the rest of the test: `test_halt_broker_unreachable` passed alone and failed in wide runs.
"""
from __future__ import annotations

import os
from pathlib import Path

PATH_ENVS = ("AFP_STATE_DIR", "AFP_HALT_FILE", "MUSE_HALT_FILE", "MUSE_LEASES_FILE", "STUDIO_RUNTIME_ROOT")


def test_monkeypatch_undo_keeps_the_per_test_isolation(monkeypatch):
    before = {n: os.environ[n] for n in PATH_ENVS}
    assert "/t/" in Path(before["AFP_STATE_DIR"]).as_posix()           # the per-test dir, not the session dir
    monkeypatch.setenv("AFP_HALT_FILE", str(Path(before["AFP_HALT_FILE"]).with_name("own.json")))
    monkeypatch.setenv("SOME_OWN_PATCH", "1")
    monkeypatch.undo()
    assert "SOME_OWN_PATCH" not in os.environ                           # the test's own patches are dropped ...
    assert {n: os.environ[n] for n in PATH_ENVS} == before              # ... the isolation is not
