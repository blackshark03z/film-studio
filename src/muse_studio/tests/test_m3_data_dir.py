"""M3 step 4a: Muse runtime state resolves from MUSE_DATA_DIR (plan section 1.4).

Every check that is about "after a fresh process start" runs in a subprocess (fresh interpreter, scratch env). Only
synthetic halt files are used here.
"""
import contextlib
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

SRC_DIR = Path(__file__).resolve().parents[2]  # the dir that holds the `muse_studio` package
CODE_TREE = Path(__file__).resolve().parents[1]

_CLEARED = ("MUSE_DATA_DIR", "MUSE_HALT_FILE", "MUSE_LEASES_FILE", "AFP_STATE_DIR", "AFP_HALT_FILE",
            "STUDIO_LANE_MODE", "STUDIO_RUNTIME_MANIFEST", "PYTEST_CURRENT_TEST", "MUSE_TEST_DATA_DIR")


def _run(code: str, tmp_path: Path, **env_over):
    env = {k: v for k, v in os.environ.items() if k not in _CLEARED}
    env.update({"PYTHONPATH": str(SRC_DIR), "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1",
                "AFP_STATE_DIR": str(tmp_path / "afp"), "LOCALAPPDATA": str(tmp_path / "localappdata")})
    env.update({k: v for k, v in env_over.items() if v is not None})
    for k, v in env_over.items():
        if v is None:
            env.pop(k, None)
    # The isolation plugin re-injects the five test paths into every child env (M3 step 5), so a variable a check
    # wants UNSET is dropped inside the child, before any muse module is imported.
    unset = [k for k in _CLEARED if k not in env]
    code = f"import os\nfor _k in {unset!r}:\n    os.environ.pop(_k, None)\n" + code
    res = subprocess.run([sys.executable, "-c", code], cwd=str(tmp_path), env=env, capture_output=True, text=True,
                         timeout=120)
    assert res.returncode == 0, res.stderr[-2000:]
    return res.stdout.strip()


def _resolve_json(tmp_path: Path, **env_over) -> dict:
    out = _run(
        "import json\n"
        "from muse_studio.core import config, send_halt, lane_leases\n"
        "print(json.dumps({'data': str(config.DATA_DIR), 'accounts': str(config.ACCOUNTS_FILE),"
        " 'profiles': str(config.PROFILES_DIR), 'projects': str(config.PROJECTS_DIR),"
        " 'output': str(config.OUTPUT_DIR), 'halt': str(send_halt.halt_path()),"
        " 'leases': str(lane_leases.default_leases_path()), 'real_leases': str(lane_leases.real_leases_path())}))",
        tmp_path, **env_over)
    return json.loads(out.splitlines()[-1])


def _same(a: str, b: Path) -> bool:
    return Path(a).resolve() == Path(b).resolve()


def test_only_muse_data_dir_set_everything_resolves_under_it(tmp_path):
    data = tmp_path / "md"
    r = _resolve_json(tmp_path, MUSE_DATA_DIR=str(data))
    assert _same(r["data"], data)
    assert _same(r["accounts"], data / "accounts.json")
    assert _same(r["profiles"], data / "profiles")
    assert _same(r["projects"], data / "projects")
    assert _same(r["output"], data / "output")
    assert _same(r["halt"], data / "muse_halt.json")
    assert _same(r["leases"], data / "lane_leases.json")
    assert _same(r["real_leases"], data / "lane_leases.json")


def test_default_resolution_uses_localappdata(tmp_path):
    scratch = tmp_path / "localappdata"
    r = _resolve_json(tmp_path, LOCALAPPDATA=str(scratch))
    assert _same(r["data"], scratch / "FilmStudio" / "muse-data")
    assert _same(r["halt"], scratch / "FilmStudio" / "muse-data" / "muse_halt.json")
    assert _same(r["leases"], scratch / "FilmStudio" / "muse-data" / "lane_leases.json")


