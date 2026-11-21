"""M3 step 5 (plan section 5.2): the shared isolation plugin keeps every Muse-side production path inside the test root.

Out-of-root destinations are only RESOLVED here (the guard raises first); nothing is created at them.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from muse_studio.core import config, lane_leases, send_halt
from muse_studio.core.account_manager import AccountManager
from muse_studio.core.data_dir import default_data_dir, resolve_data_dir

ROOT = Path(os.environ["FILM_STUDIO_TEST_ROOT"]).resolve()
PATH_ENVS = ("AFP_STATE_DIR", "AFP_HALT_FILE", "MUSE_DATA_DIR", "MUSE_HALT_FILE", "MUSE_LEASES_FILE")
OUTSIDE = ROOT.parent / "film_studio_guard_outside_probe"  # never created
CODE_TREE = Path(__file__).resolve().parents[1]


def _inside(p) -> bool:
    p = Path(p).resolve()
    return p == ROOT or ROOT in p.parents


def test_root_exists_and_the_five_paths_are_inside_it():
    assert ROOT.is_dir()
    for name in PATH_ENVS:
        assert _inside(os.environ[name]), f"{name}={os.environ[name]} is outside {ROOT}"
    assert "STUDIO_LANE_MODE" not in os.environ and "STUDIO_RUNTIME_MANIFEST" not in os.environ


def test_every_muse_resolver_resolves_inside_the_root():
    for resolved in (config.DATA_DIR, config.ACCOUNTS_FILE, config.PROFILES_DIR, config.PROJECTS_DIR, config.OUTPUT_DIR,
                     resolve_data_dir(), send_halt.halt_path(), send_halt.halt_lock_path(), send_halt.afp_state_dir(),
                     send_halt.pending_dir(), send_halt.afp_halt_file(), lane_leases.default_leases_path(),
                     lane_leases.real_leases_path(), lane_leases.LeaseRegistry().path):
        assert _inside(resolved), resolved


@pytest.mark.parametrize("bad", ["outside", "production_default"])
def test_muse_overrides_outside_the_root_raise(monkeypatch, bad):
    prod = default_data_dir()
    cases = {
        "MUSE_DATA_DIR": (OUTSIDE if bad == "outside" else prod, resolve_data_dir),
        "MUSE_HALT_FILE": ((OUTSIDE if bad == "outside" else prod) / "muse_halt.json", send_halt.halt_path),
        "MUSE_LEASES_FILE": ((OUTSIDE if bad == "outside" else prod) / "lane_leases.json",
                             lane_leases.default_leases_path),
        "AFP_STATE_DIR": (OUTSIDE if bad == "outside" else Path.home() / ".afp", send_halt.afp_state_dir),
        "AFP_HALT_FILE": ((OUTSIDE if bad == "outside" else Path.home() / ".afp") / "production_halt.json",
                          send_halt.afp_halt_file),
    }
    for name, (target, resolver) in cases.items():
        with pytest.MonkeyPatch.context() as mp:
            mp.setenv(name, str(target))
            with pytest.raises(RuntimeError):
                resolver()
    # pending markers and the lease registry follow the same variables
    monkeypatch.setenv("AFP_STATE_DIR", str(OUTSIDE))
    with pytest.raises(RuntimeError, match="test root"):
        send_halt.pending_dir()
    monkeypatch.setenv("MUSE_LEASES_FILE", str(OUTSIDE / "lane_leases.json"))
    with pytest.raises(RuntimeError, match="test root"):
        lane_leases.LeaseRegistry()
    assert not OUTSIDE.exists()


def test_explicit_lease_registry_path_outside_the_root_raises():
    with pytest.raises(RuntimeError, match="test root"):
        lane_leases.LeaseRegistry(OUTSIDE / "lane_leases.json")
    with pytest.raises(RuntimeError, match="test root"):
        lane_leases.LeaseRegistry(default_data_dir() / "lane_leases.json")


def test_account_manager_explicit_arguments_outside_the_root_raise(tmp_path):
    with pytest.raises(RuntimeError, match="test root"):
        AccountManager(storage_file=OUTSIDE / "accounts.json", profiles_dir=tmp_path / "profiles")
    with pytest.raises(RuntimeError, match="test root"):
        AccountManager(storage_file=tmp_path / "accounts.json", profiles_dir=OUTSIDE / "profiles")
    with pytest.raises(RuntimeError, match="test root"):
        AccountManager(storage_file=default_data_dir() / "accounts.json", profiles_dir=default_data_dir() / "profiles")
    assert not OUTSIDE.exists()
    # positive control: a scratch pair inside the root works and writes only there
    am = AccountManager(storage_file=tmp_path / "accounts.json", profiles_dir=tmp_path / "profiles")
    assert _inside(am.storage_file) and _inside(am.profiles_dir)


_CHILD = (
    "import json, os\n"
    "from pathlib import Path\n"
    "names = ('FILM_STUDIO_TEST_ROOT', 'AFP_STATE_DIR', 'AFP_HALT_FILE', 'MUSE_DATA_DIR', 'MUSE_HALT_FILE', "
    "'MUSE_LEASES_FILE')\n"
    "out = {n: os.environ.get(n) for n in names}\n"
    "from core.data_dir import require_test_owned, default_data_dir\n"
    "try:\n"
    "    require_test_owned(default_data_dir() / 'muse_halt.json')\n"
    "    out['default_data'] = 'allowed'\n"
    "except RuntimeError:\n"
    "    out['default_data'] = 'refused'\n"
    "print(json.dumps(out))\n"
)


def _run_child(**kwargs) -> dict:
    # cwd = the code tree, so `core.*` imports work without PYTHONPATH (the way Muse runs from its own dir)
    res = subprocess.run([sys.executable, "-c", _CHILD], cwd=str(CODE_TREE), capture_output=True, text=True,
                         timeout=120, **kwargs)
    assert res.returncode == 0, res.stderr[-1500:]
    return json.loads(res.stdout.strip().splitlines()[-1])


def _assert_guarded(child: dict) -> None:
    assert Path(child["FILM_STUDIO_TEST_ROOT"]).resolve() == ROOT
    for name in PATH_ENVS:
        assert child[name] and _inside(child[name]), f"{name} -> {child[name]}"
    assert child["default_data"] == "refused"


def test_subprocess_with_env_none_inherits_the_guard():
    _assert_guarded(_run_child())


def test_subprocess_with_empty_env_gets_the_guard():
    _assert_guarded(_run_child(env={"SYSTEMROOT": os.environ.get("SYSTEMROOT", "")} if os.name == "nt" else {}))


def test_subprocess_naming_production_paths_is_rewritten():
    prod = {
        "AFP_STATE_DIR": str(Path.home() / ".afp"),
        "AFP_HALT_FILE": str(Path.home() / ".afp" / "production_halt.json"),
        "MUSE_DATA_DIR": str(default_data_dir()),
        "MUSE_HALT_FILE": str(default_data_dir() / "muse_halt.json"),
        "MUSE_LEASES_FILE": str(default_data_dir() / "lane_leases.json"),
        "FILM_STUDIO_TEST_ROOT": str(OUTSIDE),
    }
    _assert_guarded(_run_child(env={**os.environ, **prod}))
