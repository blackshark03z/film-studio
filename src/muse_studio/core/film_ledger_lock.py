"""The film design-write lock: the SAME OS lock AFP's ``film_pipeline.agentic.lane_ledger.film_ledger_lock`` takes on
``<muse film>/.film_ledger.lock`` (AFP/Muse lane contract §10 #6, §11).

Why Muse needs it: AFP intake re-checks the LIVE design (``shots_manifest.json`` + the first-frame / extra-ref images)
and registers the take while holding this lock. A design writer that does not take it can land a redesign between that
re-check and the registration, so a stale take would be registered and settled. Every writer of the design therefore
takes this lock around the WRITE ITSELF (the manifest replace, the image write/replace), innermost.

Rules for callers (contract §11):
  * hold it only for the write; never across a model or network call, a send or a long render;
  * take it LAST: never take ``.autoprod.lock``, a ``BatchLock`` or AFP's ``film_lock`` while holding it;
  * it is not re-entrant (a second handle on the same byte blocks), so never nest it.

This module must not import ``film_pipeline``: it mirrors the AFP primitive byte for byte instead (``a+b`` open mode,
``b"0"`` written when the file is empty, one byte at offset 0, ``msvcrt.locking`` on Windows / ``flock`` elsewhere,
20 ms poll, ``TimeoutError`` after ``timeout_s``). ``test_film_ledger_lock_interop`` proves both take the same lock.
"""
from __future__ import annotations

import os
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

LOCK_NAME = ".film_ledger.lock"
LOCK_TIMEOUT_S = 30.0


@contextmanager
def film_ledger_lock(film_dir: Path | str, timeout_s: float = LOCK_TIMEOUT_S) -> Iterator[None]:
    """Exclusive 1-byte OS lock on ``<film_dir>/.film_ledger.lock``. ``TimeoutError`` after ``timeout_s`` (never
    swallowed: a design write that cannot get the lock must fail, not write unlocked). The film directory is never
    created here; a missing one is an OSError."""
    lock = Path(film_dir) / LOCK_NAME
    with lock.open("a+b") as handle:
        if lock.stat().st_size == 0:
            handle.write(b"0")
            handle.flush()
        deadline = time.monotonic() + max(0.0, float(timeout_s))
        while True:
            handle.seek(0)
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"film ledger lock {lock} busy for {timeout_s:g}s") from exc
                time.sleep(0.02)
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def write_design_bytes(film_dir: Path | str, dest: Path | str, data: bytes, timeout_s: float = LOCK_TIMEOUT_S) -> None:
    """Write a design image (a shot's first frame or an extra ref) with ``data`` already in memory: the lock is held for
    the write only, never for producing ``data``."""
    with film_ledger_lock(film_dir, timeout_s):
        Path(dest).write_bytes(data)
