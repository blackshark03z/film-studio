"""One-time Muse data move (M3 plan section 1.4, Pre-send gate H1): `studio data migrate|rollback`.

    studio data migrate  --source S --dest D [--dry-run]
    studio data rollback --source S --dest D

The tool is path-only. It never prints or parses `accounts.json*`, `profiles/` or cookie files: every file is handled as
bytes and only counts, byte totals and PASS/FAIL are printed (a refusal names at most a lock file or the halt file).

migrate: refuses while any lane lease is live or any `*.lock` outside `profiles/` has a live holder (decided with the
  Muse lease module's own primitives), refuses a non-empty destination (and, first, a destination `muse_halt.json`
  whose bytes differ from the source, so a newer halt is never overwritten), copies with attributes (`shutil.copy2`),
  hashes every file source vs destination in-process (sha256), writes `MIGRATED_FROM.json` into the destination, and
  renames the source to `<source>.MOVED_PRE_M3`. `muse_halt.json` and `lane_leases.json` are copied verbatim and their
  sha256 is recorded in the marker. A halt is never cleared or edited.
rollback: only when every destination file still matches the marker hashes and no extra or missing file exists; then
  the source is renamed back and the destination removed. Otherwise it refuses (exit 2): a lane has written to it.

Exit codes: 0 PASS, 1 FAIL (copy/verify/rename error), 2 REFUSED.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from film_studio.paths import require_test_owned

TOOL_VERSION = "1"
MARKER_NAME = "MIGRATED_FROM.json"
MOVED_SUFFIX = ".MOVED_PRE_M3"
HALT_NAME = "muse_halt.json"
LEASES_NAME = "lane_leases.json"
VERBATIM = (HALT_NAME, LEASES_NAME)
EXIT_PASS, EXIT_FAIL, EXIT_REFUSED = 0, 1, 2
_CHUNK = 1 << 20
_MIN_FREE_AFTER = 1 << 30  # keep 1 GiB free on the destination drive after the copy


class Refused(Exception):
    """A precondition failed; nothing was changed."""


class Failed(Exception):
    """The copy, verification or rename failed."""


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            block = fh.read(_CHUNK)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def _norm(p: Path) -> str:
    return os.path.normcase(str(Path(p).absolute().resolve(strict=False)))


def _is_inside(child: Path, parent: Path) -> bool:
    c, p = _norm(child), _norm(parent)
    return c == p or c.startswith(p.rstrip("\\/") + os.sep)


def _rel(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()


def _walk(root: Path) -> tuple[list[Path], list[Path]]:
    """(directories, files) below `root`, no symlinks followed; a link or a special file is refused."""
    dirs: list[Path] = []
    files: list[Path] = []
    for cur, dnames, fnames in os.walk(root):
        for name in list(dnames) + fnames:
            p = Path(cur) / name
            if os.path.islink(p) or (os.name == "nt" and getattr(p.lstat(), "st_file_attributes", 0)
                                     & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)):
                raise Refused("a symlink or junction exists in the tree; the tool does not follow links")
        dirs.extend(Path(cur) / d for d in dnames)
        files.extend(Path(cur) / f for f in fnames)
    return sorted(dirs), sorted(files)


# Runs in a child interpreter: `film_studio` must never import `muse_studio` (import boundary, M3 plan section 4), and
# importing the Muse lease module freezes `config.DATA_DIR` and creates its directories, so the child gets a throwaway
# `MUSE_DATA_DIR`. It prints one JSON line: counts and lock file names only, never a lease record.
_PROBE = r"""
import json, sys
from pathlib import Path
from muse_studio.core import lane_leases as api

source, locks = Path(sys.argv[1]), [Path(p) for p in sys.argv[2:]]
out = {"live": 0, "unreadable": False, "held": []}
leases = source / "lane_leases.json"
if leases.exists():
    registry = api.LeaseRegistry(leases)
    had_lock = registry.lock_path.exists()
    try:
        out["live"] = len(registry.live_leases())
    except Exception:
        out["unreadable"] = True
    finally:
        if not had_lock:  # reading creates the sidecar lock; the source must stay byte for byte as it was
            registry.lock_path.unlink(missing_ok=True)
for lock in locks:
    try:
        with api._os_file_lock(lock, timeout_s=0.0):
            pass
    except TimeoutError:
        out["held"].append(lock.name)
    except OSError:
        out["held"].append(lock.name + " (unreadable)")
