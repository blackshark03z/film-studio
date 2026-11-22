"""M3 step 6a, Pre-send gate H1: `pool_runner` and `lane` fail closed (exit 7, `RUNTIME_DATA_NOT_MIGRATED`) when
`<MUSE_DATA_DIR>/MIGRATED_FROM.json` is missing. Each check runs in a fresh interpreter against a scratch data dir."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

TOKEN = "RUNTIME_DATA_NOT_MIGRATED"
_ENTRIES = {
    "pool_runner": ["-m", "muse_studio.pool_runner", "capacity", "--simulate"],
    "lane": ["-m", "muse_studio.lane", "status"],
}


def _run(args, data_dir: Path, cwd: Path):
    env = dict(os.environ)
    env["MUSE_DATA_DIR"] = str(data_dir)  # inside the test root: the plugin keeps it
    env["MUSE_HALT_FILE"] = str(data_dir / "muse_halt.json")
    env["MUSE_LEASES_FILE"] = str(data_dir / "lane_leases.json")
    return subprocess.run([sys.executable, *args], cwd=str(cwd), env=env, capture_output=True, text=True, timeout=120)


def test_plugin_writes_a_test_marker_into_the_session_data_dir():
    marker = Path(os.environ["MUSE_DATA_DIR"]) / "MIGRATED_FROM.json"
    assert json.loads(marker.read_text(encoding="utf-8")) == {"test": True}


@pytest.mark.parametrize("entry", sorted(_ENTRIES))
def test_missing_marker_exits_7_with_token_and_creates_nothing(tmp_path, entry):
    data = tmp_path / "md"
    data.mkdir()
    res = _run(_ENTRIES[entry], data, tmp_path)
    assert res.returncode == 7, res.stderr[-800:]
    assert TOKEN in res.stderr
    assert list(data.iterdir()) == []  # no accounts.json, no profiles/: the check runs before core.config


@pytest.mark.parametrize("entry", sorted(_ENTRIES))
def test_missing_data_dir_exits_7_and_is_not_created(tmp_path, entry):
    data = tmp_path / "never_created"
    res = _run(_ENTRIES[entry], data, tmp_path)
    assert res.returncode == 7 and TOKEN in res.stderr
    assert not data.exists()


@pytest.mark.parametrize("content", ["", "not json", "[1, 2]"])
def test_unreadable_or_non_object_marker_exits_7(tmp_path, content):
    data = tmp_path / "md"
    data.mkdir()
    (data / "MIGRATED_FROM.json").write_text(content, encoding="utf-8")
    res = _run(_ENTRIES["pool_runner"], data, tmp_path)
    assert res.returncode == 7 and TOKEN in res.stderr


@pytest.mark.parametrize("entry", sorted(_ENTRIES))
def test_marker_present_lets_the_entry_run(tmp_path, entry):
    data = tmp_path / "md"
    data.mkdir()
    (data / "MIGRATED_FROM.json").write_text('{"test": true}', encoding="utf-8")
    res = _run(_ENTRIES[entry], data, tmp_path)
    assert res.returncode != 7 and TOKEN not in res.stderr, res.stderr[-800:]


_RUN_POOL = ["-m", "muse_studio.cli", "run-pool", "no_such_project_dir", "--simulate"]


def test_cli_run_pool_missing_marker_exits_7_and_creates_nothing(tmp_path):
    """Round A F1: the non-lane real send path `cli run-pool` is gated too, before `core.config` creates anything."""
    data = tmp_path / "md"
    data.mkdir()
    res = _run(_RUN_POOL, data, tmp_path)
    assert res.returncode == 7, res.stderr[-800:]
    assert TOKEN in res.stderr
    assert list(data.iterdir()) == []
    missing = tmp_path / "never_created"
    res = _run(_RUN_POOL, missing, tmp_path)
    assert res.returncode == 7 and TOKEN in res.stderr
    assert not missing.exists()


def test_cli_run_pool_with_marker_passes_the_gate(tmp_path):
    data = tmp_path / "md"
    data.mkdir()
    (data / "MIGRATED_FROM.json").write_text('{"test": true}', encoding="utf-8")
    res = _run(_RUN_POOL, data, tmp_path)
    assert res.returncode != 7 and TOKEN not in res.stderr, res.stderr[-800:]


def test_cli_other_subcommand_does_not_require_the_marker(tmp_path):
    data = tmp_path / "md"
    data.mkdir()
    res = _run(["-X", "utf8", "-m", "muse_studio.cli", "srt-audit", "--help"], data, tmp_path)
    assert res.returncode == 0 and TOKEN not in res.stderr, res.stderr[-800:]


def test_cli_run_pool_main_gates_in_process(tmp_path, monkeypatch):
    """In-process callers (`cli.main([...])`) hit the same gate via main()."""
    import muse_studio.cli as cli

    data = tmp_path / "md"
    data.mkdir()
    monkeypatch.setenv("MUSE_DATA_DIR", str(data))
    with pytest.raises(SystemExit) as exc:
        cli.main(["run-pool", str(tmp_path / "p"), "--simulate"])
    assert exc.value.code == 7


def test_bootstrap_token_is_part_of_the_token_set():
    from muse_studio import _runtime_bootstrap as rb

    assert rb.TOKEN_DATA_NOT_MIGRATED == TOKEN and rb.EXIT_RUNTIME_REFUSED == 7
