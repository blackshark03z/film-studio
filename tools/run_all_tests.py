#!/usr/bin/env python3
"""`studio test`: the one command that runs both suites (M3 plan section 5.1, 5.3, 5.4). Standard library only.

Order (sequential, never parallel: the AFP film lock and the shared state make a parallel pytest fail with FILM_BUSY):
  1. single-instance lock in the temp dir (a second runner refuses);
  2. lint: no `os.system`, `os.spawn*`, `os.exec*` in any test file (they would bypass the Popen guard of the plugin);
  3. canary snapshot: `os.stat` (mtime, size) of the real production files, NEVER opened, taken before the run;
  4. AFP suite `python -m pytest tests`, then Muse suite `python -m pytest src/muse_studio/tests` (the isolation plugin is
     loaded by `addopts` in the root pyproject.toml, so each suite is isolated; full output goes to log files);
  5. canary compare: the run FAILS when any canary changed (or cannot be stat-ed: only a confirmed absence is OK),
     even when both suites are green;
  6. one summary line per suite and an overall exit code (0 green, 1 failure, 2 usage/lint, 3 another runner is active).

Options: `--fast` (the targeted custody set of plan 5.4, no `timing` tests), `-k EXPR` (passed to both suites),
`--log-dir DIR`, `--allow-known-env-failures` (see KNOWN_ENV_FAILURES; off by default).
"""
from __future__ import annotations

import argparse
import ast
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

AFP_TESTS = "tests"
MUSE_TESTS = "src/muse_studio/tests"

# Plan 5.4: the targeted set that guards custody. S1 broker files, production halt, lane leases, the Muse rule tests.
FAST_AFP = ["tests/test_broker_s1.py", "tests/test_broker_lane_contract.py", "tests/test_production_halt.py",
            "tests/test_lease_exclusivity.py", "tests/test_isolation_guard.py"]
FAST_MUSE = [f"{MUSE_TESTS}/{name}" for name in (
    "test_lane_leases.py", "test_review6_fixes.py", "test_review7_fixes.py", "test_review9_fixes.py",
    "test_review11_fixes.py", "test_blocked_halt.py", "test_stop_all_r14.py", "test_stop_all_r15.py",
    "test_isolation_guard.py")]

# AFP tests that fail on this workstation for environmental reasons (a missing local file, not a code defect).
# Honoured ONLY with `--allow-known-env-failures`; by default every failure fails the run.
KNOWN_ENV_FAILURES = frozenset({
    "tests/test_defect_custody.py::test_real_film06_07_08_reviews_still_load_and_gate4_is_unchanged",
})

_FORBIDDEN_OS = re.compile(r"^(system|spawn\w*|exec\w*)$")
_SUMMARY_RE = re.compile(r"^=*\s*(?P<body>.*\b(?:passed|failed|error|errors|skipped|deselected|no tests ran)\b.*?)\s*=*$")


# ---- 1. single-instance lock ----------------------------------------------------------------------------------------
def acquire_lock(path: Path | None = None):
    """An OS lock on a file in the temp dir; it dies with the process. Returns the open handle, or None if taken."""
    path = path or Path(tempfile.gettempdir()) / "film_studio_run_all_tests.lock"
    handle = path.open("a+b")
    if path.stat().st_size == 0:
        handle.write(b"0")
        handle.flush()
    handle.seek(0)
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


# ---- 2. lint ----------------------------------------------------------------------------------------------------------
def test_files() -> list[Path]:
    out: list[Path] = []
    for rel in (AFP_TESTS, MUSE_TESTS):
        out.extend(p for p in sorted((REPO / rel).rglob("*.py")) if "__pycache__" not in p.parts)
    return out


