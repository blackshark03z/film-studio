"""M3 step 5 (plan section 5.2): the shared isolation plugin keeps every Muse-side production path inside the test root.

Out-of-root destinations are only RESOLVED here (the guard raises first); nothing is created at them.
"""
import json
import os
import shutil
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


def test_account_manager_relative_profiles_dir_stays_where_it_was_validated(monkeypatch, tmp_path):
    scratch = tmp_path / "rel_base"
    scratch.mkdir()
    monkeypatch.chdir(scratch)
    am = AccountManager(storage_file=tmp_path / "accounts.json", profiles_dir=Path("rel_profiles"))
    expected = (scratch / "rel_profiles").resolve()
    assert am.profiles_dir.is_absolute() and am.profiles_dir == expected
    monkeypatch.chdir(ROOT.parent)  # not a production dir; the validated profiles dir must not follow the cwd
    assert am.profiles_dir == expected and am.get_profile_dir("acc_1") == expected / "acc_1"
    from muse_studio.core.data_dir import require_test_owned

    with pytest.raises(RuntimeError, match="test root"):
        require_test_owned(Path("relative_escape_probe"))  # relative to ROOT.parent here: outside the root
    assert not (ROOT.parent / "relative_escape_probe").exists()


def test_account_id_that_is_an_absolute_outside_path_raises_before_any_mkdir(tmp_path):
    from muse_studio.core.autoprod_orchestrator import BusyAccountDetector

    am = AccountManager(storage_file=tmp_path / "accounts.json", profiles_dir=tmp_path / "profiles")
    outside_base = ROOT.parent / "film_studio_guard_acct_base"  # created here, outside the root, then removed
    outside_base.mkdir(exist_ok=True)
    try:
        victim = outside_base / "acct_victim"
        with pytest.raises(RuntimeError, match="test root"):
            am.get_profile_dir(str(victim))  # `profiles_dir / <absolute>` discards the guarded base
        with pytest.raises(RuntimeError, match="test root"):
            BusyAccountDetector.is_profile_locked(am.profiles_dir / str(victim))
        assert not victim.exists()
        assert am.get_profile_dir("acc_inside") == (tmp_path / "profiles" / "acc_inside").resolve()  # positive control
    finally:
        shutil.rmtree(outside_base, ignore_errors=True)


def _pytest_child(tmp_path: Path, protected_env: dict, test_data_dir: Path):
    env = {k: v for k, v in os.environ.items() if k not in PATH_ENVS + ("MUSE_TEST_DATA_DIR",)}
    env.update({"PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8", "TEMP": str(tmp_path), "TMP": str(tmp_path),
                "MUSE_TEST_DATA_DIR": str(test_data_dir), **protected_env})
    target = str(Path(__file__).resolve().parent / "test_isolation_guard.py")
    return subprocess.run([sys.executable, "-m", "pytest", target, "-q", "-p", "no:cacheprovider", "-k", "five_paths"],
                          cwd=str(CODE_TREE.parents[1]), env=env, capture_output=True, text=True, timeout=300)


@pytest.mark.parametrize("kind", ["default_muse_data", "default_muse_descendant", "preset_muse_descendant",
                                  "preset_afp_descendant"])
def test_muse_test_data_dir_inside_a_production_dir_is_refused_before_any_mkdir(tmp_path, kind):
    fake_local = tmp_path / "fake_localappdata"
    default_muse = fake_local / "FilmStudio" / "muse-data"
    preset_muse, preset_afp = tmp_path / "preset_muse", tmp_path / "preset_afp"
    env = {"LOCALAPPDATA": str(fake_local), "AFP_STATE_DIR": str(preset_afp), "MUSE_DATA_DIR": str(preset_muse)}
    target = {"default_muse_data": default_muse, "default_muse_descendant": default_muse / "profiles",
              "preset_muse_descendant": preset_muse / "profiles" / "acc", "preset_afp_descendant": preset_afp / "x"}[kind]
    res = _pytest_child(tmp_path, env, target)
    out = res.stdout + res.stderr
    assert res.returncode != 0 and "MUSE_TEST_DATA_DIR" in out, out[-1500:]
    assert not fake_local.exists() and not preset_muse.exists() and not preset_afp.exists(), "a protected dir was created"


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
