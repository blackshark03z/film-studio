"""M3 step 5 (plan section 5.2): the shared isolation plugin keeps every AFP-side production path inside the test root.

Nothing here writes outside the root: out-of-root destinations are only RESOLVED (the guard raises first) and no file is
opened at them.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from film_studio.paths import default_afp_state_dir, default_muse_data_dir, require_test_owned

ROOT = Path(os.environ["FILM_STUDIO_TEST_ROOT"]).resolve()
PATH_ENVS = ("AFP_STATE_DIR", "AFP_HALT_FILE", "MUSE_DATA_DIR", "MUSE_HALT_FILE", "MUSE_LEASES_FILE")
OUTSIDE = ROOT.parent / "film_studio_guard_outside_probe"  # never created


def _inside(p) -> bool:
    p = Path(p).resolve()
    return p == ROOT or ROOT in p.parents


def test_root_exists_and_the_five_paths_are_inside_it():
    assert ROOT.is_dir()
    for name in PATH_ENVS:
        assert _inside(os.environ[name]), f"{name}={os.environ[name]} is outside {ROOT}"
    assert "STUDIO_LANE_MODE" not in os.environ and "STUDIO_RUNTIME_MANIFEST" not in os.environ


def test_pytest_tmp_path_and_tempfile_live_inside_the_root(tmp_path):
    import tempfile
    assert _inside(tmp_path) and _inside(tempfile.gettempdir()) and _inside(tempfile.mkdtemp())


def test_every_afp_resolver_resolves_inside_the_root():
    from film_pipeline.agentic.broker import default_db_path
    from film_pipeline.agentic.lane_jobs import default_jobs_db
    from film_pipeline.production import halt

    for resolved in (halt.state_dir(), halt.halt_path(), halt.halt_lock_path(), halt.history_path(), halt.owner_path(),
                     halt.pending_dir(), halt.muse_halt_path(), default_db_path(), default_jobs_db()):
        assert _inside(resolved), resolved


@pytest.mark.parametrize("name,resolver", [
    ("AFP_STATE_DIR", "state_dir"), ("AFP_STATE_DIR", "halt_path"), ("AFP_STATE_DIR", "owner_path"),
    ("AFP_STATE_DIR", "pending_dir"), ("AFP_HALT_FILE", "halt_path"), ("MUSE_HALT_FILE", "muse_halt_path"),
])
@pytest.mark.parametrize("bad", ["outside", "production_default"])
def test_afp_override_outside_the_root_raises(monkeypatch, name, resolver, bad):
    from film_pipeline.production import halt

    if bad == "outside":
        target = OUTSIDE
    elif name == "MUSE_HALT_FILE":
        target = default_muse_data_dir() / "muse_halt.json"
    elif name == "AFP_HALT_FILE":
        target = default_afp_state_dir() / "production_halt.json"
    else:
        target = default_afp_state_dir()
    monkeypatch.setenv(name, str(target))
    if name == "AFP_STATE_DIR":
        monkeypatch.delenv("AFP_HALT_FILE", raising=False)  # halt_path() would otherwise read the (inside) override
    with pytest.raises(RuntimeError, match="test root"):
        getattr(halt, resolver)()


def test_broker_db_outside_the_root_raises_including_explicit_db_and_cli(monkeypatch, capsys):
    from film_pipeline.agentic.broker import Broker
    from film_pipeline.agentic.lease_pool import AccountLeasePool
    from film_pipeline.production import halt

    outside_db = OUTSIDE / "lease_pool.sqlite3"
    with pytest.raises(RuntimeError, match="test root"):
        Broker(db_path=outside_db)
    with pytest.raises(RuntimeError, match="test root"):
        AccountLeasePool(outside_db)
    with pytest.raises(RuntimeError, match="test root"):
        with halt.broker_lock(db=outside_db):
            pass
    from film_pipeline import cli
    for argv in (["lease", "status", "--db", str(outside_db)], ["accounts", "list", "--db", str(outside_db)]):
        with pytest.raises(RuntimeError, match="test root"):
            cli.main(argv)
    assert not OUTSIDE.exists()
    # the production default broker path is refused too
    monkeypatch.setenv("AFP_STATE_DIR", str(default_afp_state_dir()))
    with pytest.raises(RuntimeError, match="test root"):
        Broker()


def test_require_test_owned_is_a_noop_without_a_root(monkeypatch):
    monkeypatch.delenv("FILM_STUDIO_TEST_ROOT")
    assert require_test_owned(OUTSIDE) == OUTSIDE
    monkeypatch.setenv("FILM_STUDIO_TEST_ROOT", str(ROOT))
    assert require_test_owned(ROOT / "x" / ".." / "y") == (ROOT / "y").resolve()  # a root is set: the resolved path
    with pytest.raises(RuntimeError):
        require_test_owned(ROOT / ".." / "y")  # `..` cannot escape the root


def test_require_test_owned_returns_an_absolute_path_a_cwd_change_cannot_redirect(monkeypatch, tmp_path):
    scratch = tmp_path / "rel_base"
    scratch.mkdir()
    monkeypatch.chdir(scratch)
    got = require_test_owned(Path("sub") / "lease.sqlite3")
    assert got.is_absolute() and got == (scratch / "sub" / "lease.sqlite3").resolve()
    monkeypatch.chdir(ROOT.parent)  # not a production dir; the validated value must not follow the cwd
    assert got == (scratch / "sub" / "lease.sqlite3").resolve() and _inside(got)
    # a relative path that resolves outside the root from this cwd is refused
    with pytest.raises(RuntimeError, match="test root"):
        require_test_owned(Path("relative_escape_probe"))
    assert not (ROOT.parent / "relative_escape_probe").exists()


def _pytest_child(tmp_path: Path, protected_env: dict, test_data_dir: Path):
    env = {k: v for k, v in os.environ.items() if k not in PATH_ENVS + ("MUSE_TEST_DATA_DIR",)}
    env.update({"PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8", "TEMP": str(tmp_path), "TMP": str(tmp_path),
                "MUSE_TEST_DATA_DIR": str(test_data_dir), **protected_env})
    target = str(Path(__file__).resolve().parent / "test_isolation_guard.py")
    return subprocess.run([sys.executable, "-m", "pytest", target, "-q", "-p", "no:cacheprovider", "-k", "five_paths"],
                          cwd=str(Path(__file__).resolve().parents[1]), env=env, capture_output=True, text=True,
                          timeout=300)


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


def test_muse_test_data_dir_outside_every_production_dir_still_works(tmp_path):
    fake_local = tmp_path / "fake_localappdata"
    res = _pytest_child(tmp_path, {"LOCALAPPDATA": str(fake_local)}, tmp_path / "ok_parent")
    assert res.returncode == 0, (res.stdout + res.stderr)[-1500:]
    assert not fake_local.exists()


_CHILD = (
    "import json, os\n"
    "from pathlib import Path\n"
    "names = ('FILM_STUDIO_TEST_ROOT', 'AFP_STATE_DIR', 'AFP_HALT_FILE', 'MUSE_DATA_DIR', 'MUSE_HALT_FILE', "
    "'MUSE_LEASES_FILE')\n"
    "out = {n: os.environ.get(n) for n in names}\n"
    "from film_studio.paths import require_test_owned\n"
    "try:\n"
    "    require_test_owned(Path.home() / '.afp')\n"
    "    out['home_afp'] = 'allowed'\n"
    "except RuntimeError:\n"
    "    out['home_afp'] = 'refused'\n"
    "print(json.dumps(out))\n"
)


def _run_child(**kwargs) -> dict:
    res = subprocess.run([sys.executable, "-c", _CHILD], capture_output=True, text=True, timeout=120, **kwargs)
    assert res.returncode == 0, res.stderr[-1500:]
    return json.loads(res.stdout.strip().splitlines()[-1])


def _assert_guarded(child: dict) -> None:
    assert Path(child["FILM_STUDIO_TEST_ROOT"]).resolve() == ROOT
    for name in PATH_ENVS:
        assert child[name] and _inside(child[name]), f"{name} -> {child[name]}"
    assert child["home_afp"] == "refused"


def test_subprocess_with_env_none_inherits_the_guard():
    _assert_guarded(_run_child())


def test_subprocess_with_empty_env_gets_the_guard():
    # `{}` carries no SYSTEMROOT: the child may still need it to start on Windows, which is not part of the guard.
    _assert_guarded(_run_child(env={"SYSTEMROOT": os.environ.get("SYSTEMROOT", "")} if os.name == "nt" else {}))


def test_subprocess_naming_production_paths_is_rewritten():
    prod = {
        "AFP_STATE_DIR": str(default_afp_state_dir()),
        "AFP_HALT_FILE": str(default_afp_state_dir() / "production_halt.json"),
        "MUSE_DATA_DIR": str(default_muse_data_dir()),
        "MUSE_HALT_FILE": str(default_muse_data_dir() / "muse_halt.json"),
        "MUSE_LEASES_FILE": str(default_muse_data_dir() / "lane_leases.json"),
        "FILM_STUDIO_TEST_ROOT": str(OUTSIDE),
    }
    env = {**os.environ, **prod}
    _assert_guarded(_run_child(env=env))
    # positional env (Popen's 11th argument) is covered as well
    popen = subprocess.Popen([sys.executable, "-c", _CHILD], None, None, None, subprocess.PIPE, subprocess.PIPE, None,
                             True, False, None, env, universal_newlines=True)
    out, err = popen.communicate(timeout=120)
    assert popen.returncode == 0, err[-1500:]
    _assert_guarded(json.loads(out.strip().splitlines()[-1]))
