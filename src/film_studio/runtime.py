"""Runtime-tree fingerprint helpers (M3 plan section 8). Stdlib only; `build` and `check` arrive in step 6.

The hashing algorithm is duplicated in `muse_studio/_runtime_bootstrap.py` (that module may not import this
package); a test asserts both give the same hash on the same tree. Keep the two in lockstep.
"""
from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

SOURCE_ROOTS = ("src", "pyproject.toml", "constraints")
_IMPORTABLE_SUFFIXES = (".py", ".pyd", ".dll")
_MISSING = "<missing>"


def _tracked_files(tree: Path, commit: str) -> list[str]:
    out = subprocess.run(
        ["git", "-C", str(tree), "ls-tree", "-r", "-z", "--full-tree", commit, "--",
         "src/", "pyproject.toml", "constraints/"],
        check=True, capture_output=True,
    ).stdout
    paths = []
    for rec in out.split(b"\0"):
        if not rec:
            continue
        meta, _, name = rec.partition(b"\t")
        if meta.split()[1:2] != [b"blob"]:
            continue
        paths.append(name.decode("utf-8"))
    return sorted(paths)


def source_sha256(tree: Path, commit: str) -> str:
    """sha256 over sorted (path, file sha256) of the tracked files of `commit`; the file bytes come from the working tree."""
    tree = Path(tree)
    digest = hashlib.sha256()
    for rel in _tracked_files(tree, commit):
        try:
            file_hash = hashlib.sha256((tree / rel).read_bytes()).hexdigest()
        except OSError:
            file_hash = _MISSING
        digest.update(rel.encode("utf-8") + b"\0" + file_hash.encode("ascii") + b"\n")
    return digest.hexdigest()


def untracked_importables(tree: Path, commit: str) -> list[str]:
    """`.py/.pyd/.dll` files inside the source roots that are not tracked by `commit` (`__pycache__` excluded)."""
    tree = Path(tree)
    tracked = set(_tracked_files(tree, commit))
    found = []
    for root in ("src", "constraints"):
        base = tree / root
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            if not path.is_file() or path.suffix.lower() not in _IMPORTABLE_SUFFIXES:
                continue
            rel = path.relative_to(tree)
            if "__pycache__" in rel.parts:
                continue
            posix = rel.as_posix()
            if posix not in tracked:
                found.append(posix)
    return sorted(found)
