"""One resolver for the machine-state locations (M3 plan section 1.4). Stdlib only."""
from __future__ import annotations

import os
from pathlib import Path


def _under_pytest() -> bool:
    return "PYTEST_CURRENT_TEST" in os.environ


def _resolve(env_name: str, default: Path) -> Path:
    raw = os.environ.get(env_name, "").strip()
    if raw:
        return Path(raw)
    if _under_pytest():
        raise RuntimeError(
            f"{env_name} is unset under pytest: refusing to fall back to the real default {default}; "
            f"point {env_name} at a scratch directory"
        )
    return default


def muse_data_dir() -> Path:
    r"""Muse secrets and runtime state: `MUSE_DATA_DIR`, else `%LOCALAPPDATA%\FilmStudio\muse-data`."""
    local = os.environ.get("LOCALAPPDATA", "").strip()
    base = Path(local) if local else Path.home() / "AppData" / "Local"
    return _resolve("MUSE_DATA_DIR", base / "FilmStudio" / "muse-data")


def afp_state_dir() -> Path:
    """AFP machine state (broker DB, production halt): `AFP_STATE_DIR`, else `~/.afp`."""
    return _resolve("AFP_STATE_DIR", Path.home() / ".afp")
