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

migrate: refuses while any lane lease is live or any `*.lock` outside `profiles/` has a live holder, refuses a destination
  that is non-empty (and, first, one whose `muse_halt.json` differs from the source's, so a newer halt is never
  overwritten). Windows cannot hold an in-directory lock across a directory rename, so the tool never writes into the live
  destination name and never overwrites: it builds `<dest>.STAGING_<ts>` (copy, sha256 verify, ACL verify, marker), renames
  the source to `<source>.MOVED_PRE_M3`, re-hashes that backup, and publishes with a no-overwrite rename
  `staging -> dest`. If `dest` appeared meanwhile (a late halt writer) it is NOT touched: the backup is renamed back, the
  staging copy is kept, exit 1 with `MIGRATE_DEST_APPEARED` and the names found in dest. After publishing, the dest
  manifest must equal the source manifest (plus the marker) and the source path must be absent, else the publish and the
  move are undone. Any failure before the publish moves the staging copy to `<dest>.FAILED_<ts>`; nothing is ever deleted.
  ACLs must be preserved (plan section 1.4): robocopy `/COPY:DATS`, else a `icacls /save` + `/restore` (the COPY methods),
  else (an account without SeRestorePrivilege) a plain data copy followed by writing the source DACL of every differing
  path with `SetFileSecurityW` (DACL only, as the file owner; never owner, group or SACL), then ONE PowerShell call per tree (`Get-Acl` + `GetSecurityDescriptorSddlForm('Owner'|'Access')` for the root and every
  directory and file) is compared source vs staging: the owner (`O:...`) and the whole DACL (`D:...` with its flags and its
  ACEs in order) must be equal as whole strings for every path, no SDDL text is parsed (the group and the SACL are not
  compared). Verification fails closed: a failed or unparsable enumeration, a missing or malformed owner or DACL, a path
  missing on either side or an extra path is `MIGRATE_ACL_NOT_PRESERVED` (subtoken `ACL_VERIFY_FAILED`), as is any
  difference or all methods failing (no override). The marker records `acl_method` (robocopy | icacls |
  sddl-verified | dacl-write | posix-copystat); `sddl-verified` means the copy method could not restore ACLs but the full
  owner + DACL of every path was verified equal; `dacl-write` means the DACLs were written by the owner after the copy
  and then verified equal.
  `muse_halt.json` and `lane_leases.json` are copied verbatim and their sha256 is recorded in the marker. A halt is never
  cleared or edited.
rollback: only when the source name is free and every destination file still matches the marker hashes with no extra or
  missing file; then, under the lock holder, the destination is renamed to `<dest>.ROLLBACK_<ts>`, compared (file set +
  sha256) with the backup, and only when equal is the backup renamed back. If the destination name exists again after that
  (a halt writer recreated it) everything is kept and the tool exits 1 with `ROLLBACK_DEST_RECREATED`: the Owner moves any
  halt there into the restored source by hand (the tool never writes or clears a halt); otherwise the quarantine is removed.
  If the quarantine differs from the backup (a halt written after the move) it is renamed back, everything is kept and the
  tool exits 1 naming the differing files. A destination changed since the move is refused (exit 2). The destination name
  is checked again after the quarantine was removed: if it exists then, the tool exits 1 with `ROLLBACK_DEST_RECREATED`
  (what still exists is kept). migrate re-checks the old source path once more immediately before PASS.

Limit: writes to the old path after this tool exits are outside its reach. Precondition: Muse is idle (the lease-live
refusal); halt writers resolve the path from MUSE_HALT_FILE.

Exit codes: 0 PASS, 1 FAIL (copy/verify/rename error), 2 REFUSED.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path

from film_studio.paths import require_test_owned

TOOL_VERSION = "4"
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


ACL_REFUSAL_CODE = "MIGRATE_ACL_NOT_PRESERVED"
ACL_VERIFY_CODE = "ACL_VERIFY_FAILED"
_ACL_TIMEOUT_S = 1800


def _icacls_exe() -> str | None:
    return shutil.which("icacls") if os.name == "nt" else None


def _powershell_exe() -> str | None:
    return (shutil.which("powershell") or shutil.which("pwsh")) if os.name == "nt" else None


