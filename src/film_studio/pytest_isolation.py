"""Shared pytest isolation plugin for the AFP and Muse suites (M3 plan section 5.2, lesson L37).

Load it with `-p film_studio.pytest_isolation` (the root `pyproject.toml` does it through `addopts`). It runs at IMPORT
time, before any conftest or test module is collected:

1. creates one test root (a session temp dir) and exports `FILM_STUDIO_TEST_ROOT=<root>`;
2. points `AFP_STATE_DIR`, `AFP_HALT_FILE`, `MUSE_DATA_DIR`, `MUSE_HALT_FILE` and `MUSE_LEASES_FILE` inside it, and pops
   `STUDIO_LANE_MODE` / `STUDIO_RUNTIME_MANIFEST`;
3. wraps `subprocess.Popen.__init__`: whatever `env` a test passes (`None`, `{}`, a scrubbed dict), the child gets the
   root and the five paths, overriding any value that points outside the root;
4. keeps `pytest`'s `tmp_path` and `tempfile` inside the root (a path from `tmp_path` is "owned" by the test);
5. writes the test marker `MIGRATED_FROM.json` (`{"test": true}`) into the session `MUSE_DATA_DIR` (M3 Pre-send gate H1);
   a test that needs the missing-marker case removes it from its own data dir;
6. an autouse fixture repoints the per-test paths (AFP state + halt, Muse halt, leases) and resets the in-memory halt of
   both Muse module identities (`core.send_halt`, `muse_studio.core.send_halt`) when they are imported.

`film_studio.paths.require_test_owned` (and its Muse copy) then refuse every resolved path outside the root.

`MUSE_TEST_DATA_DIR` (test-only, Step 4) keeps its refusals (absolute; not, nor inside, the default Muse data dir, the default AFP state dir or the
`MUSE_DATA_DIR` / `AFP_STATE_DIR` present at import; holds no
`accounts.json` / `lane_leases.json`); it now chooses WHERE the test root is created (its parent dir) instead of being
the data dir itself, so that every path still lies inside the root.

Stdlib + pytest only; it imports no Muse module.
"""
from __future__ import annotations

import atexit
import itertools
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from film_studio.paths import TEST_ROOT_ENV, default_afp_state_dir, default_muse_data_dir

PATH_ENVS = ("AFP_STATE_DIR", "AFP_HALT_FILE", "MUSE_DATA_DIR", "MUSE_HALT_FILE", "MUSE_LEASES_FILE")
_POPPED_ENVS = ("STUDIO_LANE_MODE", "STUDIO_RUNTIME_MANIFEST")
# The data/state dirs the environment named BEFORE this plugin overwrites them (read once, at import).
_PRE_PLUGIN_STATE = tuple(v for v in (os.environ.get(n, "").strip() for n in ("MUSE_DATA_DIR", "AFP_STATE_DIR")) if v)


def _inside(value: str | os.PathLike[str], root: Path) -> bool:
    try:
        resolved = Path(value).absolute().resolve(strict=False)
    except (OSError, ValueError):
        return False
    key = os.path.normcase
    return key(str(resolved)) == key(str(root)) or any(key(str(p)) == key(str(root)) for p in resolved.parents)


def _protected_dirs() -> list[Path]:
    """Production Muse data / AFP state dirs a test root must never be created in or under."""
    dirs = [default_muse_data_dir(), default_afp_state_dir(), Path.home() / ".film-studio" / "muse-data"]
    dirs += [Path(v).expanduser() for v in _PRE_PLUGIN_STATE]
    return dirs


def _protected_location(td: Path) -> str | None:
    """The protected dir `td` equals or lies inside (a descendant such as `<muse-data>/profiles` counts), else None."""
    try:
        target = td.absolute().resolve(strict=False)
    except (OSError, ValueError):
        return "unresolvable path"
    key = os.path.normcase
    for base in _protected_dirs():
        try:
            resolved = base.absolute().resolve(strict=False)
        except (OSError, ValueError):
            continue
        if key(str(target)) == key(str(resolved)) or any(key(str(q)) == key(str(resolved)) for q in target.parents):
            return str(resolved)
    return None


def _test_parent_dir() -> Path | None:
    """`MUSE_TEST_DATA_DIR`, when given and acceptable; None = the system temp dir."""
    raw = os.environ.get("MUSE_TEST_DATA_DIR", "").strip()
    if not raw:
        return None
    td = Path(raw).expanduser()
    bad = None
    if not td.is_absolute():
        bad = "is not absolute"
    elif (protected := _protected_location(td)):
        bad = f"is, or lies inside, a production data/state dir ({protected})"
    elif (td / "accounts.json").exists() or (td / "lane_leases.json").exists():
        bad = "already contains accounts.json or lane_leases.json"
    if bad:
        raise pytest.UsageError(f"MUSE_TEST_DATA_DIR {bad}; refusing to run the tests against it")
    td.mkdir(parents=True, exist_ok=True)
    return td


def _session_paths(root: Path) -> dict[str, Path]:
    s = root / "session"
    return {
        "AFP_STATE_DIR": s / "afp",
        "AFP_HALT_FILE": s / "afp" / "production_halt.json",
        "MUSE_DATA_DIR": s / "muse_data",
        "MUSE_HALT_FILE": s / "muse_halt" / "muse_halt.json",
        "MUSE_LEASES_FILE": s / "leases" / "lane_leases.json",
    }


