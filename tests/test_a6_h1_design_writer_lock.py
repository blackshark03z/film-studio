"""A6-H1 (Codex High, stale take registered + settled): a Muse design writer must not land between intake's design
re-check and ``register_take``. Intake holds ``film_lock(afp)`` + ``film_ledger_lock(muse film)`` for that whole span; the
Muse writers take the same film-ledger lock around the write itself. These tests use a REAL concurrent writer (a child
process running the real Muse writer), not a fingerprint comparison:

  * A: intake paused between the re-check and ``register_take``; the writer must block until registration ends.
  * control: the same pause with an UNLOCKED writer lets the redesign land in the window (so A is sensitive).
  * B: a writer holds the lock; intake waits for it; the re-check then sees the redesign and the slot is AMBIGUOUS.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from film_pipeline.agentic import lane_intake as LI
from film_pipeline.agentic import lane_ledger as AFP_LL
from film_pipeline.production import takes as takes_mod
from test_s2_lite_intake import _finished_lane, attempt_of, intake, states, take_files

SRC = Path(AFP_LL.__file__).resolve().parents[2]
ENV = {**os.environ, "PYTHONPATH": str(SRC)}

# a child process that runs the REAL Muse writer: ready marker after its imports, then the write
_WRITER = """
import json, pathlib, sys
from muse_studio.core.autoprod_orchestrator import {writer}
manifest, new, ready = (pathlib.Path(a) for a in sys.argv[1:4])
doc = json.loads(new.read_text(encoding="utf-8"))
ready.write_text("ready")
{writer}(manifest, doc)
"""

# a child process that HOLDS the Muse film-ledger lock, then redesigns inside it
_HOLD_THEN_WRITE = """
import json, pathlib, sys, time
from muse_studio.core.film_ledger_lock import film_ledger_lock
film, new, locked, release = (pathlib.Path(a) for a in sys.argv[1:5])
with film_ledger_lock(film):
    locked.write_text("locked")
    deadline = time.monotonic() + 60
    while not release.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    (film / "shots_manifest.json").write_text(new.read_text(encoding="utf-8"), encoding="utf-8")
