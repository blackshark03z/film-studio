"""M3 step 6a: `studio data migrate|rollback` and the machine halt path helper (plan section 1.4, Pre-send gate H1).

Only synthetic data under pytest's tmp_path. `accounts.json` and the profile file hold planted decoys: nothing of them
may ever reach stdout or stderr.
"""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from film_studio import cli as studio_cli
from film_studio import data_migrate
from film_studio.paths import machine_muse_halt_file

DECOY = "SECRET-DECOY-4f9a1c"
HALT_BYTES = b'{"reason": "OWNER_PAUSE", "lane": "x"}\n'


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_source(root: Path, name: str = "data") -> Path:
    src = root / name
    (src / "profiles" / "p1").mkdir(parents=True)
    (src / "profiles" / "p1" / "Cookies").write_bytes(DECOY.encode() + b"\x00\x01cookie")
    (src / "projects" / "film").mkdir(parents=True)
    (src / "projects" / "film" / "a.txt").write_text("hello", encoding="utf-8")
    (src / "output").mkdir()
    (src / "accounts.json").write_text(json.dumps([{"id": "a1", "password": DECOY}]), encoding="utf-8")
    (src / "accounts.json.bak_1").write_text("[]", encoding="utf-8")
    (src / "muse_halt.json").write_bytes(HALT_BYTES)
    (src / "lane_leases.json").write_text(json.dumps({"version": 1, "leases": {}, "projects": {}}), encoding="utf-8")
    return src


