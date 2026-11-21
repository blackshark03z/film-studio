"""One-time Muse data move (M3 plan section 1.4, Pre-send gate H1): `studio data migrate|rollback`.

    studio data migrate  --source S --dest D [--dry-run]
    studio data rollback --source S --dest D

The tool is path-only. It never prints or parses `accounts.json*`, `profiles/` or cookie files: every file is handled as
bytes and only counts, byte totals and PASS/FAIL are printed (a refusal names at most a lock file, the halt file or a
file NAME that differs).

Exclusion: a lock-holder child process (the Muse lease module's own primitives `LeaseRegistry` / `_os_file_lock`) takes
every `*.lock` outside `profiles/` (this includes the lease-registry lock and the halt-file lock, `muse_halt.json.lock`,
which `muse_studio.core.send_halt` takes around every halt write) and checks that no lane lease is live. It holds them
while the tool copies, hashes and verifies; the parent kills it on every exit path. Windows cannot rename a directory
that has open handles inside it, so there the holder is released immediately before the rename; on other platforms it is
held until the end. Either way the renamed backup is re-hashed against the destination manifest, which catches any write
that slipped in.

migrate: refuses while any lane lease is live or any `*.lock` outside `profiles/` has a live holder, refuses a non-empty
  destination (and, first, a destination `muse_halt.json` whose bytes differ from the source, so a newer halt is never
  overwritten), copies with `robocopy /COPY:DATS` (ACLs preserved; `shutil.copy2` and `acl_preserved: false` in the marker
  where robocopy is unavailable), hashes every file source vs destination in-process (sha256), writes
  `MIGRATED_FROM.json` into the destination, renames the source to `<source>.MOVED_PRE_M3`, then re-hashes that backup
  and checks the source path is gone. Any difference renames the backup back and moves the destination to
  `<dest>.FAILED_<ts>` (exit 1, token `POST_RENAME_VERIFY_FAILED` / `SOURCE_RECREATED_AFTER_RENAME`). A failed copy also
  moves the destination to `.FAILED_<ts>`; nothing is ever deleted. `muse_halt.json` and `lane_leases.json` are copied
  verbatim and their sha256 is recorded in the marker. A halt is never cleared or edited.
rollback: only when every destination file still matches the marker hashes and no extra or missing file exists; then,
  under the lock holder, the destination is renamed to `<dest>.ROLLBACK_<ts>`, compared (file set + sha256) with the
  backup, and only when equal is the backup renamed back and the quarantine removed. If they differ (for example a halt
  written after the move) the quarantine is renamed back, everything is kept and the tool exits 1 naming the differing
  files. Otherwise it refuses (exit 2): a lane has written to it.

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
import threading
from datetime import datetime, timezone
from pathlib import Path

from film_studio.paths import require_test_owned

TOOL_VERSION = "2"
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


_EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()


def _sha256_file(path: Path) -> str:
    if os.path.getsize(path) == 0:
        # The lock holder keeps a byte-range lock on empty `.lock` files; reading one (even at EOF) fails on Windows.
        return _EMPTY_SHA256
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
# `MUSE_DATA_DIR`. It takes every given lock with the Muse primitive (no waiting), checks the leases while it holds the
# lease lock, prints ONE JSON line (counts and lock file names only, never a lease record) and then keeps the locks
# until its stdin closes (the parent releases it, or dies).
_HOLDER = r"""
import contextlib, json, sys
from pathlib import Path
from muse_studio.core import lane_leases as api

root, locks = Path(sys.argv[1]), [Path(p) for p in sys.argv[2:]]
out = {"live": 0, "unreadable": False, "held": [], "busy": []}
stack = contextlib.ExitStack()
for lock in locks:
    try:
        stack.enter_context(api._os_file_lock(lock, timeout_s=0.0))
        out["held"].append(lock.name)
    except TimeoutError:
        out["busy"].append(lock.name)
    except OSError:
        out["busy"].append(lock.name + " (unreadable)")
leases = root / "lane_leases.json"
if leases.exists():
    try:
        data = api.LeaseRegistry(leases)._load_unlocked()
        out["live"] = sum(1 for rec in data["leases"].values() if api.is_lease_live(rec))
    except Exception:
        out["unreadable"] = True
print(json.dumps(out), flush=True)
if out["busy"] or out["unreadable"] or out["live"]:
    sys.exit(3)
try:
    sys.stdin.read()
finally:
    stack.close()
