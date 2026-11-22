"""A6-H1: Muse's ``film_ledger_lock`` (muse_studio.core.film_ledger_lock, no film_pipeline import) and AFP's
(film_pipeline.agentic.lane_ledger) are the SAME OS lock on ``<film>/.film_ledger.lock``: each blocks the other, across
processes, in both directions."""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from film_pipeline.agentic import lane_ledger as AFP_LL
from muse_studio.core import film_ledger_lock as MUSE_LL

SRC = Path(AFP_LL.__file__).resolve().parents[2]
AFP_IMPORT = "from film_pipeline.agentic.lane_ledger import film_ledger_lock"
MUSE_IMPORT = "from muse_studio.core.film_ledger_lock import film_ledger_lock"

_HOLDER = """
import pathlib, sys, time
{imp}
film, held, release = (pathlib.Path(a) for a in sys.argv[1:4])
with film_ledger_lock(film):
    held.write_text("held")
    deadline = time.monotonic() + 60
    while not release.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
"""


def _spawn_holder(imp: str, film: Path, tmp_path: Path):
    held, release = tmp_path / "held.flag", tmp_path / "release.flag"
    for f in (held, release):
        f.unlink(missing_ok=True)
    proc = subprocess.Popen([sys.executable, "-c", _HOLDER.format(imp=imp), str(film), str(held), str(release)],
                            env={**os.environ, "PYTHONPATH": str(SRC)}, stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE)
    deadline = time.monotonic() + 60
    while not held.exists():
        assert proc.poll() is None, proc.stderr.read().decode()[-400:]
        assert time.monotonic() < deadline, "the holder process never took the lock"
        time.sleep(0.02)
    return proc, release


def _release(proc, release: Path):
    release.write_text("go")
    assert proc.wait(30) == 0, proc.stderr.read().decode()[-400:]


@pytest.mark.parametrize("holder_imp, taker, name", [
    (MUSE_IMPORT, AFP_LL.film_ledger_lock, "muse holds, AFP waits"),
    (AFP_IMPORT, MUSE_LL.film_ledger_lock, "AFP holds, muse waits"),
])
def test_a_lock_held_by_one_side_blocks_the_other_across_processes(tmp_path, holder_imp, taker, name):
    film = tmp_path / "film"
    film.mkdir()
    proc, release = _spawn_holder(holder_imp, film, tmp_path)
    try:
        with pytest.raises(TimeoutError):          # the same byte of the same file: it cannot be taken while held
            with taker(film, 0.3):
                pass
    finally:
        _release(proc, release)
    with taker(film, 2.0):                         # and it is free again once the holder let go
        pass


@pytest.mark.parametrize("first, second", [(MUSE_LL.film_ledger_lock, AFP_LL.film_ledger_lock),
                                           (AFP_LL.film_ledger_lock, MUSE_LL.film_ledger_lock)])
def test_both_implementations_use_one_file_and_one_marker_byte(tmp_path, first, second):
    film = tmp_path / "film"
    film.mkdir()
    with first(film, 1.0):
        pass
    with second(film, 1.0):
        pass
    assert [p.name for p in film.iterdir()] == [".film_ledger.lock"]
    assert (film / ".film_ledger.lock").read_bytes() == b"0"