# One call per tree: root + every directory and file (`-Force`: hidden and system items too) -> JSON `[{rel, owner, dacl}]`.
# The structured .NET API returns the owner and the DACL (flags and ACEs in order) as separate SDDL strings, so no SDDL
# text is ever parsed here. `$ErrorActionPreference = 'Stop'` makes any unreadable item abort with a non-zero exit code.
_SDDL_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$root = [System.IO.Path]::GetFullPath($env:M3_ACL_ROOT).TrimEnd('\')
$items = New-Object System.Collections.ArrayList
function Add-Row($rel, $path) {
    $a = Get-Acl -LiteralPath $path
    $null = $items.Add([pscustomobject]@{
        rel = $rel
        owner = $a.GetSecurityDescriptorSddlForm('Owner')
        dacl = $a.GetSecurityDescriptorSddlForm('Access')
    })
}
Add-Row '.' $root
foreach ($p in Get-ChildItem -LiteralPath $root -Recurse -Force) {
    if (-not $p.FullName.StartsWith($root + '\', [System.StringComparison]::OrdinalIgnoreCase)) { throw 'path outside root' }
    Add-Row ($p.FullName.Substring($root.Length + 1).Replace('\', '/')) $p.FullName
}
ConvertTo-Json -InputObject @($items) -Compress
"""


def _sddl_map(root: Path) -> dict[str, tuple[str, str]]:
    """`{relative path: (owner SDDL, DACL SDDL)}` for `root` ('.') and everything below it, from ONE PowerShell call.

    Raises `Failed(ACL_VERIFY_FAILED ...)` on a missing PowerShell, a non-zero exit, a timeout, output that is not the
    expected JSON, an owner not starting with `O:` or a DACL not starting with `D:` (missing, empty or not a string) or a
    repeated path. The messages never contain descriptor text."""
    exe = _powershell_exe()
    if not exe:
        raise Failed(f"{ACL_VERIFY_CODE}: powershell is not available")
    env = dict(os.environ)
    # Windows PowerShell 5 cannot import the PowerShell 7 security module
    # inherited from some hosts. Resolve its own built-in Get-Acl instead.
    env.pop("PSMODULEPATH", None)
    env["M3_ACL_ROOT"] = str(root)
    encoded = base64.b64encode(_SDDL_SCRIPT.encode("utf-16-le")).decode("ascii")
    try:
        proc = subprocess.run([exe, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded], env=env,
                              capture_output=True, timeout=_ACL_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as exc:
        raise Failed(f"{ACL_VERIFY_CODE}: the ACL enumeration could not run ({type(exc).__name__})") from exc
    if proc.returncode != 0:
        raise Failed(f"{ACL_VERIFY_CODE}: the ACL enumeration exited with {proc.returncode}")
    try:
        rows = json.loads(proc.stdout.decode("utf-8-sig"))
    except (ValueError, UnicodeError) as exc:
        raise Failed(f"{ACL_VERIFY_CODE}: the ACL enumeration output is not JSON") from exc
    if not isinstance(rows, list) or not rows:
        raise Failed(f"{ACL_VERIFY_CODE}: the ACL enumeration is empty")
    result: dict[str, tuple[str, str]] = {}
    for row in rows:
        rel = row.get("rel") if isinstance(row, dict) else None
        owner = row.get("owner") if isinstance(row, dict) else None
        dacl = row.get("dacl") if isinstance(row, dict) else None
        if not isinstance(rel, str) or not rel:
            raise Failed(f"{ACL_VERIFY_CODE}: the ACL enumeration holds a malformed or empty entry")
        if not isinstance(owner, str) or not owner.startswith("O:") or not isinstance(dacl, str) or not dacl.startswith("D:"):
            raise Failed(f"{ACL_VERIFY_CODE}: the ACL enumeration holds an entry without a valid owner or DACL")
        if rel in result:
            raise Failed(f"{ACL_VERIFY_CODE}: the ACL enumeration repeats a path")
        result[rel] = (owner, dacl)
    return result


def _expected_rels(root: Path) -> set[str]:
    dirs, files = _walk(root)
    return {"."} | {_rel(p, root) for p in dirs + files}


def _acl_diff(source: Path, staging: Path) -> list[str]:
    """Problems found when comparing the owner + DACL of every path of the two trees; an empty list means verified equal.

    Fails closed: every expected path (root, directories, files of each tree) must be reported, no extra path may be
    reported, and every entry must carry an owner and a DACL (checked by `_sddl_map`); anything else is a problem entry (`ACL_VERIFY_FAILED ...`)."""
    try:
        trees = []
        for root in (source, staging):
            got, want = _sddl_map(root), _expected_rels(root)
            if set(got) != want:
                missing, extra = sorted(want - set(got)), sorted(set(got) - want)
                raise Failed(f"{ACL_VERIFY_CODE}: the ACL enumeration of a tree is not complete (missing="
                             f"{_names(missing, 5) or '-'}; extra={_names(extra, 5) or '-'})")
            trees.append(got)
    except (OSError, Refused, Failed) as exc:
        return [str(exc) if isinstance(exc, Failed) else f"{ACL_VERIFY_CODE}: the ACLs are unreadable"]
    left, right = trees
    if set(left) != set(right):
        return [f"{ACL_VERIFY_CODE}: the two trees do not hold the same paths ({_names(sorted(set(left) ^ set(right)), 5)})"]
    bad = []
    for rel in sorted(left):
        a, b = left[rel], right[rel]
        if a != b:
            bad.append(f"{rel} [{'owner' if a[0] != b[0] else 'DACL'}]")
    return bad


def _icacls_restore(source: Path, staging: Path) -> bool:
    """`icacls <src> /save` then `icacls <staging-parent> /restore`. The saved names start with the source directory's
    name; they are rewritten to the staging directory's name (it differs). Returns whether icacls reported success."""
    exe = _icacls_exe()
    if not exe:
        return False
    fd, aclfile = tempfile.mkstemp(prefix="m3_acl_", suffix=".txt")
    os.close(fd)
    try:
        saved = subprocess.run([exe, str(source), "/save", aclfile, "/T", "/C"], capture_output=True)
        if saved.returncode != 0:
            return False
        lines = Path(aclfile).read_bytes().decode("utf-16").splitlines(keepends=True)
        out = []
        for ln in lines:
            core = ln.rstrip("\r\n")
            if core and not re.match(r"^[DOGS]:", core):  # a name line (a descriptor line starts with `D:` / `S:` ...)
                head, sep, tail = core.partition("\\")
                if head == source.name:
                    ln = staging.name + sep + tail + ln[len(core):]
            out.append(ln)
        Path(aclfile).write_bytes("".join(out).encode("utf-16"))
        return subprocess.run([exe, str(staging.parent), "/restore", aclfile, "/C"],
                              capture_output=True).returncode == 0
    except (OSError, ValueError, UnicodeError):
        return False
    finally:
        try:
            os.unlink(aclfile)
        except OSError:
            pass


_DACL_PASSES = 3
_DACL_SECURITY_INFORMATION = 4
_SE_DACL_AUTO_INHERIT_BITS = 0x0500  # SE_DACL_AUTO_INHERIT_REQ | SE_DACL_AUTO_INHERITED


def _dacl_write(source: Path, staging: Path) -> bool:
    """Windows only: copy the source DACL of every differing path onto the staging tree with `SetFileSecurityW(DACL only)`.

    For accounts without SeRestorePrivilege: robocopy /COPY:S and `icacls /restore` fail on paths that carry explicit
    ACEs of foreign SIDs (Chromium's AppContainer capability SIDs), but the file owner may still write the DACL. Only the
    DACL is written, never the owner, group or SACL. The source DACL SDDL (from `_sddl_map`) is converted to a descriptor;
    when its flags hold `AI` the auto-inherit control bits are set first, else the kernel drops or adds the flag wrongly.
    Paths go root first, then by depth, then by name; up to 3 write passes, each re-reading the staging map and writing
    only the paths that still differ. Returns True only when a read finds nothing differing and no API call failed; any
    exception or API failure returns False (never raises; `_acl_diff` stays the gate). Nothing here logs descriptor text."""
    if os.name != "nt":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        adv = ctypes.WinDLL("advapi32", use_last_error=True)
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        convert = adv.ConvertStringSecurityDescriptorToSecurityDescriptorW
        convert.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.DWORD)]
        convert.restype = wintypes.BOOL
        set_control = adv.SetSecurityDescriptorControl
        set_control.argtypes = [ctypes.c_void_p, ctypes.c_ushort, ctypes.c_ushort]
        set_control.restype = wintypes.BOOL
        set_file_security = adv.SetFileSecurityW
        set_file_security.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_void_p]
        set_file_security.restype = wintypes.BOOL
        local_free = k32.LocalFree
        local_free.argtypes = [ctypes.c_void_p]
        local_free.restype = ctypes.c_void_p

        want = _sddl_map(source)
        for _ in range(_DACL_PASSES):
            have = _sddl_map(staging)
            if set(have) != set(want):
                return False
            todo = sorted((r for r in want if want[r][1] != have[r][1]), key=lambda r: (r != ".", r.count("/"), r))
            if not todo:
                return True
            for rel in todo:
                sddl = want[rel][1]
                flags = sddl[2:sddl.index("(")] if "(" in sddl else sddl[2:]
                sd = ctypes.c_void_p()
                if not convert(sddl, 1, ctypes.byref(sd), None):
                    return False
                try:
                    if "AI" in flags and not set_control(sd, _SE_DACL_AUTO_INHERIT_BITS, _SE_DACL_AUTO_INHERIT_BITS):
                        return False
                    target = staging if rel == "." else staging / rel
                    if not set_file_security(str(target), _DACL_SECURITY_INFORMATION, sd):
                        return False
                finally:
                    local_free(sd)
        have = _sddl_map(staging)
        return set(have) == set(want) and all(want[r][1] == have[r][1] for r in want)
    except Exception:  # noqa: BLE001 - never raises; the caller's `_acl_diff` decides
        return False


def _copy2_tree(source: Path, dest: Path, dirs: list[Path], files: list[Path]) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    for d in dirs:
        (dest / d.relative_to(source)).mkdir(parents=True, exist_ok=True)
    for f in files:
        shutil.copy2(f, dest / f.relative_to(source))
    for d in reversed(dirs):  # attributes of directories last, deepest first
        shutil.copystat(d, dest / d.relative_to(source))
    shutil.copystat(source, dest)


def _copy_tree(source: Path, staging: Path, dirs: list[Path], files: list[Path]) -> str:
    """Copy `source` into the not yet existing `staging`; returns the ACL method that worked.

    Labels: `robocopy | icacls | sddl-verified | dacl-write | posix-copystat`.
    Non-Windows: `shutil.copy2` (`posix-copystat`). Windows (plan section 1.4: ACLs must be preserved, no override):
    robocopy `/COPY:DATS`; if that fails or its DACLs differ, the data is copied (robocopy `/COPY:DAT`, else copy2) and
    the DACLs are applied with `icacls /save` + `/restore`. Either way the owner and the whole DACL of the root and of
    every directory and file of the staging tree must equal the source's, from a complete enumeration (when `icacls
    /restore` itself failed but everything is equal anyway, the method is recorded as `sddl-verified`). If differences
    remain, `_dacl_write` writes the source DACLs as the file owner (`dacl-write`) and the comparison is repeated;
    anything else is `MIGRATE_ACL_NOT_PRESERVED` (nothing is deleted)."""
    if os.name != "nt":
        _copy2_tree(source, staging, dirs, files)
        return "posix-copystat"
    exe = _robocopy_exe()
    if exe and _robocopy(exe, source, staging, "DATS") < 8 and not _acl_diff(source, staging):
        return "robocopy"
    if exe:
        if _robocopy(exe, source, staging, "DAT") >= 8:
            raise Failed("robocopy failed")
    else:
        _copy2_tree(source, staging, dirs, files)
    restored = _icacls_restore(source, staging)
    bad = _acl_diff(source, staging)
    if not bad:  # the comparison is the gate: equal DACLs everywhere, whichever way they got there
        return "icacls" if restored else "sddl-verified"
    if _dacl_write(source, staging):  # last method: the owner writes the DACL alone (no restore privilege needed)
        bad = _acl_diff(source, staging)
        if not bad:
            return "dacl-write"
    raise Failed(f"{ACL_REFUSAL_CODE}: none of robocopy /COPY:DATS, icacls /save + /restore and the owner DACL write could "
                 f"carry the security descriptors of this tree to the copy, or they could not be verified ({len(bad)} "
                 f"problem(s): {_names(bad, 5)}); section 1.4 requires them to be preserved, so the move is refused (run "
                 "it from an account that may write NTFS security)")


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


def _quarantine(path: Path, tag: str, name_from: Path | None = None) -> str:
    """Move `path` aside to `<name_from or path>.<tag>_<ts>` (an empty directory is simply removed: nothing to keep).
    Returns what happened, as text for the error message; never deletes data."""
    try:
        if path.is_dir() and not any(path.iterdir()):
            path.rmdir()
            return "the empty destination copy was removed"
        target = _unique_name(name_from or path, tag)
        os.rename(path, target)
        return f"the destination copy was kept as {target.name}"
    except OSError as exc:
        return f"the destination copy could NOT be moved aside ({type(exc).__name__}) and was left in place"


def _undo_move(source: Path, moved: Path, staging: Path, dest: Path, bad: list[str], recreated: bool) -> Failed:
    """The renamed backup differs from the verified copy (or the source path exists again): restore, quarantine."""
    restored = False
    if not recreated:
        try:
            os.rename(moved, source)
            restored = True
        except OSError:
            restored = False
    where = _quarantine(staging, "FAILED", name_from=dest)
    if recreated:
        return Failed("SOURCE_RECREATED_AFTER_RENAME: something wrote the source path again after it was renamed; "
                      f"{moved.name} is kept, {where}, nothing was deleted; escalate to the AFP Tech Lead")
    return Failed(f"POST_RENAME_VERIFY_FAILED: the renamed backup differs from the verified copy ({_names(bad)}); "
                  + ("the backup was renamed back to the source name" if restored else
                     f"the backup could NOT be renamed back and stays as {moved.name}")
                  + f"; {where}; nothing was deleted")


class _DestAppeared(Exception):
    def __init__(self, names: list[str]):
        super().__init__("the destination name exists")
        self.names = names


def _top_names(path: Path) -> list[str]:
    try:
        return sorted(p.name for p in path.iterdir()) if path.is_dir() else ["(not a directory)"]
    except OSError:
        return ["(unreadable)"]


def _publish(staging: Path, dest: Path) -> None:
    """Publish with a no-overwrite rename. An empty pre-created `dest` directory is removed first (`rmdir` only works on
    an empty directory, so no data can be lost). If the name exists right before the rename, or the rename fails and the
    name exists (Windows: the rename itself refuses to overwrite), `_DestAppeared` carries the names found there."""
    try:
        if dest.is_dir() and not any(dest.iterdir()):
            dest.rmdir()
    except OSError:
        pass
    if os.path.lexists(dest):
        raise _DestAppeared(_top_names(dest))
    try:
        os.rename(staging, dest)
    except OSError:
        if os.path.lexists(dest):
            raise _DestAppeared(_top_names(dest))
        raise


def _undo_blocked(source: Path, moved: Path, staging: Path, appeared: list[str] | None, err: str = "") -> Failed:
    """The publish could not happen: the backup goes back to the source name, the staging copy and whatever sits in the
    destination are kept untouched."""
    restored = False
    if not source.exists():
        try:
            os.rename(moved, source)
            restored = True
        except OSError:
            restored = False
    back = ("the backup was renamed back to the source name" if restored else
            f"the backup could NOT be renamed back and stays as {moved.name}")
    if appeared is not None:
        return Failed("MIGRATE_DEST_APPEARED: the destination name was created while the move ran (a halt writer?); it "
                      f"was not touched and holds: {_names(appeared)}; {back}; the verified copy is kept as "
                      f"{staging.name}; nothing was deleted; escalate to the AFP Tech Lead")
    return Failed(f"MIGRATE_PUBLISH_FAILED: the rename of the copy to the destination failed ({err}); {back}; the "
                  f"verified copy is kept as {staging.name}; nothing was deleted")


def _undo_published(source: Path, moved: Path, staging: Path, dest: Path, bad: list[str]) -> Failed:
    """After publishing, the destination differs from the source manifest (or the source path exists): undo both renames."""
    parts = []
    try:
        os.rename(dest, staging)
        parts.append(f"the published copy was renamed back to {staging.name}")
    except OSError as exc:
        parts.append(f"the published copy could NOT be renamed back ({type(exc).__name__}) and stays at the destination")
    if source.exists():
        parts.append(f"the source name exists again, so the backup stays as {moved.name}")
    else:
        try:
            os.rename(moved, source)
            parts.append("the backup was renamed back to the source name")
        except OSError as exc:
            parts.append(f"the backup could NOT be renamed back ({type(exc).__name__}) and stays as {moved.name}")
    return Failed(f"POST_PUBLISH_VERIFY_FAILED: the published destination differs from the source manifest "
                  f"({_names(bad)}); " + "; ".join(parts) + "; nothing was deleted")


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
        staging = dest.with_name(f"{dest.name}.STAGING_{_stamp()}")
        if os.path.lexists(staging):
            raise Refused(f"{staging.name} already exists; refusing to reuse the name")
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            acl_method = _copy_tree(source, staging, dirs, files)
            for f in files:
                want = _sha256_file(f)
                if _sha256_file(staging / f.relative_to(source)) != want:
                    raise Failed("sha256 mismatch between source and destination copy")
                manifest[_rel(f, source)] = want
            staged_files = _walk(staging)[1]
            if sorted(_rel(p, staging) for p in staged_files) != sorted(manifest):
                raise Failed("the destination copy's file set differs from the source")
            marker = {
                "source": str(source),
                "dest": str(dest),
                "moved_to": str(moved),
                "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "tool": "film_studio.data_migrate",
                "tool_version": TOOL_VERSION,
                "acl_method": acl_method,
                "verbatim_sha256": {name: manifest.get(name) for name in VERBATIM},
                "files": manifest,
            }
            (staging / MARKER_NAME).write_text(json.dumps(marker, indent=2, sort_keys=True), encoding="utf-8")
            marker_sha = _sha256_file(staging / MARKER_NAME)
            if moved.exists():
                raise Failed(f"{moved.name} appeared during the copy")
            if os.name == "nt":
                holder.release()  # Windows cannot rename a directory that has open handles inside it
            os.rename(source, moved)
        except Exception as exc:
            holder.release()
            where = _quarantine(staging, "FAILED", name_from=dest)
            detail = str(exc) if isinstance(exc, (Failed, Refused)) else f"{type(exc).__name__} during the move"
            raise Failed(f"{detail}; {where}; the source is untouched") from exc
        bad = _differing(moved, manifest)
        recreated = source.exists()
        if bad or recreated:
            raise _undo_move(source, moved, staging, dest, bad, recreated)
        try:
            _publish(staging, dest)
        except _DestAppeared as exc:
            raise _undo_blocked(source, moved, staging, exc.names) from exc
        except OSError as exc:
            raise _undo_blocked(source, moved, staging, None, type(exc).__name__) from exc
        bad = _differing(dest, {**manifest, MARKER_NAME: marker_sha})
        if source.exists():
            bad.append("(the source path exists again)")
        if bad:
            raise _undo_published(source, moved, staging, dest, bad)
    if os.path.lexists(source):  # last look, after the holder is gone and immediately before PASS
        raise Failed("MIGRATE_SOURCE_RECREATED: the old source path exists again (a halt writer?) right before the end; "
                     f"it holds: {_names(_top_names(source))}. The published destination and {moved.name} are kept, "
                     "nothing was deleted. The Owner must move any halt written there into the destination by hand; "
                     "this tool never writes or clears a halt")
    return {"mode": "migrate", "files": len(files), "bytes": total, "renamed_to": moved.name, "acl_method": acl_method}


def _dest_recreated(dest: Path, kept: str) -> Failed:
    try:
        names = sorted(_rel(p, dest) for p in _walk(dest)[1]) if dest.is_dir() else ["(not a directory)"]
    except (OSError, Refused):
        names = _top_names(dest)
    return Failed(f"ROLLBACK_DEST_RECREATED: the destination name exists again (a halt writer?); it holds: "
                  f"{_names(names)}. {kept} The Owner must move any halt written there into the restored source by hand; "
                  "this tool never writes or clears a halt")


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
        if os.path.lexists(dest):  # a halt writer recreated the destination name after the quarantine rename
            raise _dest_recreated(dest, f"The source was restored, {quarantine.name} and the recreated destination are both "
                                        "kept, nothing was deleted.")
        _rmtree(quarantine)
        if os.path.lexists(dest):  # ... or while the quarantine was being removed (it was verified equal to the backup)
            raise _dest_recreated(dest, f"The source was restored and {quarantine.name} was removed (it was verified equal "
                                        "to the backup); the recreated destination is kept.")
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
    if "acl_method" in res:
        extra += f" acl_method={res['acl_method']}"
    print(f"{res['mode'].upper()} PASS files={res['files']} bytes={res['bytes']}{extra}")
    if res["mode"] != "dry-run":
        print("NOTE: writes to the old path after this tool exits are outside its reach; precondition: Muse idle "
              "(lease-live refusal), halt writers resolve the path from MUSE_HALT_FILE")
    return EXIT_PASS


if __name__ == "__main__":
    raise SystemExit(main())