print(json.dumps(out))
"""


def _check_quiescent(source: Path, files: list[Path]) -> None:
    """Refuse while a lane lease is live or a `.lock` outside `profiles/` has a live holder, decided with the Muse
    lease module's own primitives (`LeaseRegistry.live_leases`, `_os_file_lock`)."""
    leases_file = source / LEASES_NAME
    locks = [f for f in files if f.name.lower().endswith(".lock") and "profiles" not in f.relative_to(source).parts[:1]]
    if not leases_file.exists() and not locks:
        return
    probe_dir = tempfile.mkdtemp(prefix="m3_probe_")
    try:
        env = dict(os.environ)
        env["MUSE_DATA_DIR"] = probe_dir
        res = subprocess.run([sys.executable, "-I", "-c", _PROBE, str(source), *map(str, locks)], cwd=probe_dir,
                             env=env, capture_output=True, text=True, timeout=120)
        verdict = json.loads(res.stdout.strip().splitlines()[-1]) if res.returncode == 0 and res.stdout.strip() else None
    except (OSError, ValueError, subprocess.SubprocessError):
        verdict = None
    finally:
        shutil.rmtree(probe_dir, ignore_errors=True)
    if not isinstance(verdict, dict):
        raise Refused("the lease/lock probe could not run (is muse_studio installed in this interpreter?); not moving")
    if verdict["unreadable"]:
        raise Refused("the lease registry cannot be read; not moving")
    if verdict["live"]:
        raise Refused(f"{verdict['live']} lane lease(s) are live; close the lanes first")
    if verdict["held"]:
        raise Refused("lock held by a live process: " + ", ".join(sorted(set(verdict["held"]))))


def _check_dest(source: Path, dest: Path) -> None:
    if dest.exists() and not dest.is_dir():
        raise Refused("the destination exists and is not a directory")
    dest_halt = dest / HALT_NAME
    if dest_halt.is_file():
        src_halt = source / HALT_NAME
        if not src_halt.is_file() or dest_halt.read_bytes() != src_halt.read_bytes():
            raise Refused("the destination holds a muse_halt.json that differs from the source; a newer halt is never "
                          "overwritten (escalate to the AFP Tech Lead)")
    if dest.is_dir() and any(dest.iterdir()):
        raise Refused("the destination is not empty; the tool never overwrites it")


def _check_paths(source: Path, dest: Path) -> Path:
    if not source.is_dir():
        raise Refused("the source is not a directory")
    if _is_inside(dest, source) or _is_inside(source, dest):
        raise Refused("source and destination overlap")
    moved = source.with_name(source.name + MOVED_SUFFIX)
    if moved.exists():
        raise Refused(f"{moved.name} already exists; refusing to reuse the name")
    if (source / MARKER_NAME).exists():
        raise Refused(f"the source already holds {MARKER_NAME}")
    return moved


def _rmtree(path: Path) -> None:
    def _chmod_retry(func, p, _exc):
        os.chmod(p, stat.S_IWRITE)
        func(p)

    shutil.rmtree(path, onerror=_chmod_retry)


def _clear_dir(path: Path) -> None:
    """Remove what this run copied into the (initially empty) destination; keep the directory itself."""
    for child in path.iterdir():
        if child.is_dir() and not child.is_symlink():
            _rmtree(child)
        else:
            os.chmod(child, stat.S_IWRITE)
            child.unlink()


