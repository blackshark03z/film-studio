"""Orphan-browser cleanup for ONE leased Chrome profile.

A crashed run can leave a headless Playwright chrome.exe holding `profiles/<account_id>`, and the next launch on that
user-data-dir then fails. This module kills only that orphan, and only for a profile whose lease the caller already
verified. It is never a profile sweep: other lanes' browsers, a visible login window and the Owner's personal Chrome
are never candidates.
"""

import logging
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

# Playwright's default headless Chromium is the separate headless-shell binary; headed/channel launches use chrome.exe.
_BROWSER_EXES = frozenset({"chrome.exe", "chrome-headless-shell.exe"})

# One tab-separated row per process. Fields are joined with [char]9 (a real TAB): inside a single-quoted PowerShell
# string a backtick escape such as `t stays literal, so it must not be used here.
_PS_ROW = (
    "ForEach-Object { @($_.ProcessId, $_.ParentProcessId, $_.Name, "
    "(([string]$_.CommandLine) -replace '[\\r\\n\\t]+', ' ')) -join [char]9 }"
)
# UTF-8 stdout so non-ASCII profile paths decode exactly (the default is the console code page).
_PS_LIST = "[Console]::OutputEncoding = [Text.Encoding]::UTF8; Get-CimInstance Win32_Process | " + _PS_ROW


@dataclass(frozen=True)
class ProcInfo:
    pid: int
    ppid: int
    name: str
    cmdline: str


def extract_user_data_dir(cmdline: str) -> Optional[str]:
    """Value of `--user-data-dir=<path>`: unquoted, `--user-data-dir="<path>"` or `"--user-data-dir=<path>"`."""
    if not cmdline:
        return None
    key = "--user-data-dir="
    idx = cmdline.find(key)
    while idx != -1 and idx > 0 and cmdline[idx - 1] not in ' 	"':
        idx = cmdline.find(key, idx + 1)
    if idx == -1:
        return None
    rest = cmdline[idx + len(key):]
    if rest.startswith('"'):
        end = rest.find('"', 1)
        value = rest[1:] if end == -1 else rest[1:end]
    elif idx > 0 and cmdline[idx - 1] == '"':
        end = rest.find('"')  # the whole argument is quoted
        value = rest if end == -1 else rest[:end]
    else:
        cut = [rest.find(ch) for ch in (" ", "	") if rest.find(ch) != -1]
        value = rest[:min(cut)] if cut else rest
    return value.strip() or None


def parse_process_rows(text: str) -> List[ProcInfo]:
    """Parse `_PS_ROW` output: `pid<TAB>ppid<TAB>name<TAB>cmdline` per line; malformed lines are skipped."""
    out: List[ProcInfo] = []
    for line in (text or "").splitlines():
        parts = line.rstrip("\r\n").split("\t", 3)
        if len(parts) < 3:
            continue
        try:
            pid, ppid = int(parts[0]), int(parts[1])
        except ValueError:
            continue
        out.append(ProcInfo(pid=pid, ppid=ppid, name=parts[2], cmdline=parts[3] if len(parts) > 3 else ""))
    return out


def list_processes() -> List[ProcInfo]:
    """Snapshot of running processes (Windows only; read-only). Any failure -> []."""
    if sys.platform != "win32":
        return []
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", _PS_LIST],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            stdin=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode != 0:
            return []
        return parse_process_rows(proc.stdout)
    except Exception:
        return []


def _taskkill(pid: int) -> bool:
    """Kill one process tree. True on exit code 0."""
    try:
        proc = subprocess.run(
            ["taskkill", "/PID", str(int(pid)), "/T", "/F"],
            capture_output=True,
            timeout=15,
            stdin=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return proc.returncode == 0
    except Exception:
        return False


def _norm_path(value: str) -> str:
    try:
        return os.path.normcase(str(Path(value).resolve()))
    except Exception:
        return os.path.normcase(os.path.normpath(value))


def _is_descendant(pid: int, ancestor: int, parent_of: Dict[int, int]) -> bool:
    """True when `ancestor` is on the ppid chain of `pid` (cycle- and length-guarded)."""
    seen = set()
    cur = parent_of.get(pid)
    for _ in range(64):
        if cur is None or cur in seen:
            return False
        if cur == ancestor:
            return True
        seen.add(cur)
        cur = parent_of.get(cur)
    return False


def find_orphan_browsers(profile_dir: Path, procs: List[ProcInfo], *, self_pid: int) -> List[ProcInfo]:
    """Headless Playwright browser roots bound to exactly `profile_dir` whose launching parent is gone.

    A real orphan is a browser whose Playwright driver / runner has exited. A root whose parent pid is still in the
    snapshot belongs to a live runner (our own, or another lane still collecting a result) and is never chosen. A
    reused parent pid only ever makes this refuse (fail safe)."""
    target = _norm_path(str(profile_dir))
    parent_of = {p.pid: p.ppid for p in procs}
    alive = set(parent_of)
    found: List[ProcInfo] = []
    for p in procs:
        if (p.name or "").lower() not in _BROWSER_EXES:
            continue
        cmd = p.cmdline or ""
        if "--type=" in cmd:
            continue
        udd = extract_user_data_dir(cmd)
        if not udd or _norm_path(udd) != target:
            continue
        if "--remote-debugging-pipe" not in cmd:
            continue
        if "--headless" not in cmd:
            continue
        if p.pid == self_pid or _is_descendant(p.pid, self_pid, parent_of):
            continue
        if p.ppid in alive:  # launching driver/runner still running: not abandoned
            continue
        found.append(p)
    return found


def kill_orphan_profile_chrome(
    profile_dir: Path,
    *,
    profiles_root: Path,
    owner_check: Callable[[], bool],
    list_fn: Optional[Callable[[], List[ProcInfo]]] = None,
    kill_fn: Optional[Callable[[int], bool]] = None,
    self_pid: Optional[int] = None,
) -> int:
    """Kill the orphan headless browser(s) of one leased profile; returns how many were killed.

    `owner_check()` must return True (this process holds the profile's lease) before the process listing and again
    right before every kill; a False, non-bool or raising check refuses / stops. `profile_dir` must be a direct child
    of `profiles_root`.
    """
    def owned() -> bool:
        try:
            return callable(owner_check) and owner_check() is True
        except Exception:
            return False

    if not owned():
        raise PermissionError("orphan cleanup requires a verified lease on the profile")
    profile = Path(profile_dir).resolve()
    root = Path(profiles_root).resolve()
    if profile.parent != root:
        raise ValueError("profile_dir must be a direct child of profiles_root")
    procs = (list_fn or list_processes)()
    me = os.getpid() if self_pid is None else self_pid
    kill = kill_fn or _taskkill
    killed = 0
    for p in find_orphan_browsers(profile, procs, self_pid=me):
        if not owned():
            logger.info("orphan cleanup stopped: lease no longer held for profile=%s", profile.name)
            break
        if kill(p.pid):
            killed += 1
            logger.info("killed orphan headless chrome pid=%s profile=%s", p.pid, profile.name)
    return killed
