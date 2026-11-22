"""AFP supervisor step: stop every running Muse lane (lane contract s11 'Accepted residual', s14 Round B).

There is no resident supervisor process: lane intake is the AFP step that runs after a lane exits. When that lane
reports ``HALT_PENDING_UNWRITTEN`` (its Muse halt could neither be published nor even leave a pending marker) the only
signal left is the AFP halt, which refuses new lane starts at the broker; the lanes that are already running are stopped
here. The window between the lane's exit and this stop-all is the accepted residual of s11.

``stop_all_muse_lanes`` never raises. Its default process lister and killer refuse under pytest, so no test can kill a
real process by accident; tests inject fakes.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from typing import Any, Callable, Iterable

REFUSED_UNDER_PYTEST = "refused under pytest"
LIST_TIMEOUT_S = 30.0
KILL_TIMEOUT_S = 30.0
_LANE_MODULE = "muse_studio.pool_runner"   # a Muse lane: `python -m muse_studio.pool_runner ... --batch-request <path>`
_BATCH_REQUEST_OPT = "--batch-request"
_NO_ARG_FLAGS = frozenset("bBdEhiIOPqsSuvVR")   # interpreter flags without a value; never c or m

ProcLister = Callable[[], "list[tuple[int, str]]"]
Killer = Callable[[int], Any]   # (ok, error) | bool | error text ("" = ok) | None (= ok)


class _Refused(RuntimeError):
    """The default lister / killer will not touch a process under pytest."""


def _under_pytest() -> bool:
    return bool(os.environ.get("PYTEST_CURRENT_TEST")) or "pytest" in sys.modules


def default_list_procs() -> list[tuple[int, str]]:
    """``[(pid, command line)]`` of every ``python.exe`` (PowerShell ``Get-CimInstance Win32_Process``)."""
    if _under_pytest():
        raise _Refused(REFUSED_UNDER_PYTEST)
    ps = ("Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
          "Select-Object ProcessId, CommandLine | ConvertTo-Json -Compress")
    proc = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=LIST_TIMEOUT_S,
                          check=False)
    if proc.returncode != 0:
        raise OSError(f"process listing exit {proc.returncode}: {proc.stderr.strip()[:150]}")
    text = proc.stdout.strip()
    if not text:
        return []
    data = json.loads(text)
    rows = [data] if isinstance(data, dict) else data
    return [(int(r["ProcessId"]), str(r.get("CommandLine") or "")) for r in rows if isinstance(r, dict)]


def default_kill(pid: int) -> tuple[bool, str]:
    """``taskkill /PID <pid> /T /F``: ``(ok, error)``."""
    if _under_pytest():
        return False, REFUSED_UNDER_PYTEST
    proc = subprocess.run(["taskkill", "/PID", str(int(pid)), "/T", "/F"], stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=KILL_TIMEOUT_S, check=False)
    if proc.returncode == 0:
        return True, ""
    return False, (proc.stderr.strip() or proc.stdout.strip() or f"taskkill exit {proc.returncode}")[:150]


def _split_command_line(command_line: str) -> list[str]:
    """Windows command line -> argv exactly as Windows (``CommandLineToArgvW``, the rule the C runtime and Python follow)
    splits it, so quoted / escaped text can never fake a ``-m`` token. Off Windows, or on any parsing doubt -> []
    (never a lane: a missed lane is the accepted residual, a wrong kill is not)."""
    text = command_line or ""
    if not text.strip() or sys.platform != "win32":
        return []
    try:
        import ctypes
        from ctypes import wintypes

        shell32, kernel32 = ctypes.windll.shell32, ctypes.windll.kernel32
        shell32.CommandLineToArgvW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int)]
        shell32.CommandLineToArgvW.restype = ctypes.POINTER(wintypes.LPWSTR)
        kernel32.LocalFree.argtypes = [wintypes.HLOCAL]
        kernel32.LocalFree.restype = wintypes.HLOCAL
        argc = ctypes.c_int(0)
        argv = shell32.CommandLineToArgvW(text, ctypes.byref(argc))
        if not argv:
            return []
        try:
            return [argv[i] for i in range(argc.value)]
        finally:
            kernel32.LocalFree(ctypes.cast(argv, wintypes.HLOCAL))
    except Exception:  # noqa: BLE001 - doubt is never a lane
        return []


def is_muse_lane(command_line: str) -> bool:
    """True only for ``<python> [interpreter options] -m muse_studio.pool_runner ... --batch-request ...``: the module
    run is exactly ``muse_studio.pool_runner`` (``-c`` code or a script path is never a lane) and a real
    ``--batch-request`` option follows it. Substrings in paths or other modules never match."""
    args = _split_command_line(command_line)
    skip = False
    for i, arg in enumerate(args[1:], start=1):
        if skip:            # the value of `-X opt` / `-W arg`
            skip = False
            continue
        if arg == "-m":
            rest = args[i + 2:]
            return (i + 1 < len(args) and args[i + 1].lower() == _LANE_MODULE
                    and any(a == _BATCH_REQUEST_OPT or a.startswith(_BATCH_REQUEST_OPT + "=") for a in rest))
        if arg in ("-X", "-W"):
            skip = True
            continue
        if len(arg) > 2 and arg[0] == "-" and arg[1] in "XW":
            continue        # attached value: -Xutf8 / -Wignore
        if len(arg) >= 2 and arg[0] == "-" and arg[1] != "-" and all(ch in _NO_ARG_FLAGS for ch in arg[1:]):
            continue        # allowlisted flag cluster (-B, -u, -IB ...)
        return False        # -c / -cCODE / -BcCODE / --, a script path or any unknown option: never a lane
    return False


def _kill_outcome(res: Any) -> tuple[bool, str]:
    if res is None or res is True:
        return True, ""
    if res is False:
        return False, "kill failed"
    if isinstance(res, tuple) and len(res) == 2:
        return bool(res[0]), str(res[1] or "")[:150]
    text = str(res)
    return (not text), text[:150]   # error text: empty = ok


def stop_all_muse_lanes(reason: str, *, list_procs: ProcLister | None = None, kill: Killer | None = None,
                        self_pids: Iterable[int] | None = None) -> dict[str, Any]:
    """Stop every Muse lane process. ``{"matched": [pids], "killed": [pids], "failed": [{pid, error}], "error": ""}``;
    never raises (a lister failure is ``error``). The current process and its parent are never stopped. ``reason`` is
    for the caller's record only (it is not logged here)."""
    out: dict[str, Any] = {"matched": [], "killed": [], "failed": [], "error": ""}
    protected = {int(p) for p in (self_pids if self_pids is not None else (os.getpid(), os.getppid()))}
    try:
        procs = (list_procs or default_list_procs)()
    except _Refused as exc:
        out["error"] = str(exc)
        return out
    except Exception as exc:   # noqa: BLE001 - a lister failure is reported, never raised
        out["error"] = f"{type(exc).__name__}: {exc}"[:200]
        return out
    out["matched"] = sorted({int(pid) for pid, cmd in procs if int(pid) not in protected and is_muse_lane(cmd)})
    for pid in out["matched"]:
        try:
            ok, err = _kill_outcome((kill or default_kill)(pid))
        except Exception as exc:   # noqa: BLE001
            ok, err = False, f"{type(exc).__name__}: {exc}"[:150]
        if ok:
            out["killed"].append(pid)
        else:
            out["failed"].append({"pid": pid, "error": err})
    return out