def migrate(source: Path, dest: Path, dry_run: bool = False) -> dict:
    source = require_test_owned(Path(source)).absolute()
    dest = require_test_owned(Path(dest)).absolute()
    moved = _check_paths(source, dest)
    _check_dest(source, dest)
    dirs, files = _walk(source)
    _check_quiescent(source, files)
    total = sum(f.stat().st_size for f in files)
    anchor = dest
    while not anchor.exists():
        anchor = anchor.parent
    free = shutil.disk_usage(anchor).free
    if free < total + _MIN_FREE_AFTER:
        raise Refused(f"not enough free space on the destination drive ({total} bytes to copy)")
    if dry_run:
        return {"mode": "dry-run", "files": len(files), "bytes": total}

    dest.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, str] = {}
    try:
        for d in dirs:
            (dest / d.relative_to(source)).mkdir(parents=True, exist_ok=True)
        for f in files:
            target = dest / f.relative_to(source)
            shutil.copy2(f, target)
        for d in reversed(dirs):  # attributes of directories last, deepest first
            shutil.copystat(d, dest / d.relative_to(source))
        for f in files:
            want = _sha256_file(f)
            if _sha256_file(dest / f.relative_to(source)) != want:
                raise Failed("sha256 mismatch between source and destination")
            manifest[_rel(f, source)] = want
        dest_files = _walk(dest)[1]
        if sorted(_rel(p, dest) for p in dest_files) != sorted(manifest):
            raise Failed("the destination file set differs from the source")
        marker = {
            "source": str(source),
            "dest": str(dest),
            "moved_to": str(moved),
            "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "tool": "film_studio.data_migrate",
            "tool_version": TOOL_VERSION,
            "verbatim_sha256": {name: manifest.get(name) for name in VERBATIM},
            "files": manifest,
        }
        (dest / MARKER_NAME).write_text(json.dumps(marker, indent=2, sort_keys=True), encoding="utf-8")
        if moved.exists():
            raise Failed(f"{moved.name} appeared during the copy")
        os.rename(source, moved)
    except Exception as exc:
        _clear_dir(dest)
        if isinstance(exc, (Failed, Refused)):
            raise Failed(str(exc) + "; the partial copy was removed, the source is untouched") from exc
        raise Failed(f"{type(exc).__name__} during the move; the partial copy was removed, the source is untouched") from exc
    return {"mode": "migrate", "files": len(files), "bytes": total, "renamed_to": moved.name}


def rollback(source: Path, dest: Path) -> dict:
    source = require_test_owned(Path(source)).absolute()
    dest = require_test_owned(Path(dest)).absolute()
    moved = source.with_name(source.name + MOVED_SUFFIX)
    marker_path = dest / MARKER_NAME
    if not marker_path.is_file():
        raise Refused(f"the destination has no {MARKER_NAME}; not a migrated data dir")
    try:
        marker = json.loads(marker_path.read_text(encoding="utf-8"))
        recorded = dict(marker["files"])
        recorded_source = marker["source"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise Refused(f"{MARKER_NAME} is unreadable or malformed") from exc
    if _norm(Path(recorded_source)) != _norm(source):
        raise Refused("the marker names a different source path")
    if not moved.is_dir():
        raise Refused(f"{moved.name} does not exist; nothing to roll back to")
    if source.exists():
        raise Refused("the source path exists again; the tool never overwrites it")
    _dirs, dest_files = _walk(dest)
    actual = {_rel(p, dest): p for p in dest_files if p != marker_path}
    extra = sorted(set(actual) - set(recorded))
    missing = sorted(set(recorded) - set(actual))
    changed = [rel for rel in recorded if rel in actual and _sha256_file(actual[rel]) != recorded[rel]]
    if extra or missing or changed:
        raise Refused(f"the destination changed since the move (changed={len(changed)} missing={len(missing)} "
                      f"extra={len(extra)}); a lane has written to it - escalate to the AFP Tech Lead")
    os.rename(moved, source)
    marker_path.unlink()
    _rmtree(dest)
    return {"mode": "rollback", "files": len(recorded), "bytes": sum(p.stat().st_size for p in source.rglob("*") if p.is_file())}


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="studio data", description="One-time Muse data move (M3 plan section 1.4).")
    sub = parser.add_subparsers(dest="verb", required=True)
    m = sub.add_parser("migrate", help="copy source to an empty dest, verify sha256, mark, rename the source")
    m.add_argument("--source", required=True)
    m.add_argument("--dest", required=True)
    m.add_argument("--dry-run", action="store_true", help="run every check and count; change nothing")
    r = sub.add_parser("rollback", help="undo a move when the dest is unchanged since the move")
    r.add_argument("--source", required=True)
    r.add_argument("--dest", required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        if args.verb == "migrate":
            res = migrate(Path(args.source), Path(args.dest), dry_run=args.dry_run)
        else:
            res = rollback(Path(args.source), Path(args.dest))
    except Refused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return EXIT_REFUSED
    except (Failed, RuntimeError, OSError) as exc:
        print(f"FAIL: {exc}" if isinstance(exc, (Failed, RuntimeError)) else f"FAIL: {type(exc).__name__}", file=sys.stderr)
        return EXIT_FAIL
    extra = f" renamed_to={res['renamed_to']}" if "renamed_to" in res else ""
    print(f"{res['mode'].upper()} PASS files={res['files']} bytes={res['bytes']}{extra}")
    return EXIT_PASS


if __name__ == "__main__":
    raise SystemExit(main())
