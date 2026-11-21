"""Where Muse runtime state lives (M3 step 4a, plan section 1.4).

`MUSE_DATA_DIR` if set; otherwise `%LOCALAPPDATA%/FilmStudio/muse-data` (`~/.film-studio/muse-data` when
`LOCALAPPDATA` is unset). Pure functions: no directory is created and nothing is read from the code tree, so
`send_halt` can use them without importing `config` (which creates directories at import).
"""
import os
from pathlib import Path

DATA_DIR_ENV = "MUSE_DATA_DIR"


def _require_absolute(path: Path, source: str) -> Path:
    """Fail closed: a relative location would resolve against whatever the cwd happens to be."""
    if not path.is_absolute():
        raise ValueError(f"{source} must be an absolute path (got {str(path)!r}); refusing to resolve against the cwd")
    return path


def default_data_dir() -> Path:
    local = os.environ.get("LOCALAPPDATA", "").strip()
    if local:
        return _require_absolute(Path(local), "LOCALAPPDATA") / "FilmStudio" / "muse-data"
    return Path.home() / ".film-studio" / "muse-data"


def resolve_data_dir() -> Path:
    env = os.environ.get(DATA_DIR_ENV, "").strip()
    if env:
        return _require_absolute(Path(env).expanduser(), DATA_DIR_ENV)
    return default_data_dir()
