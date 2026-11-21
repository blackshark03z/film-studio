"""M3 step 4b: `film_studio` skeleton (cli dispatch, paths resolver, runtime fingerprint helpers)."""
from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

from film_studio import cli, paths, runtime

REPO = Path(__file__).resolve().parents[1]
BOOTSTRAP = REPO / "src" / "muse_studio" / "_runtime_bootstrap.py"


def _git(tree: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-C", str(tree), *args],
                          check=True, capture_output=True, text=True).stdout.strip()


def _scratch_tree(tmp_path: Path) -> tuple[Path, str]:
    tree = tmp_path / "tree"
    (tree / "src" / "pkg").mkdir(parents=True)
    (tree / "constraints").mkdir()
    (tree / "src" / "pkg" / "__init__.py").write_text("X = 1\n", encoding="utf-8")
    (tree / "src" / "pkg" / "notes.txt").write_text("n\n", encoding="utf-8")
    (tree / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    (tree / "constraints" / "runtime.txt").write_text("a==1\n", encoding="utf-8")
    (tree / "README.md").write_text("not hashed\n", encoding="utf-8")
    _git(tree, "init", "-q")
    _git(tree, "add", "src", "pyproject.toml", "constraints", "README.md")
    _git(tree, "commit", "-q", "-m", "scratch")
    return tree, _git(tree, "rev-parse", "HEAD")


def _load_bootstrap(monkeypatch):
    monkeypatch.delenv("STUDIO_RUNTIME_MANIFEST", raising=False)
    monkeypatch.delenv("STUDIO_LANE_MODE", raising=False)
    spec = importlib.util.spec_from_file_location("_rb_under_test", BOOTSTRAP)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# --- paths -----------------------------------------------------------------------------------------------------

def test_paths_refuse_unset_env_under_pytest(monkeypatch):
    monkeypatch.delenv("MUSE_DATA_DIR", raising=False)
    monkeypatch.delenv("AFP_STATE_DIR", raising=False)
    with pytest.raises(RuntimeError, match="MUSE_DATA_DIR"):
        paths.muse_data_dir()
    with pytest.raises(RuntimeError, match="AFP_STATE_DIR"):
        paths.afp_state_dir()


def test_paths_use_env_and_defaults(monkeypatch, tmp_path):
    monkeypatch.setenv("MUSE_DATA_DIR", str(tmp_path / "m"))
    monkeypatch.setenv("AFP_STATE_DIR", str(tmp_path / "a"))
    assert paths.muse_data_dir() == tmp_path / "m"
    assert paths.afp_state_dir() == tmp_path / "a"
    monkeypatch.delenv("PYTEST_CURRENT_TEST")  # outside pytest the documented defaults apply
    monkeypatch.delenv("MUSE_DATA_DIR")
    monkeypatch.delenv("AFP_STATE_DIR")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))  # the home dir stays inside the test root (step 5 guard)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert paths.muse_data_dir() == tmp_path / "local" / "FilmStudio" / "muse-data"
    assert paths.afp_state_dir() == Path.home() / ".afp"
    assert Path.home() == tmp_path / "home"


# --- cli -------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("sub,step", [("runtime", "6")])
def test_unavailable_subcommands_exit_2(capsys, sub, step):
    assert cli.main([sub]) == 2
    assert f"not available until M3 step {step}" in capsys.readouterr().err


def test_test_subcommand_runs_the_runner_from_repo_root(monkeypatch):
    calls = []

    class Done:
        returncode = 3

    monkeypatch.setattr(cli.subprocess, "run", lambda cmd, **kw: calls.append((cmd, kw)) or Done())
    assert cli.main(["test", "--fast", "-k", "halt"]) == 3
    cmd, kw = calls[0]
    assert cmd == [sys.executable, str(REPO / "tools" / "run_all_tests.py"), "--fast", "-k", "halt"]
    assert Path(kw["cwd"]) == REPO


