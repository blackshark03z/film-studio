"""M3 step 4b: `_runtime_bootstrap` (runtime manifest / lane-mode refusal). Subprocess based, scratch git trees only.

Nothing here imports `core.config` or reads an account: lane-mode refusals happen before any `core` import, and the
manifest tests run against a scratch tree that holds only the bootstrap file.
"""
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2]  # <repo>/src
BOOTSTRAP = SRC / "muse_studio" / "_runtime_bootstrap.py"
EXIT_REFUSED = 7
_SCRATCH_ROOT = Path(os.environ.get("M3_TEST_SCRATCH", r"C:\m3tmp\bootstrap_tests"))


def _make_writable_and_retry(func, path, _exc):
    os.chmod(path, 0o700)  # git object files are read-only on Windows
    try:
        func(path)
    except OSError:
        pass


@pytest.fixture()
def scratch():
    _SCRATCH_ROOT.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(dir=_SCRATCH_ROOT))
    yield root
    shutil.rmtree(root, onerror=_make_writable_and_retry)


def _env(**extra):
    env = {k: v for k, v in os.environ.items()
           if k not in ("STUDIO_LANE_MODE", "STUDIO_RUNTIME_MANIFEST", "PYTHONPATH")}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env.update(extra)
    return env


def _run(args, env, cwd):
    return subprocess.run([sys.executable, *args], env=env, cwd=str(cwd), capture_output=True, text=True, timeout=120)


def _git(tree, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-C", str(tree), *args],
                   check=True, capture_output=True)