def _create_root() -> tuple[Path, dict[str, Path]]:
    parent = _test_parent_dir()
    root = Path(tempfile.mkdtemp(prefix="film_studio_test_", dir=str(parent) if parent else None)).resolve()
    paths = _session_paths(root)
    for p in paths.values():
        (p if p.suffix == "" else p.parent).mkdir(parents=True, exist_ok=True)
    (root / "tmp").mkdir(exist_ok=True)
    # M3 Pre-send gate H1: pool_runner and lane exit 7 without `<MUSE_DATA_DIR>/MIGRATED_FROM.json`; tests get a marker.
    (paths["MUSE_DATA_DIR"] / "MIGRATED_FROM.json").write_text('{"test": true}', encoding="utf-8")
    atexit.register(shutil.rmtree, str(root), True)
    return root, paths


ROOT, SESSION_PATHS = _create_root()
os.environ[TEST_ROOT_ENV] = str(ROOT)
for _name, _path in SESSION_PATHS.items():
    os.environ[_name] = str(_path)
for _name in _POPPED_ENVS:
    os.environ.pop(_name, None)
# L59: the LOW_DISK preflight must not make a test depend on the host's free space; tests of it set their own value.
os.environ["AFP_MIN_FREE_GB"] = "0"
# Even `tempfile.mkdtemp()` in a test lands inside the root (a path made that way is "owned").
tempfile.tempdir = str(ROOT / "tmp")


def _guarded_env(env):
    """The child environment with the root and the five paths forced inside the root. A value already inside the root is
    kept (a test may legitimately point a child at its own scratch dir); anything else is replaced."""
    base = dict(os.environ) if env is None else dict(env)
    if os.name == "nt":  # env names are case-insensitive there
        wanted = {TEST_ROOT_ENV.upper(), *PATH_ENVS}
        for key in [k for k in base if isinstance(k, str) and k.upper() in wanted]:
            if key != key.upper():
                base[key.upper()] = base.pop(key)
    base[TEST_ROOT_ENV] = str(ROOT)
    for name in PATH_ENVS:
        value = base.get(name)
        if not value or not _inside(value, ROOT):
            current = os.environ.get(name)
            base[name] = current if current and _inside(current, ROOT) else str(SESSION_PATHS[name])
    return base


def _install_popen_guard() -> None:
    original = subprocess.Popen.__init__
    if getattr(original, "_film_studio_guard", False):
        return

    def __init__(self, *args, **kwargs):
        # Popen(args, bufsize, executable, stdin, stdout, stderr, preexec_fn, close_fds, shell, cwd, env, ...)
        if len(args) > 10:
            args = (*args[:10], _guarded_env(args[10]), *args[11:])
        else:
            kwargs["env"] = _guarded_env(kwargs.get("env"))
        return original(self, *args, **kwargs)

    __init__._film_studio_guard = True  # type: ignore[attr-defined]
    __init__.__wrapped__ = original  # type: ignore[attr-defined]
    subprocess.Popen.__init__ = __init__  # type: ignore[method-assign]


_install_popen_guard()
_COUNTER = itertools.count(1)


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config):
    # `tmp_path` / `tmp_path_factory` live inside the root too, so a test that hands a tmp dir to a resolver is "owned".
    config.option.basetemp = str(ROOT / "pytest-tmp")


def _reset_halt_memory() -> None:
    for name in ("core.send_halt", "muse_studio.core.send_halt"):
        mod = sys.modules.get(name)
        if mod is not None:
            if hasattr(mod, "_reset_memory"):
                mod._reset_memory()
            if hasattr(mod, "set_lane_id"):
                mod.set_lane_id(None)


@pytest.fixture(autouse=True)
def _film_studio_isolation():
    """Per-test AFP state/halt, Muse halt and lane leases inside the root (`MUSE_DATA_DIR` stays at the session value:
    the Muse modules freeze `DATA_DIR` at import).

    Uses its OWN MonkeyPatch, never the test's: a test that calls `monkeypatch.undo()` mid-test (several do, to drop one
    patch) must not also drop the isolation, or the rest of that test reads and writes the process-wide session paths,
    which earlier tests of the same run have already dirtied (a test that passes alone then fails in a wide run)."""
    base = ROOT / "t" / str(next(_COUNTER))
    afp, halt, leases = base / "afp", base / "halt", base / "leases"
    for d in (afp, halt, leases):
        d.mkdir(parents=True, exist_ok=True)
    mp = pytest.MonkeyPatch()
    mp.setenv(TEST_ROOT_ENV, str(ROOT))
    mp.setenv("AFP_STATE_DIR", str(afp))
    mp.setenv("AFP_HALT_FILE", str(afp / "production_halt.json"))
    mp.setenv("MUSE_DATA_DIR", str(SESSION_PATHS["MUSE_DATA_DIR"]))
    mp.setenv("MUSE_HALT_FILE", str(halt / "muse_halt.json"))
    mp.setenv("MUSE_LEASES_FILE", str(leases / "lane_leases.json"))
    for name in _POPPED_ENVS:
        mp.delenv(name, raising=False)
    _reset_halt_memory()
    try:
        yield
    finally:
        mp.undo()
        _reset_halt_memory()