"""


def _lock_files(root: Path, files: list[Path]) -> list[Path]:
    """Every `.lock` file outside `profiles/` (lease-registry lock and halt-file lock included when present)."""
    return [f for f in files if f.name.lower().endswith(".lock") and "profiles" not in f.relative_to(root).parts[:1]]


class _LockHolder:
    """Context manager around the lock-holder child. `__enter__` raises `Refused` unless every lock was taken and no
    lease is live. `release()` frees the locks early; `__exit__` always ends the child (closes stdin, then kills)."""

    def __init__(self, root: Path, locks: list[Path]):
        self.root, self.locks = root, locks
        self.proc: subprocess.Popen | None = None
        self._tmp: str | None = None

    def __enter__(self) -> "_LockHolder":
        self._tmp = tempfile.mkdtemp(prefix="m3_lock_")
        env = dict(os.environ)
        env["MUSE_DATA_DIR"] = self._tmp
        verdict = None
        try:
            self.proc = subprocess.Popen([sys.executable, "-I", "-c", _HOLDER, str(self.root), *map(str, self.locks)],
                                         cwd=self._tmp, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL, text=True)
            line: list[str] = []
            reader = threading.Thread(target=lambda: line.append(self.proc.stdout.readline()), daemon=True)
            reader.start()
            reader.join(120)
            verdict = json.loads(line[0]) if line and line[0].strip() else None
        except (OSError, ValueError, subprocess.SubprocessError):
            verdict = None
        try:
            if not isinstance(verdict, dict):
                raise Refused("the lock holder could not start (is muse_studio installed in this interpreter?); not moving")
            if verdict["unreadable"]:
                raise Refused("the lease registry cannot be read; not moving")
            if verdict["live"]:
                raise Refused(f"{verdict['live']} lane lease(s) are live; close the lanes first")
            if verdict["busy"]:
                raise Refused("lock held by a live process: " + ", ".join(sorted(set(verdict["busy"]))))
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self

    def release(self) -> None:
        """Free the locks now (the child exits)."""
        proc, self.proc = self.proc, None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        if proc.stdout:
            proc.stdout.close()

    def __exit__(self, *_exc) -> None:
        try:
            self.release()
        finally:
            if self._tmp:
                shutil.rmtree(self._tmp, ignore_errors=True)
                self._tmp = None


def _stamp() -> str:
    return datetime.now().strftime("%Y%m%dT%H%M%S")


def _unique_name(path: Path, tag: str) -> Path:
    base = path.with_name(f"{path.name}.{tag}_{_stamp()}")
    cand, n = base, 1
    while cand.exists():
        n += 1
        cand = base.with_name(f"{base.name}_{n}")
    return cand


def _manifest(root: Path) -> dict[str, str]:
    return {_rel(p, root): _sha256_file(p) for p in _walk(root)[1]}


def _differing(root: Path, expected: dict[str, str]) -> list[str]:
    """File NAMES (never contents) whose presence or sha256 differs between the tree at `root` and `expected`."""
    try:
        actual = _manifest(root)
    except (OSError, Refused):
        return ["(tree unreadable)"]
    names = set(actual) ^ set(expected)
    names |= {k for k in set(actual) & set(expected) if actual[k] != expected[k]}
    return sorted(names)


def _diff_trees(left: Path, right: Path, ignore_left: tuple[str, ...] = ()) -> list[str]:
    """File NAMES whose presence or sha256 differs between two trees (the `ignore_left` names are dropped from `left`)."""
    try:
        lm, rm = _manifest(left), _manifest(right)
    except (OSError, Refused):
        return ["(tree unreadable)"]
    for name in ignore_left:
        lm.pop(name, None)
    return sorted((set(lm) ^ set(rm)) | {k for k in set(lm) & set(rm) if lm[k] != rm[k]})


def _names(names: list[str], limit: int = 10) -> str:
    return ", ".join(names[:limit]) + (f" (+{len(names) - limit} more)" if len(names) > limit else "")


def _robocopy_exe() -> str | None:
    return shutil.which("robocopy") if os.name == "nt" else None


def _robocopy(exe: str, source: Path, dest: Path, copy_flags: str) -> int:
    return subprocess.run([exe, str(source), str(dest), "/E", f"/COPY:{copy_flags}", "/DCOPY:DAT", "/XJ", "/R:0", "/W:0",
                           "/NP", "/NFL", "/NDL", "/NJH", "/NJS"], stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL).returncode


def _copy_tree(source: Path, dest: Path, dirs: list[Path], files: list[Path]) -> bool:
    """Copy `source` into the empty `dest`. Returns whether ACLs were preserved (robocopy /COPY:DATS).

    A non-elevated Windows account cannot always write NTFS security (robocopy exit >= 8 with "Copying NTFS Security
    ... Access is denied"); the data copy is then repeated without security (`/COPY:DAT`, the destination inherits its
    parent's ACL) and the caller records `acl_preserved: false`. Every byte is still hash-verified afterwards; a second
    failure is a real failure."""
    exe = _robocopy_exe()
    if exe:
        if _robocopy(exe, source, dest, "DATS") < 8:
            return True
        if _robocopy(exe, source, dest, "DAT") >= 8:
            raise Failed("robocopy failed")
        return False
    for d in dirs:
        (dest / d.relative_to(source)).mkdir(parents=True, exist_ok=True)
    for f in files:
        shutil.copy2(f, dest / f.relative_to(source))
    for d in reversed(dirs):  # attributes of directories last, deepest first
        shutil.copystat(d, dest / d.relative_to(source))
    return False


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


def _quarantine(path: Path, tag: str) -> str:
    """Move `path` aside to `<path>.<tag>_<ts>` (an empty directory is simply removed: nothing to keep). Returns what
    happened, as text for the error message; never deletes data."""
    try:
        if path.is_dir() and not any(path.iterdir()):
            path.rmdir()
            return "the empty destination was removed"
        target = _unique_name(path, tag)
        os.rename(path, target)
        return f"the destination was kept as {target.name}"
    except OSError as exc:
        return f"the destination could NOT be moved aside ({type(exc).__name__}) and was left in place"


def _undo_move(source: Path, moved: Path, dest: Path, bad: list[str], recreated: bool) -> Failed:
    """The renamed backup differs from the verified copy (or the source path exists again): restore, quarantine."""
    restored = False
    if not recreated:
        try:
            os.rename(moved, source)
            restored = True
        except OSError:
            restored = False
    where = _quarantine(dest, "FAILED")
    if recreated:
        return Failed("SOURCE_RECREATED_AFTER_RENAME: something wrote the source path again after it was renamed; "
                      f"{moved.name} is kept, {where}, nothing was deleted; escalate to the AFP Tech Lead")
    return Failed(f"POST_RENAME_VERIFY_FAILED: the renamed backup differs from the verified copy ({_names(bad)}); "
                  + ("the backup was renamed back to the source name" if restored else
                     f"the backup could NOT be renamed back and stays as {moved.name}")
                  + f"; {where}; nothing was deleted")


def migrate(source: Path, dest: Path, dry_run: bool = False) -> dict:
    source = require_test_owned(Path(source)).absolute()
    dest = require_test_owned(Path(dest)).absolute()
    moved = _check_paths(source, dest)
    _check_dest(source, dest)
    dirs, files = _walk(source)
    total = sum(f.stat().st_size for f in files)
    anchor = dest
    while not anchor.exists():
        anchor = anchor.parent
    free = shutil.disk_usage(anchor).free
    if free < total + _MIN_FREE_AFTER:
        raise Refused(f"not enough free space on the destination drive ({total} bytes to copy)")
    if dry_run:
        with _LockHolder(source, _lock_files(source, files)):
            pass
        return {"mode": "dry-run", "files": len(files), "bytes": total}

    with _LockHolder(source, _lock_files(source, files)) as holder:
        dirs, files = _walk(source)  # again, now that the locks are held
        total = sum(f.stat().st_size for f in files)
        manifest: dict[str, str] = {}
        dest.mkdir(parents=True, exist_ok=True)
        try:
            acl_preserved = _copy_tree(source, dest, dirs, files)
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
                "acl_preserved": acl_preserved,
                "verbatim_sha256": {name: manifest.get(name) for name in VERBATIM},
                "files": manifest,
            }
            (dest / MARKER_NAME).write_text(json.dumps(marker, indent=2, sort_keys=True), encoding="utf-8")
            if moved.exists():
                raise Failed(f"{moved.name} appeared during the copy")
            if os.name == "nt":
                holder.release()  # Windows cannot rename a directory that has open handles inside it
            os.rename(source, moved)
        except Exception as exc:
            holder.release()
            where = _quarantine(dest, "FAILED")
            detail = str(exc) if isinstance(exc, (Failed, Refused)) else f"{type(exc).__name__} during the move"
            raise Failed(f"{detail}; {where}; the source is untouched") from exc
        bad = _differing(moved, manifest)
        recreated = source.exists()
        if bad or recreated:
            raise _undo_move(source, moved, dest, bad, recreated)
    return {"mode": "migrate", "files": len(files), "bytes": total, "renamed_to": moved.name,
            "acl_preserved": acl_preserved}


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
    with _LockHolder(dest, _lock_files(dest, dest_files)) as holder:
        _dirs, dest_files = _walk(dest)
        actual = {_rel(p, dest): p for p in dest_files if p != marker_path}
        extra = sorted(set(actual) - set(recorded))
        missing = sorted(set(recorded) - set(actual))
        changed = [rel for rel in recorded if rel in actual and _sha256_file(actual[rel]) != recorded[rel]]
        if extra or missing or changed:
            raise Refused(f"the destination changed since the move (changed={len(changed)} missing={len(missing)} "
                          f"extra={len(extra)}); a lane has written to it - escalate to the AFP Tech Lead")
        if os.name == "nt":
            holder.release()  # Windows cannot rename a directory that has open handles inside it
        quarantine = _unique_name(dest, "ROLLBACK")
        os.rename(dest, quarantine)
        try:
            bad = _diff_trees(quarantine, moved, (MARKER_NAME,))
            if not bad and source.exists():
                bad = ["(the source path exists again)"]
            if not bad:
                os.rename(moved, source)
        except BaseException:
            os.rename(quarantine, dest)
            raise
        if bad:
            os.rename(quarantine, dest)
            raise Failed(f"ROLLBACK_MISMATCH: the destination differs from the backup ({_names(sorted(set(bad)))}); "
                         "nothing was changed or deleted; escalate to the AFP Tech Lead")
        _rmtree(quarantine)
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
    if res.get("acl_preserved") is False:
        extra += " acl_preserved=false"
    print(f"{res['mode'].upper()} PASS files={res['files']} bytes={res['bytes']}{extra}")
    return EXIT_PASS


if __name__ == "__main__":
    raise SystemExit(main())