def make_tree(root: Path, name="tree", extra=()) -> tuple:
    """A scratch git tree that holds the real bootstrap file (plus `extra` muse_studio modules); (tree, commit)."""
    tree = root / name
    pkg = tree / "src" / "muse_studio"
    (pkg / "core").mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "core" / "__init__.py").write_text("", encoding="utf-8")
    shutil.copyfile(BOOTSTRAP, pkg / "_runtime_bootstrap.py")
    for mod in extra:
        shutil.copyfile(SRC / "muse_studio" / mod, pkg / mod)
    (tree / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    (tree / "constraints").mkdir()
    (tree / "constraints" / "runtime.txt").write_text("pytest==8.0.0\n", encoding="utf-8")
    _git(tree, "init", "-q")
    _git(tree, "add", "src", "pyproject.toml", "constraints")
    _git(tree, "commit", "-q", "-m", "scratch")
    commit = subprocess.run(["git", "-C", str(tree), "rev-parse", "HEAD"], check=True, capture_output=True,
                            text=True).stdout.strip()
    return tree, commit


def tree_hash(tree: Path, commit: str) -> str:
    code = ("import sys, importlib.util as u\n"
            "s = u.spec_from_file_location('rb', sys.argv[1]); m = u.module_from_spec(s); s.loader.exec_module(m)\n"
            "print(m.source_sha256(sys.argv[2], sys.argv[3]))")
    r = _run(["-c", code, str(BOOTSTRAP), str(tree), commit], _env(), tree)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def write_manifest(root: Path, tree: Path, commit: str, override=None) -> Path:
    manifest = {
        "commit": commit,
        "source_sha256": tree_hash(tree, commit),
        "python_executable": sys.executable,
        "python_version": platform.python_version(),
    }
    manifest.update(override or {})
    path = root / "runtime_manifest.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return path


def import_in_tree(tree: Path, manifest: Path, body: str = "", pre: str = ""):
    code = f"import sys\n{pre}\nimport muse_studio._runtime_bootstrap as b\n{body}\nprint('OK', b._active)"
    return _run(["-c", code], _env(PYTHONPATH=str(tree / "src"), STUDIO_RUNTIME_MANIFEST=str(manifest)), tree)


# --- no-op -----------------------------------------------------------------------------------------------------

def test_noop_when_unset():
    r = _run(["-c", "import muse_studio._runtime_bootstrap as b; b.recheck_import_origins(); print('OK', b._active)"],
             _env(PYTHONPATH=str(SRC)), SRC)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "OK False"


def test_noop_lane_mode_other_value():
    r = _run(["-c", "import muse_studio._runtime_bootstrap as b; print('OK')"],
             _env(PYTHONPATH=str(SRC), STUDIO_LANE_MODE="0"), SRC)
    assert r.returncode == 0, r.stderr


# --- lane mode without a manifest: refused before any core import ----------------------------------------------

_RUNPY = (
    "import runpy, sys\n"
    "code = None\n"
    "try:\n"
    "    runpy.run_module(sys.argv[1], run_name='__main__')\n"
    "except SystemExit as e:\n"
    "    code = e.code\n"
    "loaded = sorted(m for m in sys.modules if m == 'core' or m.startswith('core.') or m.startswith('muse_studio.core'))\n"
    "print('EXIT', code, 'CORE', loaded)\n"
    "sys.exit(0)\n"
)


@pytest.mark.parametrize("module", ["muse_studio.pool_runner", "muse_studio.cli", "muse_studio.lane"])
def test_lane_mode_without_manifest_exits_7_before_core_import(module):
    r = _run(["-c", _RUNPY, module, "capacity"], _env(PYTHONPATH=str(SRC), STUDIO_LANE_MODE="1"), SRC)
    assert r.returncode == 0, r.stderr
    assert "EXIT 7 CORE []" in r.stdout, r.stdout + r.stderr
    assert r.stderr.startswith("RUNTIME_LANE_NO_MANIFEST:"), r.stderr


@pytest.mark.parametrize("script", ["pool_runner.py", "cli.py", "lane.py"])
def test_lane_mode_without_manifest_exits_7_as_script(script):
    """Dual-import fallback: the bootstrap loads as top-level `_runtime_bootstrap` when run as a script."""
    r = _run([str(SRC / "muse_studio" / script), "--help"], _env(STUDIO_LANE_MODE="1"), SRC)
    assert r.returncode == EXIT_REFUSED, r.stderr
    assert r.stderr.startswith("RUNTIME_LANE_NO_MANIFEST:"), r.stderr


def test_lane_mode_refuses_read_only_cli_commands():
    r = _run(["-m", "muse_studio.cli", "srt-audit", "--help"], _env(PYTHONPATH=str(SRC), STUDIO_LANE_MODE="1"), SRC)
    assert r.returncode == EXIT_REFUSED
    r = _run(["-m", "muse_studio.cli", "qc-audit", "--help"], _env(PYTHONPATH=str(SRC), STUDIO_LANE_MODE="1"), SRC)
    assert r.returncode == EXIT_REFUSED


def test_cli_run_pool_refused_in_lane_mode_with_valid_manifest(scratch):
    """A valid manifest for the real tree passes the bootstrap; `cli run-pool` still refuses in lane mode (exit 7)."""
    tree = SRC.parent
    commit = subprocess.run(["git", "-C", str(tree), "rev-parse", "HEAD"], check=True, capture_output=True,
                            text=True).stdout.strip()
    manifest = write_manifest(scratch, tree, commit)
    env = _env(PYTHONPATH=str(SRC), STUDIO_RUNTIME_MANIFEST=str(manifest),
               MUSE_DATA_DIR=str(scratch / "muse-data"), MUSE_HALT_FILE=str(scratch / "halt.json"),
               MUSE_LEASES_FILE=str(scratch / "leases.json"), AFP_STATE_DIR=str(scratch / "afp"))
    ok = _run(["-m", "muse_studio.cli", "srt-audit", "--help"], env, tree)
    assert ok.returncode == 0, ok.stderr
    r = _run(["-m", "muse_studio.cli", "run-pool", str(scratch / "no_project")], dict(env, STUDIO_LANE_MODE="1"), tree)
    assert r.returncode == EXIT_REFUSED, r.stdout + r.stderr
    assert "RUNTIME_LANE_RUN_POOL_REFUSED:" in r.stderr


def test_bootstrap_is_the_first_statement_of_every_send_entry_point():
    marker = 'try:\n    from . import _runtime_bootstrap'
    for name in ('pool_runner.py', 'cli.py', 'lane.py', 'autoprod.py', 'app.py'):
        src = (SRC / 'muse_studio' / name).read_text(encoding='utf-8').replace('\r\n', '\n')
        assert src.count(marker) == 1, name
        head = src[: src.index(marker)]
        assert not re.search(r'^(import|from) ', head, re.M), name  # nothing but the docstring before it


# --- Amendment 2: autoprod, app and scripts/*.py are not lane send paths -----------------------------------------

SCRIPTS = sorted((SRC / "muse_studio" / "scripts").glob("*.py"))
GUARD_TOKEN = "RUNTIME_LANE_ENTRY_REFUSED"


@pytest.mark.parametrize("module,run", [
    ("autoprod", ["-m", "muse_studio.autoprod", "--help"]),
    ("app", ["-c", "import muse_studio.app"]),
])
def test_autoprod_and_app_refuse_in_lane_mode_with_valid_manifest(scratch, module, run):
    """Scratch tree with the real module copied in; the refusal happens before any `core` import."""
    tree, commit = make_tree(scratch, extra=(f"{module}.py",))
    manifest = write_manifest(scratch, tree, commit)
    env = _env(PYTHONPATH=str(tree / "src"), STUDIO_RUNTIME_MANIFEST=str(manifest), STUDIO_LANE_MODE="1")
    r = _run(run, env, tree)
    assert r.returncode == EXIT_REFUSED, r.stdout + r.stderr
    assert r.stderr.startswith(f"{GUARD_TOKEN}: {module}:"), r.stderr


@pytest.mark.parametrize("script", ["autoprod.py", "app.py"])
def test_autoprod_and_app_lane_mode_without_manifest_exit_7_as_script(script):
    r = _run([str(SRC / "muse_studio" / script)], _env(STUDIO_LANE_MODE="1"), SRC)
    assert r.returncode == EXIT_REFUSED, r.stderr
    assert r.stderr.startswith("RUNTIME_LANE_NO_MANIFEST:"), r.stderr


def test_scripts_dir_is_not_empty():
    assert len(SCRIPTS) >= 13


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_every_script_starts_with_the_lane_guard(script):
    import ast
    src = script.read_text(encoding="utf-8")
    body = ast.parse(src).body
    if body and isinstance(body[0], ast.Expr) and isinstance(getattr(body[0], "value", None), ast.Constant) \
            and isinstance(body[0].value.value, str):
        body = body[1:]  # module docstring
    first = body[0]
    assert isinstance(first, ast.If), script.name
    seg = ast.get_source_segment(src, first)
    assert "STUDIO_LANE_MODE" in seg and GUARD_TOKEN + ": " + script.name in seg and "SystemExit(7)" in seg, script.name
    # stdlib only, nothing from the package: the guard must work for `python scripts/x.py`
    assert "muse_studio" not in seg and "core" not in seg


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_every_script_refuses_in_lane_mode(script):
    """The guard fires before the script's own imports or code run (nothing else executes)."""
    r = _run([str(script)], _env(STUDIO_LANE_MODE="1"), SRC)
    assert r.returncode == EXIT_REFUSED, r.stdout + r.stderr
    assert r.stderr == f"{GUARD_TOKEN}: {script.name}\n", r.stderr
    assert r.stdout == ""


# --- manifest checks on a scratch git tree ---------------------------------------------------------------------

def test_matching_manifest_passes(scratch):
    tree, commit = make_tree(scratch)
    r = import_in_tree(tree, write_manifest(scratch, tree, commit))
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "OK True"


def test_matching_manifest_with_tree_key_passes_and_wrong_tree_fails(scratch):
    tree, commit = make_tree(scratch)
    assert import_in_tree(tree, write_manifest(scratch, tree, commit, {'tree': str(tree)})).returncode == 0
    r = import_in_tree(tree, write_manifest(scratch, tree, commit, {'tree': str(scratch / 'elsewhere')}))
    assert r.returncode == EXIT_REFUSED
    assert r.stderr.startswith("RUNTIME_MANIFEST_MISMATCH:")


def test_wrong_source_sha256_exits_7(scratch):
    tree, commit = make_tree(scratch)
    r = import_in_tree(tree, write_manifest(scratch, tree, commit, {'source_sha256': '0' * 64}))
    assert r.returncode == EXIT_REFUSED
    assert r.stderr.startswith("RUNTIME_MANIFEST_MISMATCH:") and "source_sha256" in r.stderr


def test_modified_tracked_file_exits_7(scratch):
    tree, commit = make_tree(scratch)
    manifest = write_manifest(scratch, tree, commit)
    (tree / "pyproject.toml").write_text("[project]\nname='changed'\n", encoding="utf-8")
    r = import_in_tree(tree, manifest)
    assert r.returncode == EXIT_REFUSED
    assert "source_sha256" in r.stderr


def test_pycache_and_data_dir_do_not_change_the_hash(scratch):
    tree, commit = make_tree(scratch)
    manifest = write_manifest(scratch, tree, commit)
    (tree / "src" / "muse_studio" / "__pycache__").mkdir()
    (tree / "src" / "muse_studio" / "__pycache__" / "x.cpython-311.pyc").write_bytes(b"\0")
    (tree / "src" / "muse_studio" / "data").mkdir()
    (tree / "src" / "muse_studio" / "data" / "accounts.json").write_text("[]", encoding="utf-8")
    (tree / "src" / "muse_studio" / "output").mkdir()
    (tree / "src" / "muse_studio" / "output" / "clip.mp4").write_bytes(b"x")
    r = import_in_tree(tree, manifest)
    assert r.returncode == 0, r.stderr


def test_untracked_importable_file_exits_7(scratch):
    tree, commit = make_tree(scratch)
    manifest = write_manifest(scratch, tree, commit)
    (tree / "src" / "muse_studio" / "extra_mod.py").write_text("X = 1\n", encoding="utf-8")
    r = import_in_tree(tree, manifest)
    assert r.returncode == EXIT_REFUSED
    assert r.stderr.startswith("RUNTIME_MANIFEST_MISMATCH:") and "untracked importable" in r.stderr
    (tree / "src" / "muse_studio" / "extra_mod.py").unlink()
    (tree / "src" / "muse_studio" / "notes.txt").write_text("n\n", encoding="utf-8")
    assert import_in_tree(tree, manifest).returncode == 0


def test_interpreter_exe_sha256_is_checked(scratch):
    tree, commit = make_tree(scratch)
    exe_hash = hashlib.sha256(Path(sys.executable).read_bytes()).hexdigest()
    assert import_in_tree(tree, write_manifest(scratch, tree, commit, {"python_exe_sha256": exe_hash})).returncode == 0
    r = import_in_tree(tree, write_manifest(scratch, tree, commit, {"python_exe_sha256": "0" * 64}))
    assert r.returncode == EXIT_REFUSED
    assert r.stderr.startswith("RUNTIME_MANIFEST_MISMATCH:") and "sha256" in r.stderr


@pytest.mark.parametrize("override", [
    {"python_version": "2.7.18"},
    {"python_executable": str(Path(sys.executable).parent / "definitely_not_python.exe")},
    {"commit": "0" * 40},
])
def test_interpreter_or_commit_mismatch_exits_7(scratch, override):
    tree, commit = make_tree(scratch)
    r = import_in_tree(tree, write_manifest(scratch, tree, commit, override))
    assert r.returncode == EXIT_REFUSED
    assert r.stderr.startswith("RUNTIME_MANIFEST_MISMATCH:")


def test_missing_or_garbled_manifest_exits_7(scratch):
    tree, _ = make_tree(scratch)
    r = import_in_tree(tree, scratch / "no_such_manifest.json")
    assert r.returncode == EXIT_REFUSED and r.stderr.startswith("RUNTIME_MANIFEST_MISMATCH:")
    bad = scratch / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    r = import_in_tree(tree, bad)
    assert r.returncode == EXIT_REFUSED and r.stderr.startswith("RUNTIME_MANIFEST_MISMATCH:")


# --- import origins --------------------------------------------------------------------------------------------

def _outside_pkg(scratch: Path, name: str) -> Path:
    outside = scratch / "outside"
    (outside / name).mkdir(parents=True, exist_ok=True)
    (outside / name / "__init__.py").write_text("", encoding="utf-8")
    return outside


@pytest.mark.parametrize("name", ["core", "film_pipeline", "film_studio"])
def test_module_loaded_from_outside_the_tree_fails_recheck(scratch, name):
    tree, commit = make_tree(scratch)
    manifest = write_manifest(scratch, tree, commit)
    outside = _outside_pkg(scratch, name)
    r = import_in_tree(tree, manifest,
                       body=f"sys.path.append({str(outside)!r})\nimport {name}\nb.recheck_import_origins()")
    assert r.returncode == EXIT_REFUSED, r.stdout + r.stderr
    assert r.stderr.startswith("RUNTIME_MANIFEST_MISMATCH:") and name in r.stderr


def test_module_from_outside_already_loaded_fails_at_import(scratch):
    tree, commit = make_tree(scratch)
    manifest = write_manifest(scratch, tree, commit)
    outside = _outside_pkg(scratch, "film_pipeline")
    r = import_in_tree(tree, manifest, pre=f"sys.path.append({str(outside)!r})\nimport film_pipeline")
    assert r.returncode == EXIT_REFUSED
    assert "film_pipeline" in r.stderr


def test_modules_inside_the_tree_pass_recheck(scratch):
    tree, commit = make_tree(scratch)
    manifest = write_manifest(scratch, tree, commit)
    r = import_in_tree(tree, manifest,
                       body=f"sys.path.append({str(tree / 'src' / 'muse_studio')!r})\nimport core\nb.recheck_import_origins()")
    assert r.returncode == 0, r.stderr


def test_bootstrap_runs_under_both_names(scratch):
    """Dual-import fallback: package name and top-level `_runtime_bootstrap` coexist; both pass, idempotent."""
    tree, commit = make_tree(scratch)
    manifest = write_manifest(scratch, tree, commit)
    r = import_in_tree(tree, manifest,
                       body=f"sys.path.append({str(tree / 'src' / 'muse_studio')!r})\n"
                            "import _runtime_bootstrap as b2\nb2.recheck_import_origins()\nb.recheck_import_origins()")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "OK True"