def test_default_resolution_without_localappdata_uses_home(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    r = _resolve_json(tmp_path, LOCALAPPDATA="", USERPROFILE=str(home), HOME=str(home))
    assert _same(r["data"], home / ".film-studio" / "muse-data")


def test_overrides_for_halt_and_leases_still_win(tmp_path):
    data = tmp_path / "md"
    halt = tmp_path / "elsewhere" / "h.json"
    leases = tmp_path / "elsewhere" / "l.json"
    r = _resolve_json(tmp_path, MUSE_DATA_DIR=str(data), MUSE_HALT_FILE=str(halt), MUSE_LEASES_FILE=str(leases))
    assert _same(r["halt"], halt)
    assert _same(r["leases"], leases)
    assert _same(r["real_leases"], data / "lane_leases.json")  # the "real" registry ignores the override
    assert _same(r["data"], data)


_PUBLISH = (
    "from muse_studio.core import send_halt\n"
    "send_halt.publish_halt({'reason': 'OWNER_PAUSE', 'detail': 'synthetic pause for the data-dir test'})\n"
    "print('published')"
)
_CHECK = (
    "from muse_studio.core import send_halt\n"
    "s = send_halt.send_stop()\n"
    "print(s['reason'] if s else 'NONE')"
)


def test_halt_written_by_one_process_is_honoured_by_a_fresh_one(tmp_path):
    data = tmp_path / "md"
    assert _run(_CHECK, tmp_path, MUSE_DATA_DIR=str(data)) == "NONE"
    assert _run(_PUBLISH, tmp_path, MUSE_DATA_DIR=str(data)).endswith("published")
    assert (data / "muse_halt.json").is_file()
    assert _run(_CHECK, tmp_path, MUSE_DATA_DIR=str(data)) == "OWNER_PAUSE"


def test_owner_pause_copied_to_new_data_dir_keeps_sha256_and_is_honoured(tmp_path):
    old, new = tmp_path / "old", tmp_path / "new"
    _run(_PUBLISH, tmp_path, MUSE_DATA_DIR=str(old))
    src = old / "muse_halt.json"
    before = hashlib.sha256(src.read_bytes()).hexdigest()
    new.mkdir()
    dst = new / "muse_halt.json"
    dst.write_bytes(src.read_bytes())  # models the step-6 move (synthetic halt file only)
    assert hashlib.sha256(dst.read_bytes()).hexdigest() == before
    assert _run(_CHECK, tmp_path, MUSE_DATA_DIR=str(new)) == "OWNER_PAUSE"
    assert hashlib.sha256(dst.read_bytes()).hexdigest() == before  # reading a halt never rewrites it


def _listing(root: Path):
    out = []
    for p in sorted(root.rglob("*")):
        if "__pycache__" in p.parts:
            continue
        out.append(str(p.relative_to(root)))
    return out


def test_import_and_ensure_directories_create_nothing_under_the_code_tree(tmp_path):
    data = tmp_path / "md"
    before = _listing(CODE_TREE)
    out = _run(
        "from muse_studio.core import config, send_halt, lane_leases\n"
        "config.ensure_directories()\n"
        "send_halt.send_stop()\n"
        "print('ok')",
        tmp_path, MUSE_DATA_DIR=str(data))
    assert out.endswith("ok")
    assert _listing(CODE_TREE) == before
    assert not (CODE_TREE / "data").exists()
    assert (data / "profiles").is_dir() and (data / "projects").is_dir() and (data / "output").is_dir()


def test_pytest_guard_still_refuses_the_default_production_halt_location(tmp_path, monkeypatch):
    """Under pytest the default `%LOCALAPPDATA%/FilmStudio/muse-data/muse_halt.json` stays off-limits even though
    conftest points MUSE_DATA_DIR at a scratch dir (in-process: the guard only acts under pytest)."""
    from muse_studio.core import send_halt

    fake_local = tmp_path / "lad"
    monkeypatch.setenv("LOCALAPPDATA", str(fake_local))
    bad = fake_local / "FilmStudio" / "muse-data" / send_halt.HALT_FILE
    for p in (bad, Path(str(bad) + ".lock")):
        monkeypatch.setenv("MUSE_HALT_FILE", str(p))
        with pytest.raises(send_halt.ProductionHaltPathInTest):
            send_halt.halt_path()


def test_leaked_lane_mode_env_does_not_refuse_the_muse_suite(tmp_path):
    """conftest pops STUDIO_LANE_MODE / STUDIO_RUNTIME_MANIFEST at import time, so a leaked lane-mode env cannot abort
    collection (10 test files import `pool_runner` at module level). Trivially true until the 4b bootstrap lands."""
    env = {k: v for k, v in os.environ.items() if k not in _CLEARED}
    env.update({"PYTHONPATH": os.pathsep.join([str(CODE_TREE), str(SRC_DIR)]), "PYTHONIOENCODING": "utf-8",
                "PYTHONDONTWRITEBYTECODE": "1", "AFP_STATE_DIR": str(tmp_path / "afp"),
                "LOCALAPPDATA": str(tmp_path / "localappdata"), "TEMP": str(tmp_path), "TMP": str(tmp_path),
                "STUDIO_LANE_MODE": "1", "STUDIO_RUNTIME_MANIFEST": str(tmp_path / "no_such_manifest.json")})
    target = str(CODE_TREE / "tests" / "test_lane_leases.py") + "::test_expiry_and_gc"
    res = subprocess.run([sys.executable, "-m", "pytest", target, "-q", "-p", "no:cacheprovider", "--tb=short"],
                         cwd=str(CODE_TREE), env=env, capture_output=True, text=True, timeout=300)
    out = res.stdout + res.stderr
    assert res.returncode != 7, out[-2000:]
    assert "RUNTIME_" not in out, out[-2000:]
    assert res.returncode == 0 and "1 passed" in out, out[-2000:]


def _snapshot(d: Path) -> dict:
    return {str(p.relative_to(d)): (hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None)
            for p in sorted(d.rglob("*"))}


@contextlib.contextmanager
def _short_temp(tmp_path: Path):
    """A short scratch dir for the nested pytest's TEMP/TMP: its basetemp, `pytest-of-<user>/pytest-N/<test name>` and
    the test dirs below it would exceed Windows MAX_PATH (260) when nested under the outer `tmp_path` of a deep
    checkout. Uses the system temp dir (not nested under `tmp_path`); falls back to a short dir on the drive root when
    that path is itself long. Removed on exit."""
    d = None
    sys_tmp = Path(tempfile.gettempdir())
    roots = [sys_tmp] if len(str(sys_tmp)) <= 50 else [Path(tmp_path.anchor) / "mt_tmp", sys_tmp]
    for root in roots:
        try:
            root.mkdir(parents=True, exist_ok=True)
            d = Path(tempfile.mkdtemp(prefix="n", dir=str(root)))
            break
        except OSError:
            continue
    if d is None:
        d = tmp_path  # last resort: previous behaviour
    try:
        yield d
    finally:
        if d != tmp_path:
            shutil.rmtree(d, ignore_errors=True)


def _pytest_lane_leases(tmp_path: Path, **env_over):
    with _short_temp(tmp_path) as short:
        env = {k: v for k, v in os.environ.items() if k not in _CLEARED}
        env.update({"PYTHONPATH": os.pathsep.join([str(CODE_TREE), str(SRC_DIR)]), "PYTHONIOENCODING": "utf-8",
                    "PYTHONDONTWRITEBYTECODE": "1", "AFP_STATE_DIR": str(tmp_path / "afp"),
                    "LOCALAPPDATA": str(tmp_path / "localappdata"), "TEMP": str(short), "TMP": str(short)})
        env.update(env_over)
        target = str(CODE_TREE / "tests" / "test_lane_leases.py")
        return subprocess.run([sys.executable, "-m", "pytest", target, "-q", "-p", "no:cacheprovider", "--tb=short"],
                              cwd=str(CODE_TREE), env=env, capture_output=True, text=True, timeout=300)


def _sentinel_dir(tmp_path: Path) -> Path:
    d = tmp_path / "preset_data"
    d.mkdir()
    (d / "accounts.json").write_text(json.dumps({"sentinel": True}), encoding="utf-8")
    return d


def test_preset_muse_data_dir_is_ignored_by_the_suite_and_left_untouched(tmp_path):
    d = _sentinel_dir(tmp_path)
    before = _snapshot(d)
    res = _pytest_lane_leases(tmp_path, MUSE_DATA_DIR=str(d))
    out = res.stdout + res.stderr
    assert res.returncode == 0 and "passed" in out, out[-2000:]
    assert _snapshot(d) == before
    for name in ("output", "profiles", "projects"):
        assert not (d / name).exists()


def test_muse_test_data_dir_holding_real_state_is_refused(tmp_path):
    d = _sentinel_dir(tmp_path)
    before = _snapshot(d)
    res = _pytest_lane_leases(tmp_path, MUSE_TEST_DATA_DIR=str(d))
    assert res.returncode != 0, (res.stdout + res.stderr)[-2000:]
    assert _snapshot(d) == before
    for name in ("output", "profiles", "projects"):
        assert not (d / name).exists()


def test_relative_muse_data_dir_raises(tmp_path):
    from muse_studio.core.data_dir import resolve_data_dir

    for rel in ("data", "./data", r"..\data"):
        with pytest.MonkeyPatch.context() as mp:
            mp.setenv("MUSE_DATA_DIR", rel)
            with pytest.raises(ValueError, match="MUSE_DATA_DIR"):
                resolve_data_dir()


def test_tilde_muse_data_dir_expands_to_home(monkeypatch, tmp_path):
    from muse_studio.core.data_dir import resolve_data_dir

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("MUSE_DATA_DIR", "~/x")
    assert resolve_data_dir() == tmp_path / "x"


def test_relative_localappdata_default_raises(monkeypatch):
    from muse_studio.core.data_dir import default_data_dir, resolve_data_dir

    monkeypatch.delenv("MUSE_DATA_DIR", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", "relative_local")
    for fn in (default_data_dir, resolve_data_dir):
        with pytest.raises(ValueError, match="LOCALAPPDATA"):
            fn()
