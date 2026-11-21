"""One resolver for the machine-state locations (M3 plan section 1.4). Stdlib only."""
from __future__ import annotations

import os
from pathlib import Path


TEST_ROOT_ENV = "FILM_STUDIO_TEST_ROOT"


def require_test_owned(path: "os.PathLike[str] | str") -> Path:
    """Test-root guard (M3 plan section 5.2). Returns `path` unchanged unless `FILM_STUDIO_TEST_ROOT` is set; then the
    resolved path must lie inside that root (`RuntimeError` otherwise) and the RESOLVED absolute path is returned. It validates the destination, not the
    default, so a non-default production path (a typo, an old path, an override) is refused too.

    Stdlib only. `muse_studio.core.data_dir` carries an inline copy (Muse must not import this package); keep the
    two in lockstep."""
    path = Path(path)
    raw = os.environ.get(TEST_ROOT_ENV, "").strip()
    if not raw:
        return path
    root = Path(raw).resolve(strict=False)
    resolved = path.absolute().resolve(strict=False)
    if os.path.normcase(str(resolved)) != os.path.normcase(str(root)) and not any(
            os.path.normcase(str(parent)) == os.path.normcase(str(root)) for parent in resolved.parents):
        raise RuntimeError(f"test isolation: {path} is outside the test root {root}; refusing to touch it")
    return resolved  # absolute: a later cwd change cannot redirect a relative path


def _under_pytest() -> bool:
    return "PYTEST_CURRENT_TEST" in os.environ


def _resolve(env_name: str, default: Path) -> Path:
    raw = os.environ.get(env_name, "").strip()
    if raw:
        return require_test_owned(Path(raw))
    if _under_pytest():
        raise RuntimeError(
            f"{env_name} is unset under pytest: refusing to fall back to the real default {default}; "
            f"point {env_name} at a scratch directory"
        )
    return require_test_owned(default)


def default_muse_data_dir() -> Path:
    r"""The production default (no env override, nothing created); identical to
    `muse_studio.core.data_dir.default_data_dir()` in every environment (Film Studio must not import Muse, so this is an
    inline copy; `tests/test_m3_data_migrate.py` compares the two): `%LOCALAPPDATA%\FilmStudio\muse-data` (the variable
    must be absolute, else `ValueError`), and `~/.film-studio/muse-data` when `LOCALAPPDATA` is unset or blank."""
    local = os.environ.get("LOCALAPPDATA", "").strip()
    if local:
        if not Path(local).is_absolute():
            raise ValueError(
                f"LOCALAPPDATA must be an absolute path (got {local!r}); refusing to resolve against the cwd")
        return Path(local) / "FilmStudio" / "muse-data"
    return Path.home() / ".film-studio" / "muse-data"


def default_afp_state_dir() -> Path:
    """The production default, `~/.afp` (no env override, nothing created)."""
    return Path.home() / ".afp"


def muse_data_dir() -> Path:
    r"""Muse secrets and runtime state: `MUSE_DATA_DIR`, else `%LOCALAPPDATA%\FilmStudio\muse-data`."""
    raw = os.environ.get("MUSE_DATA_DIR", "").strip()
    if raw:  # same rule as Muse's `resolve_data_dir`: expand `~`, then absolute or refuse (never the cwd)
        path = Path(raw).expanduser()
        if not path.is_absolute():
            raise ValueError(f"MUSE_DATA_DIR must be an absolute path (got {raw!r}); refusing to resolve against the cwd")
        return require_test_owned(path)
    return _resolve("MUSE_DATA_DIR", default_muse_data_dir())


def afp_state_dir() -> Path:
    """AFP machine state (broker DB, production halt): `AFP_STATE_DIR`, else `~/.afp`."""
    return _resolve("AFP_STATE_DIR", default_afp_state_dir())


def machine_muse_halt_file() -> Path:
    """The one machine-wide Muse halt file, as an absolute resolved path (M3 plan section 1.4, Pre-send gate H1):
    `MUSE_HALT_FILE` if set, else `<MUSE_DATA_DIR>/muse_halt.json`. The AFP CLI exports it so every child process
    (lane, runtime tree, broker) inherits the same value. Guarded by `require_test_owned`; nothing is created."""
    raw = os.environ.get("MUSE_HALT_FILE", "").strip()
    if raw and not Path(raw).is_absolute():  # Muse reads the variable verbatim (no `~` expansion): only an absolute
        raise ValueError(  # value means the same file to both, so anything else is refused
            f"MUSE_HALT_FILE must be an absolute path (got {raw!r}); refusing to resolve against the cwd")
    path = Path(raw) if raw else muse_data_dir() / "muse_halt.json"
    return require_test_owned(path).absolute().resolve(strict=False)