def lint_test_file(path: Path) -> list[str]:
    """`os.system` / `os.spawn*` / `os.exec*` calls (or imports of them) in a test file."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
    except (SyntaxError, UnicodeDecodeError) as exc:
        return [f"{path}: cannot parse ({type(exc).__name__})"]
    bad: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "os" \
                and _FORBIDDEN_OS.match(node.attr):
            bad.append(f"{path.relative_to(REPO).as_posix()}:{node.lineno}: os.{node.attr}")
        elif isinstance(node, ast.ImportFrom) and node.module == "os" and node.level == 0:
            bad.extend(f"{path.relative_to(REPO).as_posix()}:{node.lineno}: from os import {a.name}"
                       for a in node.names if _FORBIDDEN_OS.match(a.name))
    return bad


def lint_tests() -> list[str]:
    bad: list[str] = []
    for path in test_files():
        bad.extend(lint_test_file(path))
    return bad


# ---- 3. canary --------------------------------------------------------------------------------------------------------
def muse_default_data_dir() -> Path:
    """Muse's own `default_data_dir()` semantics, replicated import-free: `%LOCALAPPDATA%/FilmStudio/muse-data` when
    LOCALAPPDATA is set and absolute, else `~/.film-studio/muse-data`."""
    local = os.environ.get("LOCALAPPDATA", "").strip()
    if local and Path(local).is_absolute():
        return Path(local) / "FilmStudio" / "muse-data"
    return Path.home() / ".film-studio" / "muse-data"


def canary_paths() -> list[Path]:
    """The real production files, computed from the defaults (and from the runner's own env overrides, which may name the
    real ones). Never opened: only stat / directory listing."""
    from film_studio.paths import default_afp_state_dir

    state_dirs = [default_afp_state_dir()]
    data_dirs = [muse_default_data_dir()]
    if os.environ.get("AFP_STATE_DIR", "").strip():
        state_dirs.append(Path(os.environ["AFP_STATE_DIR"]))
    if os.environ.get("MUSE_DATA_DIR", "").strip():
        data_dirs.append(Path(os.environ["MUSE_DATA_DIR"]))
    paths: list[Path] = []
    for s in state_dirs:
        paths += [s / "production_halt.json", s / "halt_pending", s / "lease_pool.sqlite3", s / "allocator_owner.json"]
    for d in data_dirs:
        paths += [d / "muse_halt.json", d / "lane_leases.json"]
    for env in ("AFP_HALT_FILE", "MUSE_HALT_FILE", "MUSE_LEASES_FILE"):
        if os.environ.get(env, "").strip():
            paths.append(Path(os.environ[env]))
    seen: set[str] = set()
    unique: list[Path] = []
    for p in paths:
        key = os.path.normcase(str(p))
        if key not in seen:
            seen.add(key)
            unique.append(p)
    return unique


_ABSENT = (FileNotFoundError, NotADirectoryError)  # the only errors that confirm a path is absent
_ERROR_PREFIX = "error:"


def snapshot(paths: list[Path]) -> dict[str, str]:
    """stat (and, for a directory, a listing) of each path; never opens a file. Any error other than confirmed absence is
    recorded as `error:<ClassName>` and the run fails on it (see `snapshot_errors`): it must never compare equal."""
    snap: dict[str, str] = {}
    for p in paths:
        try:
            st = os.stat(p)
        except _ABSENT:
            snap[str(p)] = "absent"
            continue
        except Exception as exc:  # PermissionError, other OSError, ValueError (bad path), ...
            snap[str(p)] = f"{_ERROR_PREFIX}{type(exc).__name__}"
            continue
        if stat.S_ISDIR(st.st_mode):
            try:
                entries = sorted(os.listdir(p))
            except _ABSENT:
                snap[str(p)] = "absent"
                continue
            except Exception as exc:
                snap[str(p)] = f"{_ERROR_PREFIX}listdir:{type(exc).__name__}"
                continue
            snap[str(p)] = f"dir mtime_ns={st.st_mtime_ns} entries={entries}"
        else:
            snap[str(p)] = f"file mtime_ns={st.st_mtime_ns} size={st.st_size}"
    return snap


def snapshot_errors(snap: dict[str, str]) -> list[str]:
    """One line per path that could not be verified (path + error class)."""
    return [f"{k}: {v[len(_ERROR_PREFIX):]}" for k, v in sorted(snap.items()) if v.startswith(_ERROR_PREFIX)]


def canary_changes(before: dict[str, str], after: dict[str, str]) -> list[str]:
    return [f"{k}: {before.get(k)} -> {after.get(k)}" for k in sorted(set(before) | set(after))
            if before.get(k) != after.get(k)]


# ---- 4. suites --------------------------------------------------------------------------------------------------------
def pytest_args(targets: list[str], fast: bool, k: str | None) -> list[str]:
    args = [sys.executable, "-m", "pytest", *targets, "-q", "-rfE", "-p", "no:cacheprovider"]
    if fast:
        args += ["-m", "not timing"]
    if k:
        args += ["-k", k]
    return args


def run_suite(name: str, targets: list[str], fast: bool, k: str | None, log: Path) -> dict:
    started = time.monotonic()
    with log.open("wb") as fh:
        rc = subprocess.run(pytest_args(targets, fast, k), cwd=str(REPO), stdout=fh, stderr=subprocess.STDOUT).returncode
    text = log.read_text(encoding="utf-8", errors="replace")
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    summary = next((m.group("body") for ln in reversed(lines) if (m := _SUMMARY_RE.match(ln))), "no pytest summary line")
    failed = sorted({re.split(r"\s+-\s+", ln[len("FAILED "):], maxsplit=1)[0].replace("\\", "/")
                     for ln in lines if ln.startswith("FAILED ")})
    errors = sorted({ln[len("ERROR "):].split(" - ")[0] for ln in lines if ln.startswith("ERROR ")})
    return {"name": name, "rc": rc, "summary": summary, "failed": failed, "errors": errors, "log": log,
            "seconds": time.monotonic() - started}


def judge(result: dict, allow_known: bool, selective: bool) -> str:
    """'ok' | 'known-env' | 'fail'."""
    rc = result["rc"]
    if rc == 0:
        return "ok"
    if rc == 5 and selective:
        return "ok"  # nothing selected in this suite (-k / --fast)
    if allow_known and rc == 1 and result["failed"] and not result["errors"] \
            and all(f in KNOWN_ENV_FAILURES for f in result["failed"]):
        return "known-env"
    return "fail"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="studio test", description=__doc__.split("\n\n")[0])
    parser.add_argument("--fast", action="store_true", help="the targeted custody set (plan 5.4), without `timing` tests")
    parser.add_argument("-k", dest="k", default=None, help="pytest -k expression, applied to both suites")
    parser.add_argument("--log-dir", type=Path, default=None, help="where the full suite output goes")
    parser.add_argument("--allow-known-env-failures", action="store_true",
                        help="do not fail the run when the only failures are the known environmental AFP ones")
    args = parser.parse_args(argv)

    lock = acquire_lock()
    if lock is None:
        print("run_all_tests: another runner is active (lock in the temp dir); refusing to start a second one",
              file=sys.stderr)
        return 3

    bad = lint_tests()
    if bad:
        print(f"LINT FAIL: {len(bad)} forbidden os.system/os.spawn*/os.exec* use(s) in test files (first 10):",
              file=sys.stderr)
        for line in bad[:10]:
            print(f"  {line}", file=sys.stderr)
        return 2

    try:
        from tools import repo_hygiene_lint as _hygiene
    except ImportError:
        import repo_hygiene_lint as _hygiene
    hygiene_bad = _hygiene.run_all(REPO)
    if hygiene_bad:
        print(f"HYGIENE LINT FAIL ({len(hygiene_bad)}):", file=sys.stderr)
        for line in hygiene_bad[:10]:
            print(f"  {line}", file=sys.stderr)
        return 2

    log_dir = args.log_dir or Path(tempfile.gettempdir()) / "film_studio_test_logs" / datetime.now().strftime("%Y%m%d-%H%M%S")
    log_dir.mkdir(parents=True, exist_ok=True)
    canaries = canary_paths()
    before = snapshot(canaries)
    unreadable = snapshot_errors(before)
    if unreadable:
        print(f"CANARY UNREADABLE ({len(unreadable)}): cannot verify the production files before the run; the run FAILS",
              file=sys.stderr)
        for line in unreadable:
            print(f"  {line}", file=sys.stderr)
        return 1
    print(f"canary: {len(canaries)} production path(s) recorded (stat only); logs in {log_dir}")

    selective = args.fast or bool(args.k)
    suites = [("AFP", FAST_AFP if args.fast else [AFP_TESTS], log_dir / "afp.log"),
              ("MUSE", FAST_MUSE if args.fast else [MUSE_TESTS], log_dir / "muse.log")]
    verdicts: list[str] = []
    for name, targets, log in suites:
        result = run_suite(name, targets, args.fast, args.k, log)
        verdict = judge(result, args.allow_known_env_failures, selective)
        verdicts.append(verdict)
        extra = ""
        if result["failed"]:
            extra = f" failed={len(result['failed'])}"
        print(f"{name:<5} {verdict.upper():<9} rc={result['rc']} {result['summary']}{extra} ({result['seconds']:.0f}s) log={log}")
        if verdict == "fail":
            for item in (result["failed"] + result["errors"])[:10]:
                print(f"      {item}")
        elif verdict == "known-env":
            for item in result["failed"]:
                print(f"      known-env: {item}")

    after = snapshot(canaries)
    unreadable = snapshot_errors(after)
    if unreadable:
        print(f"CANARY UNREADABLE ({len(unreadable)}): cannot verify the production files after the run; the run FAILS",
              file=sys.stderr)
        for line in unreadable:
            print(f"  {line}", file=sys.stderr)
    changed = canary_changes(before, after)
    if changed:
        print(f"CANARY CHANGED ({len(changed)}): a test touched a production file; the run FAILS", file=sys.stderr)
        for line in changed:
            print(f"  {line}", file=sys.stderr)
    else:
        print("canary: unchanged")

    ok = not changed and not unreadable and all(v in ("ok", "known-env") for v in verdicts)
    print("RESULT: " + ("GREEN" if ok else "FAILED"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