def _run(capsys, *argv: str):
    code = data_migrate.main(list(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


def _tree(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): _sha(p) for p in sorted(root.rglob("*")) if p.is_file()}


def test_migrate_happy_path_hashes_marker_and_rename(tmp_path, capsys):
    src = _make_source(tmp_path)
    before = _tree(src)
    dest = tmp_path / "new" / "muse-data"
    code, out, err = _run(capsys, "migrate", "--source", str(src), "--dest", str(dest))
    assert code == 0, err
    total = sum(f.stat().st_size for f in (tmp_path / "data.MOVED_PRE_M3").rglob("*") if f.is_file())
    assert f"PASS files={len(before)} bytes={total} renamed_to=data.MOVED_PRE_M3" in out
    moved = tmp_path / "data.MOVED_PRE_M3"
    assert not src.exists() and moved.is_dir()
    after = _tree(dest)
    after.pop("MIGRATED_FROM.json")
    marker = json.loads((dest / "MIGRATED_FROM.json").read_text(encoding="utf-8"))
    assert after == before == _tree(moved)  # every byte moved verbatim
    assert marker["files"] == before and "MIGRATED_FROM.json" not in marker["files"]
    assert marker["source"] == str(src) and marker["tool_version"] and marker["time"]
    assert marker["verbatim_sha256"] == {"muse_halt.json": hashlib.sha256(HALT_BYTES).hexdigest(),
                                         "lane_leases.json": before["lane_leases.json"]}
    assert (dest / "muse_halt.json").read_bytes() == HALT_BYTES
    assert (dest / "output").is_dir()  # an empty directory travels too


def test_migrate_prints_nothing_secret(tmp_path, capsys):
    src = _make_source(tmp_path)
    dest = tmp_path / "dest"
    code, out, err = _run(capsys, "migrate", "--source", str(src), "--dest", str(dest))
    assert code == 0
    text = out + err
    assert DECOY not in text and "accounts" not in text and "Cookies" not in text and "profiles" not in text
    # a refusal and a rollback are quiet as well
    src2 = _make_source(tmp_path, "data2")
    (tmp_path / "dest2").mkdir()
    (tmp_path / "dest2" / "accounts.json").write_text(DECOY, encoding="utf-8")
    code, out, err = _run(capsys, "migrate", "--source", str(src2), "--dest", str(tmp_path / "dest2"))
    assert code == 2 and DECOY not in out + err
    code, out, err = _run(capsys, "rollback", "--source", str(src), "--dest", str(dest))
    assert code == 0 and DECOY not in out + err


def test_dry_run_changes_nothing(tmp_path, capsys):
    src = _make_source(tmp_path)
    before = _tree(src)
    dest = tmp_path / "dest"
    code, out, err = _run(capsys, "migrate", "--source", str(src), "--dest", str(dest), "--dry-run")
    assert code == 0 and "DRY-RUN PASS" in out
    assert _tree(src) == before and not dest.exists() and not (tmp_path / "data.MOVED_PRE_M3").exists()


def test_refused_on_live_lease(tmp_path, capsys):
    src = _make_source(tmp_path)
    exp = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    (src / "lane_leases.json").write_text(json.dumps(
        {"version": 1, "leases": {"acc1": {"lane_id": "L1", "expires_at": exp}}, "projects": {}}), encoding="utf-8")
    before = _tree(src)
    code, out, err = _run(capsys, "migrate", "--source", str(src), "--dest", str(tmp_path / "dest"))
    assert code == 2 and "lease" in err and "acc1" not in err and "L1" not in err
    assert _tree(src) == before and not (tmp_path / "dest").exists()


def test_expired_lease_does_not_block(tmp_path, capsys):
    src = _make_source(tmp_path)
    exp = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    (src / "lane_leases.json").write_text(json.dumps(
        {"version": 1, "leases": {"acc1": {"lane_id": "L1", "expires_at": exp}}, "projects": {}}), encoding="utf-8")
    code, _out, err = _run(capsys, "migrate", "--source", str(src), "--dest", str(tmp_path / "dest"))
    assert code == 0, err


def test_refused_when_a_lock_has_a_live_holder(tmp_path, capsys):
    from muse_studio.core import lane_leases

    src = _make_source(tmp_path)
    (src / "accounts.lock").write_bytes(b"")
    with lane_leases._os_file_lock(src / "accounts.lock", timeout_s=5.0):
        code, _out, err = _run(capsys, "migrate", "--source", str(src), "--dest", str(tmp_path / "dest"))
    assert code == 2 and "accounts.lock" in err
    assert src.is_dir() and not (tmp_path / "dest").exists()
    code, _out, err = _run(capsys, "migrate", "--source", str(src), "--dest", str(tmp_path / "dest"))
    assert code == 0, err  # the lock was released


def test_refused_when_dest_halt_differs_from_source(tmp_path, capsys):
    src = _make_source(tmp_path)
    dest = tmp_path / "dest"
    dest.mkdir()
    newer = b'{"reason": "CAPTCHA"}\n'
    (dest / "muse_halt.json").write_bytes(newer)
    code, _out, err = _run(capsys, "migrate", "--source", str(src), "--dest", str(dest))
    assert code == 2 and "differs" in err
    assert (dest / "muse_halt.json").read_bytes() == newer and src.is_dir()
    assert sorted(p.name for p in dest.iterdir()) == ["muse_halt.json"]


def test_refused_on_non_empty_dest_even_with_identical_halt(tmp_path, capsys):
    src = _make_source(tmp_path)
    dest = tmp_path / "dest"
    dest.mkdir()
    (dest / "muse_halt.json").write_bytes(HALT_BYTES)
    code, _out, err = _run(capsys, "migrate", "--source", str(src), "--dest", str(dest))
    assert code == 2 and "not empty" in err
    assert sorted(p.name for p in dest.iterdir()) == ["muse_halt.json"] and src.is_dir()


def test_refused_when_moved_name_exists(tmp_path, capsys):
    src = _make_source(tmp_path)
    (tmp_path / "data.MOVED_PRE_M3").mkdir()
    code, _out, err = _run(capsys, "migrate", "--source", str(src), "--dest", str(tmp_path / "dest"))
    assert code == 2 and "MOVED_PRE_M3" in err and not (tmp_path / "dest").exists()


def test_refused_on_overlapping_paths(tmp_path, capsys):
    src = _make_source(tmp_path)
    code, _out, _err = _run(capsys, "migrate", "--source", str(src), "--dest", str(src / "inner"))
    assert code == 2 and not (src / "inner").exists()


def test_failed_verification_cleans_dest_and_keeps_source(tmp_path, capsys, monkeypatch):
    src = _make_source(tmp_path)
    before = _tree(src)
    real = data_migrate._sha256_file
    calls = {"n": 0}

    def flaky(path):
        calls["n"] += 1
        return "0" * 64 if calls["n"] == 3 else real(path)

    monkeypatch.setattr(data_migrate, "_sha256_file", flaky)
    dest = tmp_path / "dest"
    code, _out, err = _run(capsys, "migrate", "--source", str(src), "--dest", str(dest))
    assert code == 1 and "FAIL" in err
    assert _tree(src) == before and not any(dest.iterdir())


def test_rollback_restores_source_and_removes_dest(tmp_path, capsys):
    src = _make_source(tmp_path)
    before = _tree(src)
    dest = tmp_path / "dest"
    assert _run(capsys, "migrate", "--source", str(src), "--dest", str(dest))[0] == 0
    code, out, err = _run(capsys, "rollback", "--source", str(src), "--dest", str(dest))
    assert code == 0, err
    assert "ROLLBACK PASS" in out
    assert _tree(src) == before and not dest.exists() and not (tmp_path / "data.MOVED_PRE_M3").exists()


@pytest.mark.parametrize("change", ["edit", "extra", "delete"])
def test_rollback_refused_after_dest_changed(tmp_path, capsys, change):
    src = _make_source(tmp_path)
    dest = tmp_path / "dest"
    assert _run(capsys, "migrate", "--source", str(src), "--dest", str(dest))[0] == 0
    if change == "edit":
        (dest / "projects" / "film" / "a.txt").write_text("a lane wrote here", encoding="utf-8")
    elif change == "extra":
        (dest / "lane_leases.json.lock").write_bytes(b"")
    else:
        (dest / "projects" / "film" / "a.txt").unlink()
    code, _out, err = _run(capsys, "rollback", "--source", str(src), "--dest", str(dest))
    assert code == 2 and "changed" in err
    assert dest.is_dir() and not src.exists() and (tmp_path / "data.MOVED_PRE_M3").is_dir()


def test_rollback_refused_when_source_path_exists_again(tmp_path, capsys):
    src = _make_source(tmp_path)
    dest = tmp_path / "dest"
    assert _run(capsys, "migrate", "--source", str(src), "--dest", str(dest))[0] == 0
    src.mkdir()
    code, _out, err = _run(capsys, "rollback", "--source", str(src), "--dest", str(dest))
    assert code == 2 and "never overwrites" in err and dest.is_dir()


def test_rollback_refused_without_marker(tmp_path, capsys):
    src = _make_source(tmp_path)
    dest = tmp_path / "dest"
    dest.mkdir()
    code, _out, err = _run(capsys, "rollback", "--source", str(src), "--dest", str(dest))
    assert code == 2 and "MIGRATED_FROM.json" in err


def test_studio_data_subcommand_dispatches(tmp_path, capsys):
    src = _make_source(tmp_path)
    code = studio_cli.main(["data", "migrate", "--source", str(src), "--dest", str(tmp_path / "dest"), "--dry-run"])
    assert code == 0 and "DRY-RUN PASS" in capsys.readouterr().out


def test_test_root_guard_applies_to_the_tool(tmp_path, capsys):
    outside = Path(os.environ["FILM_STUDIO_TEST_ROOT"]).parent / "outside_scratch_not_created"
    code, _out, err = _run(capsys, "migrate", "--source", str(outside), "--dest", str(tmp_path / "d"))
    assert code == 1 and "test isolation" in err


# ---- machine halt path ----------------------------------------------------------------------------------------------
def test_machine_halt_file_defaults_under_muse_data_dir(tmp_path, monkeypatch):
    monkeypatch.delenv("MUSE_HALT_FILE", raising=False)
    monkeypatch.setenv("MUSE_DATA_DIR", str(tmp_path / "md"))
    got = machine_muse_halt_file()
    assert got.is_absolute() and got == (tmp_path / "md" / "muse_halt.json").resolve()


def test_machine_halt_file_env_wins_and_is_absolute(tmp_path, monkeypatch):
    monkeypatch.setenv("MUSE_HALT_FILE", str(tmp_path / "h" / ".." / "h" / "muse_halt.json"))
    got = machine_muse_halt_file()
    assert got.is_absolute() and ".." not in got.parts and got == (tmp_path / "h" / "muse_halt.json").resolve()


def test_machine_halt_file_keeps_the_test_guard(tmp_path, monkeypatch):
    outside = Path(os.environ["FILM_STUDIO_TEST_ROOT"]).parent / "real_halt" / "muse_halt.json"
    monkeypatch.setenv("MUSE_HALT_FILE", str(outside))
    with pytest.raises(RuntimeError, match="test isolation"):
        machine_muse_halt_file()


def test_studio_cli_exports_one_absolute_halt_file_to_children(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setenv("MUSE_HALT_FILE", "placeholder")  # makes monkeypatch restore the variable afterwards
    monkeypatch.delenv("MUSE_HALT_FILE")
    monkeypatch.setenv("MUSE_DATA_DIR", str(tmp_path / "md"))
    monkeypatch.setattr(studio_cli, "_film_pipeline_main", lambda argv: seen.update(env=os.environ.get("MUSE_HALT_FILE")) or 0)
    assert studio_cli.main(["status"]) == 0
    assert seen["env"] == str((tmp_path / "md" / "muse_halt.json").resolve())
    assert Path(seen["env"]).is_absolute()
