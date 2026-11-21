"""Where Muse runtime state lives (M3 step 4a, plan section 1.4).

`MUSE_DATA_DIR` if set; otherwise `%LOCALAPPDATA%/FilmStudio/muse-data` (`~/.film-studio/muse-data` when
`LOCALAPPDATA` is unset). Pure functions: no directory is created and nothing is read from the code tree, so
`send_halt` can use them without importing `config` (which creates directories at import).
"""
import os
from pathlib import Path

DATA_DIR_ENV = "MUSE_DATA_DIR"
TEST_ROOT_ENV = "FILM_STUDIO_TEST_ROOT"


def require_test_owned(path) -> Path:
    """Test-root guard (M3 plan section 5.2): returns `path` unchanged unless `FILM_STUDIO_TEST_ROOT` is set; then the
    resolved path must lie inside that root (`RuntimeError` otherwise) and the RESOLVED absolute path is returned. Inline stdlib copy of `film_studio.paths.require_test_owned`
    (Muse must not import `film_studio`, and runs as `core.*` too); keep the two in lockstep."""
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
        return require_test_owned(_require_absolute(Path(env).expanduser(), DATA_DIR_ENV))
    return require_test_owned(default_data_dir())