"""


def _redesigned_manifest(w, tmp_path: Path) -> Path:
    shots = json.loads((w.muse / "shots_manifest.json").read_text(encoding="utf-8"))["shots"]
    shot_id = w.slot(0)["shot_id"]
    out = [{**s, "compiled_prompt": "redesigned by a concurrent writer"} if s["shot_id"] == shot_id else s for s in shots]
    path = tmp_path / "redesigned.json"
    path.write_text(json.dumps({"shots": out}), encoding="utf-8")
    return path


def _wait_for(path: Path, proc: subprocess.Popen, what: str, timeout: float = 90.0) -> None:
    deadline = time.monotonic() + timeout
    while not path.exists():
        assert proc.poll() is None, f"{what}: child exited early: {proc.stderr.read().decode()[-400:]}"
        assert time.monotonic() < deadline, f"{what}: timed out"
        time.sleep(0.02)


def _manifest_text(w) -> str:
    return (w.muse / "shots_manifest.json").read_text(encoding="utf-8")


def _pause_before_register(monkeypatch, on_pause):
    """Run ``on_pause()`` once, at the first ``register_take`` call: after intake's re-check under the locks, before the
    registration (``_commit`` imports register_take at call time, so this is exactly that window)."""
    real = takes_mod.register_take
    fired: list[bool] = []

    def hooked(*a, **kw):
        if not fired:
            fired.append(True)
            on_pause()
        return real(*a, **kw)

    monkeypatch.setattr(takes_mod, "register_take", hooked)
    return fired


def _spawn_writer(writer: str, w, new: Path, tmp_path: Path):
    ready = tmp_path / f"{writer}.ready"
    proc = subprocess.Popen([sys.executable, "-c", _WRITER.format(writer=writer), str(w.muse / "shots_manifest.json"),
                             str(new), str(ready)], env=ENV, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    return proc, ready


def test_a_design_writer_cannot_land_between_the_recheck_and_register_take(tmp_path, monkeypatch):
    """A: while intake is paused right before register_take (locks held), the real Muse manifest writer runs in another
    process and must block; it lands only after intake released the locks."""
    w = _finished_lane(tmp_path)
    new = _redesigned_manifest(w, tmp_path)
    before = _manifest_text(w)
    seen: dict = {}

    def pause():
        proc, ready = _spawn_writer("_write_design_manifest", w, new, tmp_path)
        seen["proc"] = proc
        _wait_for(ready, proc, "writer")
        time.sleep(0.5)                             # ample time for an unlocked writer to finish (see the control)
        seen["alive_in_window"] = proc.poll() is None
        seen["unchanged_in_window"] = _manifest_text(w) == before

    fired = _pause_before_register(monkeypatch, pause)
    intake(w)
    proc = seen["proc"]
    try:
        assert fired and seen["alive_in_window"], "the writer finished inside the re-check -> register_take window"
        assert seen["unchanged_in_window"], "the design changed inside the re-check -> register_take window"
        assert proc.wait(60) == 0, proc.stderr.read().decode()[-400:]    # it proceeds once the locks are released
    finally:
        if proc.poll() is None:
            proc.kill()
    assert _manifest_text(w) != before                                    # and it did land, after registration
    assert states(w) == {"shot_01": ("REGISTERED", "RESULT_EXACT_EVIDENCE"),
                         "shot_02": ("REGISTERED", "RESULT_EXACT_EVIDENCE")}
    assert len(take_files(w)) == 2


def test_control_an_unlocked_writer_does_land_inside_the_window(tmp_path, monkeypatch):
    """Control: the pre-fix writer (no film-ledger lock) finishes inside the same window - the stale-take hole - so the
    blocking asserted in A comes from the lock and from nothing else."""
    w = _finished_lane(tmp_path)
    new = _redesigned_manifest(w, tmp_path)
    before = _manifest_text(w)
    seen: dict = {}

    def pause():
        proc, ready = _spawn_writer("_write_json_atomic", w, new, tmp_path)
        _wait_for(ready, proc, "unlocked writer")
        seen["rc"] = proc.wait(60)
        seen["changed_in_window"] = _manifest_text(w) != before

    _pause_before_register(monkeypatch, pause)
    intake(w)
    assert seen.get("rc") == 0 and seen["changed_in_window"], seen


def test_intake_waits_for_a_writer_that_holds_the_lock_then_sees_its_redesign(tmp_path):
    """B: a Muse writer holds the film-ledger lock while it redesigns. Intake's pre-lock check saw the old design; it must
    wait for the lock, and its re-check under the lock then sees the change: AMBIGUOUS, nothing registered or settled for
    that slot."""
    w = _finished_lane(tmp_path)
    new = _redesigned_manifest(w, tmp_path)
    locked, release = tmp_path / "locked.flag", tmp_path / "release.flag"
    proc = subprocess.Popen([sys.executable, "-c", _HOLD_THEN_WRITE, str(w.muse), str(new), str(locked), str(release)],
                            env=ENV, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    pre_done = threading.Event()
    result: dict = {}

    def checker(film, slots):
        out = LI.run_design_check(film, slots)
        pre_done.set()                                # the first call is the one before the locks
        return out

    def run():
        try:
            result["out"] = intake(w, design_checker=checker)
        except BaseException as exc:  # noqa: BLE001 - surfaced below
            result["error"] = exc

    try:
        _wait_for(locked, proc, "lock holder")
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        assert pre_done.wait(60), "intake never ran its pre-lock design check"
        time.sleep(0.5)
        assert thread.is_alive(), "intake did not wait for the writer's lock"
        assert not take_files(w) and "out" not in result
        release.write_text("go")
        thread.join(60)
        assert not thread.is_alive() and "error" not in result, result.get("error")
        assert proc.wait(30) == 0, proc.stderr.read().decode()[-400:]
    finally:
        release.write_text("go")
        if proc.poll() is None:
            proc.kill()
    assert states(w) == {"shot_01": ("AMBIGUOUS", "SLOT_INELIGIBLE_DESIGN_CHANGED"),
                         "shot_02": ("REGISTERED", "RESULT_EXACT_EVIDENCE")}, result.get("out")
    assert len(take_files(w)) == 1
    a = attempt_of(w, 0)
    assert (a["status"], a["fenced"]) == ("UNCONFIRMED", False)
