import sys
from pathlib import Path

studio_dir = Path(__file__).resolve().parent.parent
repo_root = studio_dir.parent

for p in (str(repo_root), str(studio_dir)):
    if p not in sys.path:
        sys.path.insert(0, p)

import os
import tempfile

import pytest

# Module level, before any muse module import: Muse runtime state (accounts, profiles, projects, output, halt, leases)
# ALWAYS resolves under a scratch dir. A pre-set MUSE_DATA_DIR is ignored (it may be the real one). The only override
# is the explicit test-only MUSE_TEST_DATA_DIR, and it is refused when it is the default data dir or already holds
# real state (accounts.json / lane_leases.json).
_test_data = os.environ.get("MUSE_TEST_DATA_DIR", "").strip()
if _test_data:
    from muse_studio.core.data_dir import default_data_dir as _default_data_dir

    _td = Path(_test_data).expanduser()
    _bad = None
    if not _td.is_absolute():
        _bad = "is not absolute"
    elif _td.resolve() == _default_data_dir().resolve():
        _bad = "is the default Muse data dir"
    elif (_td / "accounts.json").exists() or (_td / "lane_leases.json").exists():
        _bad = "already contains accounts.json or lane_leases.json"
    if _bad:
        pytest.exit(f"MUSE_TEST_DATA_DIR {_bad}; refusing to run the Muse tests against it", returncode=4)
    os.environ["MUSE_DATA_DIR"] = str(_td)
else:
    os.environ["MUSE_DATA_DIR"] = tempfile.mkdtemp(prefix="muse_test_data_")
# A leaked lane-mode env would abort collection once the runtime bootstrap lands (M3 step 4b).
os.environ.pop("STUDIO_LANE_MODE", None)
os.environ.pop("STUDIO_RUNTIME_MANIFEST", None)

# Module level, before any test module is imported: even code that runs outside a test (collection, a thread that
# outlives its test) resolves a scratch halt, never the production `data/muse_halt.json` / `~/.afp/halt_pending/`.
# (`send_halt.halt_path()` also refuses to resolve the production path under pytest.)
_SESSION_HALT_DIR = Path(tempfile.mkdtemp(prefix="muse_test_halt_"))
os.environ["MUSE_HALT_FILE"] = str(_SESSION_HALT_DIR / "muse_halt.json")
os.environ["AFP_STATE_DIR"] = str(_SESSION_HALT_DIR / "afp")
os.environ.pop("AFP_HALT_FILE", None)


@pytest.fixture(autouse=True)
def _isolated_lane_leases(tmp_path_factory, monkeypatch):
    """Never let tests read or write the production lane registry (`data/lane_leases.json`)."""
    monkeypatch.setenv("MUSE_LEASES_FILE", str(tmp_path_factory.mktemp("lane_leases") / "lane_leases.json"))


@pytest.fixture(autouse=True)
def _isolated_halt(tmp_path_factory, monkeypatch):
    """Never let tests read or write the real machine-wide halt (`data/muse_halt.json`, `~/.afp/halt_pending/`)."""
    base = tmp_path_factory.mktemp("halt")
    monkeypatch.setenv("MUSE_HALT_FILE", str(base / "muse_halt.json"))
    monkeypatch.setenv("AFP_STATE_DIR", str(base / "afp"))
    monkeypatch.delenv("AFP_HALT_FILE", raising=False)
    from muse_studio.core import send_halt

    def _reset():
        for mod in (send_halt, sys.modules.get("core.send_halt")):
            if mod is not None:
                mod._reset_memory()

    _reset()
    yield
    _reset()
