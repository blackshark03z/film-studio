import sys
from pathlib import Path

studio_dir = Path(__file__).resolve().parent.parent
repo_root = studio_dir.parent

for p in (str(repo_root), str(studio_dir)):
    if p not in sys.path:
        sys.path.insert(0, p)

# Isolation lives in the shared plugin `film_studio.pytest_isolation` (loaded by `addopts` in the root pyproject.toml,
# M3 step 5): the test root, MUSE_DATA_DIR / MUSE_HALT_FILE / MUSE_LEASES_FILE / AFP_STATE_DIR / AFP_HALT_FILE, the lane-mode
# env pops, the per-test repoint and the in-memory halt reset for `core.send_halt` and `muse_studio.core.send_halt`.


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _short_download_button_wait(monkeypatch):
    """ship1 D49: fakes without a Download button would wait the 20 s production cap; tests use the 2 s floor."""
    monkeypatch.setenv("AFP_DOWNLOAD_BUTTON_WAIT_S", "2")