def test_help_lists_new_subcommands_and_defers_to_afp(capsys, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["studio"])
    with pytest.raises(SystemExit) as exc:
        cli.main(["--help"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    for word in ("muse", "test", "runtime", "afp-film", "usage: studio"):
        assert word in out
    assert "broker" in out  # the afp-film subcommand list follows


def test_other_subcommands_go_to_film_pipeline_unchanged(monkeypatch):
    seen = []
    monkeypatch.setattr(cli, "_film_pipeline_main", lambda argv: seen.append(argv) or 0)
    assert cli.main(["broker", "status", "--x"]) == 0
    assert cli.main(["muse", "prepare", "--film", "f"]) == 0  # existing afp-film handoff verbs keep working
    assert seen == [["broker", "status", "--x"], ["muse", "prepare", "--film", "f"]]


def test_muse_subcommand_runs_muse_cli_from_repo_root(monkeypatch):
    calls = []

    class Done:
        returncode = 5

    monkeypatch.setattr(cli.subprocess, "run", lambda cmd, **kw: calls.append((cmd, kw)) or Done())
    assert cli.main(["muse", "qc-audit", "--help"]) == 5
    cmd, kw = calls[0]
    assert cmd == [sys.executable, "-m", "muse_studio.cli", "qc-audit", "--help"]
    assert Path(kw["cwd"]) == REPO


# --- runtime fingerprint ---------------------------------------------------------------------------------------

def test_source_sha256_tracks_content_of_tracked_files_only(tmp_path):
    tree, commit = _scratch_tree(tmp_path)
    base = runtime.source_sha256(tree, commit)
    assert len(base) == 64
    (tree / "README.md").write_text("changed, outside the hashed roots\n", encoding="utf-8")
    (tree / "src" / "pkg" / "__pycache__").mkdir()
    (tree / "src" / "pkg" / "__pycache__" / "m.pyc").write_bytes(b"\0")
    (tree / "src" / "pkg" / "data").mkdir()
    (tree / "src" / "pkg" / "data" / "accounts.json").write_text("[]", encoding="utf-8")
    assert runtime.source_sha256(tree, commit) == base
    (tree / "src" / "pkg" / "notes.txt").write_text("edited\n", encoding="utf-8")
    assert runtime.source_sha256(tree, commit) != base


def test_untracked_importables(tmp_path):
    tree, commit = _scratch_tree(tmp_path)
    assert runtime.untracked_importables(tree, commit) == []
    (tree / "src" / "pkg" / "evil.py").write_text("", encoding="utf-8")
    (tree / "src" / "pkg" / "lib.dll").write_bytes(b"MZ")
    (tree / "src" / "pkg" / "ext.PYD").write_bytes(b"MZ")
    (tree / "constraints" / "x.py").write_text("", encoding="utf-8")
    (tree / "src" / "pkg" / "extra.txt").write_text("not importable", encoding="utf-8")
    (tree / "src" / "pkg" / "__pycache__").mkdir()
    (tree / "src" / "pkg" / "__pycache__" / "hidden.py").write_text("", encoding="utf-8")
    assert runtime.untracked_importables(tree, commit) == [
        "constraints/x.py", "src/pkg/evil.py", "src/pkg/ext.PYD", "src/pkg/lib.dll",
    ]


def test_bootstrap_and_runtime_compute_the_same_hash(tmp_path, monkeypatch):
    boot = _load_bootstrap(monkeypatch)
    tree, commit = _scratch_tree(tmp_path)
    (tree / "src" / "pkg" / "notes.txt").write_text("dirty working bytes\n", encoding="utf-8")
    assert boot.source_sha256(tree, commit) == runtime.source_sha256(tree, commit)
    if (REPO / ".git").exists():
        head = _git(REPO, "rev-parse", "HEAD")
        assert boot.source_sha256(REPO, head) == runtime.source_sha256(REPO, head)
