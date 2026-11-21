"""Where Muse runtime state lives (M3 step 4a, plan section 1.4).

`MUSE_DATA_DIR` if set; otherwise `%LOCALAPPDATA%/FilmStudio/muse-data` (`~/.film-studio/muse-data` when
`LOCALAPPDATA` is unset). Pure functions: no directory is created and nothing is read from the code tree, so
`send_halt` can use them without importing `config` (which creates directories at import).
"""
import os
from pathlib import Path

DATA_DIR_ENV = "MUSE_DATA_DIR"


def default_data_dir() -> Path:
    local = os.environ.get("LOCALAPPDATA", "").strip()
    if local:
        return Path(local) / "FilmStudio" / "muse-data"
    return Path.home() / ".film-studio" / "muse-data"


def resolve_data_dir() -> Path:
    env = os.environ.get(DATA_DIR_ENV, "").strip()
    if env:
        return Path(env)
    return default_data_dir()
