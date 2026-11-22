"""M3 step 6a: `studio data migrate|rollback` and the machine halt path helper (plan section 1.4, Pre-send gate H1).

Only synthetic data under pytest's tmp_path. `accounts.json` and the profile file hold planted decoys: nothing of them
may ever reach stdout or stderr.
"""
from __future__ import annotations

import codecs
import hashlib
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from film_studio import cli as studio_cli
from film_studio import data_migrate
from film_studio import paths as film_paths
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


def test_failed_verification_quarantines_dest_and_keeps_source(tmp_path, capsys, monkeypatch):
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
    assert code == 1 and "FAIL" in err and ".FAILED_" in err
    # the partial copy is moved aside, never deleted
    quarantined = [p for p in tmp_path.iterdir() if p.name.startswith("dest.FAILED_")]
    assert _tree(src) == before and not dest.exists() and len(quarantined) == 1
    assert (quarantined[0] / "muse_halt.json").read_bytes() == HALT_BYTES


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


def test_studio_cli_exports_the_halt_file_before_data_and_runtime(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setenv("MUSE_HALT_FILE", "placeholder")
    monkeypatch.delenv("MUSE_HALT_FILE")
    monkeypatch.setenv("MUSE_DATA_DIR", str(tmp_path / "md"))
    want = str((tmp_path / "md" / "muse_halt.json").resolve())
    monkeypatch.setattr(data_migrate, "main", lambda argv: seen.update(data=os.environ.get("MUSE_HALT_FILE")) or 0)
    monkeypatch.setattr(studio_cli, "_runtime_main", lambda prog, argv: seen.update(runtime=os.environ.get("MUSE_HALT_FILE")) or 0)
    assert studio_cli.main(["data", "migrate"]) == 0 and seen["data"] == want
    monkeypatch.delenv("MUSE_HALT_FILE")
    assert studio_cli.main(["runtime", "check"]) == 0 and seen["runtime"] == want


def test_pytest_plugin_gives_every_test_its_own_halt_file():
    """`studio test` does not export the machine halt: the pytest plugin points MUSE_HALT_FILE at a per-test scratch."""
    halt = Path(os.environ["MUSE_HALT_FILE"])
    assert halt.is_absolute() and Path(os.environ["FILM_STUDIO_TEST_ROOT"]).resolve() in halt.resolve().parents


# ---- (a) default parity with Muse --------------------------------------------------------------------------------
@pytest.mark.parametrize("halt_set", [False, True], ids=["halt-unset", "halt-set"])
@pytest.mark.parametrize("data_set", [False, True], ids=["data-unset", "data-set"])
@pytest.mark.parametrize("local_set", [False, True], ids=["local-unset", "local-set"])
def test_machine_halt_file_matches_the_one_muse_resolves(tmp_path, monkeypatch, local_set, data_set, halt_set):
    """Same answer as Muse in every env combination. The pytest plugin forces these variables into every child process,
    so this runs in-process; every default is pointed into `tmp_path` (home and LOCALAPPDATA), nothing real is read.
    Muse side: `halt_path()` when `MUSE_HALT_FILE` is set (it refuses to run unset under pytest), else the production
    resolution it falls back to, `_real_halt_file()`."""
    from muse_studio.core import send_halt

    home, local = tmp_path / "home", tmp_path / "local"
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOME", str(home))
    for name, value, on in (("LOCALAPPDATA", local, local_set), ("MUSE_DATA_DIR", tmp_path / "md", data_set),
                            ("MUSE_HALT_FILE", tmp_path / "h" / "muse_halt.json", halt_set)):
        monkeypatch.setenv(name, str(value)) if on else monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(film_paths, "_under_pytest", lambda: False)  # the unset-under-pytest guard is tested elsewhere;
    film = machine_muse_halt_file()  # the test-root guard still holds every path below tmp_path
    muse = send_halt.halt_path() if halt_set else send_halt._real_halt_file()
    assert film == Path(muse).resolve() and film.is_absolute()
    if not (halt_set or data_set):  # the default itself, not just agreement
        want = local / "FilmStudio" / "muse-data" if local_set else home / ".film-studio" / "muse-data"
        assert film == (want / "muse_halt.json").resolve()


def test_default_muse_data_dir_rejects_a_relative_localappdata(monkeypatch):
    from film_studio.paths import default_muse_data_dir

    monkeypatch.setenv("LOCALAPPDATA", "relative/dir")
    with pytest.raises(ValueError, match="absolute"):
        default_muse_data_dir()



@pytest.mark.parametrize("name,value", [("MUSE_DATA_DIR", "relative/md"), ("MUSE_DATA_DIR", "./md"),
                                        ("MUSE_HALT_FILE", "relative/muse_halt.json"),
                                        ("MUSE_HALT_FILE", "~/muse_halt.json")])
def test_machine_halt_file_refuses_values_muse_would_read_differently(monkeypatch, name, value):
    """A relative value (or a `~` halt value) would name a different file for Film Studio than for Muse (Muse refuses a relative data
    dir and reads `MUSE_HALT_FILE` verbatim), so the resolver fails closed instead of exporting a mismatched halt."""
    other = "MUSE_HALT_FILE" if name == "MUSE_DATA_DIR" else "MUSE_DATA_DIR"
    monkeypatch.delenv(other, raising=False)
    monkeypatch.setenv(name, value)
    monkeypatch.setattr(film_paths, "_under_pytest", lambda: False)
    with pytest.raises(ValueError, match="absolute"):
        machine_muse_halt_file()

# ---- (b) exclusion for the whole operation ---------------------------------------------------------------------------
def _lock_source(tmp_path: Path) -> Path:
    src = _make_source(tmp_path)
    for name in ("lane_leases.json.lock", "muse_halt.json.lock", "accounts.lock"):
        (src / name).write_bytes(b"")
    (src / "profiles" / "p1" / "Cookies.lock").write_bytes(b"")  # inside profiles/: never taken
    return src


def _busy(src: Path) -> dict:
    """Which lock files of `src` another process cannot take right now (tried with the Muse primitive, no waiting)."""
    from muse_studio.core import lane_leases

    out = {}
    for rel in ("lane_leases.json.lock", "muse_halt.json.lock", "accounts.lock", "profiles/p1/Cookies.lock"):
        try:
            with lane_leases._os_file_lock(src / rel, timeout_s=0.0):
                out[rel] = False
        except TimeoutError:
            out[rel] = True
    return out


class _SpyPopen(subprocess.Popen):
    procs: list = []

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        type(self).procs.append(self)


def test_locks_are_held_through_the_copy_and_released_after(tmp_path, capsys, monkeypatch):
    from muse_studio.core import send_halt

    src = _lock_source(tmp_path)
    seen = {}
    real_copy = data_migrate._copy_tree

    def copy_spy(source, dest, dirs, files):
        seen["busy"] = _busy(source)
        monkeypatch.setenv("MUSE_HALT_FILE", str(source / "muse_halt.json"))
        try:
            with send_halt.halt_file_lock(timeout_s=0.3):
                seen["halt_writer"] = "took the lock"
        except send_halt.HaltLockTimeout:
            seen["halt_writer"] = "timed out"
        return real_copy(source, dest, dirs, files)

    _SpyPopen.procs = []
    monkeypatch.setattr(data_migrate, "_copy_tree", copy_spy)
    monkeypatch.setattr(data_migrate.subprocess, "Popen", _SpyPopen)
    code, _out, err = _run(capsys, "migrate", "--source", str(src), "--dest", str(tmp_path / "dest"))
    assert code == 0, err
    assert seen["busy"] == {"lane_leases.json.lock": True, "muse_halt.json.lock": True, "accounts.lock": True,
                            "profiles/p1/Cookies.lock": False}
    assert seen["halt_writer"] == "timed out"  # the Muse halt writer takes muse_halt.json.lock: it is held
    assert _SpyPopen.procs and all(p.poll() is not None for p in _SpyPopen.procs)  # no holder child outlives the run
    moved = tmp_path / "data.MOVED_PRE_M3"
    assert not any(_busy(moved).values())


def test_holder_child_is_gone_after_a_refusal(tmp_path, capsys, monkeypatch):
    from muse_studio.core import lane_leases

    src = _lock_source(tmp_path)
    _SpyPopen.procs = []
    monkeypatch.setattr(data_migrate.subprocess, "Popen", _SpyPopen)
    with lane_leases._os_file_lock(src / "accounts.lock", timeout_s=5.0):
        code, _out, err = _run(capsys, "migrate", "--source", str(src), "--dest", str(tmp_path / "dest"))
    assert code == 2 and "accounts.lock" in err
    assert _SpyPopen.procs and all(p.poll() is not None for p in _SpyPopen.procs)
    assert not any(_busy(src).values())  # nothing is left holding a lock


def test_post_rename_difference_restores_the_source_and_quarantines_dest(tmp_path, capsys, monkeypatch):
    src = _make_source(tmp_path)
    before = _tree(src)
    real_rename = os.rename

    def late_writer(a, b, *rest, **kw):
        if Path(a) == src and str(b).endswith(".MOVED_PRE_M3"):
            (src / "late_halt.json").write_text("written after the hash check", encoding="utf-8")
        return real_rename(a, b, *rest, **kw)

    monkeypatch.setattr(os, "rename", late_writer)
    dest = tmp_path / "dest"
    code, _out, err = _run(capsys, "migrate", "--source", str(src), "--dest", str(dest))
    assert code == 1 and "POST_RENAME_VERIFY_FAILED" in err and "late_halt.json" in err
    assert _tree(src) == {**before, "late_halt.json": _sha(src / "late_halt.json")}  # restored, the late file kept
    assert not (tmp_path / "data.MOVED_PRE_M3").exists() and not dest.exists()
    quarantined = [p for p in tmp_path.iterdir() if p.name.startswith("dest.FAILED_")]
    assert len(quarantined) == 1 and (quarantined[0] / "muse_halt.json").read_bytes() == HALT_BYTES


def test_recreated_source_path_after_rename_is_reported_and_nothing_is_deleted(tmp_path, capsys, monkeypatch):
    src = _make_source(tmp_path)
    real_rename = os.rename

    def recreate(a, b, *rest, **kw):
        real_rename(a, b, *rest, **kw)
        if Path(a) == src and str(b).endswith(".MOVED_PRE_M3"):
            src.mkdir()

    monkeypatch.setattr(os, "rename", recreate)
    dest = tmp_path / "dest"
    code, _out, err = _run(capsys, "migrate", "--source", str(src), "--dest", str(dest))
    assert code == 1 and "SOURCE_RECREATED_AFTER_RENAME" in err
    assert (tmp_path / "data.MOVED_PRE_M3" / "muse_halt.json").read_bytes() == HALT_BYTES  # the backup stays put
    assert src.is_dir() and not dest.exists()
    assert len([p for p in tmp_path.iterdir() if p.name.startswith("dest.FAILED_")]) == 1


# ---- (c) rollback never deletes unverified data ----------------------------------------------------------------------
def test_rollback_with_a_halt_written_during_the_move_keeps_everything(tmp_path, capsys, monkeypatch):
    src = _make_source(tmp_path)
    before = _tree(src)
    dest = tmp_path / "dest"
    assert _run(capsys, "migrate", "--source", str(src), "--dest", str(dest))[0] == 0
    dest_before = _tree(dest)
    real_rename = os.rename

    def late_halt(a, b, *rest, **kw):
        if Path(a) == dest and ".ROLLBACK_" in str(b):
            (dest / "late_halt.json").write_text("a lane halted just now", encoding="utf-8")
        return real_rename(a, b, *rest, **kw)

    monkeypatch.setattr(os, "rename", late_halt)
    code, _out, err = _run(capsys, "rollback", "--source", str(src), "--dest", str(dest))
    assert code == 1 and "ROLLBACK_MISMATCH" in err and "late_halt.json" in err
    assert "a lane halted just now" not in err  # names only, never contents
    assert _tree(dest) == {**dest_before, "late_halt.json": _sha(dest / "late_halt.json")}  # dest restored, nothing lost
    assert _tree(tmp_path / "data.MOVED_PRE_M3") == before and not src.exists()
    assert not [p for p in tmp_path.iterdir() if ".ROLLBACK_" in p.name]


def test_rollback_leaves_no_quarantine_behind(tmp_path, capsys):
    src = _make_source(tmp_path)
    dest = tmp_path / "dest"
    assert _run(capsys, "migrate", "--source", str(src), "--dest", str(dest))[0] == 0
    assert _run(capsys, "rollback", "--source", str(src), "--dest", str(dest))[0] == 0
    assert sorted(p.name for p in tmp_path.iterdir()) == ["data"]


# ---- (6d) staging publish, recreated destination, ACLs -------------------------------------------------------------
def _staging(tmp_path: Path) -> list[Path]:
    return sorted(p for p in tmp_path.iterdir() if ".STAGING_" in p.name)


def _failed(tmp_path: Path) -> list[Path]:
    return sorted(p for p in tmp_path.iterdir() if p.name.startswith("dest.FAILED_"))


def test_dest_appearing_before_the_publish_is_never_touched(tmp_path, capsys, monkeypatch):
    src = _make_source(tmp_path)
    before = _tree(src)
    dest = tmp_path / "dest"
    real_rename = os.rename

    def late_dest(a, b, *rest, **kw):
        real_rename(a, b, *rest, **kw)
        if Path(a) == src and str(b).endswith(".MOVED_PRE_M3"):  # a halt writer creates the destination right now
            dest.mkdir()
            (dest / "muse_halt.json").write_text("a newer halt", encoding="utf-8")

    monkeypatch.setattr(os, "rename", late_dest)
    code, _out, err = _run(capsys, "migrate", "--source", str(src), "--dest", str(dest))
    assert code == 1 and "MIGRATE_DEST_APPEARED" in err and "muse_halt.json" in err
    assert "a newer halt" not in err  # names only
    assert _tree(src) == before and not (tmp_path / "data.MOVED_PRE_M3").exists()  # the backup went back
    assert _tree(dest) == {"muse_halt.json": hashlib.sha256(b"a newer halt").hexdigest()}  # untouched
    kept = _staging(tmp_path)
    assert len(kept) == 1 and (kept[0] / "muse_halt.json").read_bytes() == HALT_BYTES  # the verified copy is kept
    assert (kept[0] / "MIGRATED_FROM.json").is_file()


def test_migrate_never_writes_into_the_live_destination_name(tmp_path, capsys, monkeypatch):
    """Everything is built under the staging name; the destination name only ever appears through the final rename."""
    src = _make_source(tmp_path)
    dest = tmp_path / "dest"
    seen = []
    real_hash = data_migrate._sha256_file

    def spy(path):
        seen.append(dest.exists())
        return real_hash(path)

    monkeypatch.setattr(data_migrate, "_sha256_file", spy)
    code, _out, err = _run(capsys, "migrate", "--source", str(src), "--dest", str(dest))
    assert code == 0, err
    assert seen and not any(seen[: len(seen) // 2])  # copy and verify happened while dest did not exist yet
    assert dest.is_dir() and not _staging(tmp_path)


def test_empty_precreated_dest_is_replaced_by_the_publish(tmp_path, capsys):
    src = _make_source(tmp_path)
    dest = tmp_path / "dest"
    dest.mkdir()
    code, _out, err = _run(capsys, "migrate", "--source", str(src), "--dest", str(dest))
    assert code == 0, err
    assert (dest / "MIGRATED_FROM.json").is_file() and not _staging(tmp_path)


def test_post_publish_manifest_mismatch_is_undone(tmp_path, capsys, monkeypatch):
    src = _make_source(tmp_path)
    before = _tree(src)
    dest = tmp_path / "dest"
    real_rename = os.rename

    def tamper(a, b, *rest, **kw):
        real_rename(a, b, *rest, **kw)
        if Path(b) == dest and ".STAGING_" in str(a):
            (dest / "late_halt.json").write_text("written right after the publish", encoding="utf-8")

    monkeypatch.setattr(os, "rename", tamper)
    code, _out, err = _run(capsys, "migrate", "--source", str(src), "--dest", str(dest))
    assert code == 1 and "POST_PUBLISH_VERIFY_FAILED" in err and "late_halt.json" in err
    assert _tree(src) == before and not dest.exists() and not (tmp_path / "data.MOVED_PRE_M3").exists()
    kept = _staging(tmp_path)
    assert len(kept) == 1 and (kept[0] / "late_halt.json").is_file() and (kept[0] / "muse_halt.json").is_file()


def test_rollback_detects_a_destination_recreated_after_the_quarantine(tmp_path, capsys, monkeypatch):
    src = _make_source(tmp_path)
    before = _tree(src)
    dest = tmp_path / "dest"
    assert _run(capsys, "migrate", "--source", str(src), "--dest", str(dest))[0] == 0
    dest_before = _tree(dest)
    real_rename = os.rename

    def recreate(a, b, *rest, **kw):
        real_rename(a, b, *rest, **kw)
        if Path(a) == tmp_path / "data.MOVED_PRE_M3" and Path(b) == src:  # a halt writer publishes in the old place
            dest.mkdir()
            (dest / "muse_halt.json").write_text("halt written into the recreated dest", encoding="utf-8")

    monkeypatch.setattr(os, "rename", recreate)
    code, _out, err = _run(capsys, "rollback", "--source", str(src), "--dest", str(dest))
    assert code == 1 and "ROLLBACK_DEST_RECREATED" in err and "muse_halt.json" in err and "by hand" in err
    assert "halt written into the recreated dest" not in err
    assert _tree(src) == before  # the source is restored
    quarantine = [p for p in tmp_path.iterdir() if ".ROLLBACK_" in p.name]
    assert len(quarantine) == 1 and _tree(quarantine[0]) == dest_before  # the old destination is kept whole
    assert _tree(dest) == {"muse_halt.json": hashlib.sha256(b"halt written into the recreated dest").hexdigest()}


def test_rollback_refused_when_the_source_name_exists_and_nothing_changes(tmp_path, capsys):
    src = _make_source(tmp_path)
    dest = tmp_path / "dest"
    assert _run(capsys, "migrate", "--source", str(src), "--dest", str(dest))[0] == 0
    dest_before = _tree(dest)
    moved_before = _tree(tmp_path / "data.MOVED_PRE_M3")
    src.mkdir()
    (src / "muse_halt.json").write_text("a new halt in the source name", encoding="utf-8")
    code, _out, err = _run(capsys, "rollback", "--source", str(src), "--dest", str(dest))
    assert code == 2 and "never overwrites" in err
    assert _tree(dest) == dest_before and _tree(tmp_path / "data.MOVED_PRE_M3") == moved_before
    assert (src / "muse_halt.json").read_text(encoding="utf-8") == "a new halt in the source name"
    assert not [p for p in tmp_path.iterdir() if ".ROLLBACK_" in p.name]


# ---- ACLs (plan section 1.4: preserved or refused) -------------------------------------------------------------------
needs_windows = pytest.mark.skipif(os.name != "nt" or not shutil.which("robocopy") or not shutil.which("icacls"),
                                   reason="Windows robocopy/icacls only")


def test_posix_copy_records_posix_copystat(tmp_path, capsys):
    if os.name == "nt":
        pytest.skip("POSIX branch")
    src = _make_source(tmp_path)
    dest = tmp_path / "dest"
    code, out, err = _run(capsys, "migrate", "--source", str(src), "--dest", str(dest))
    assert code == 0, err
    assert "acl_method=posix-copystat" in out
    assert json.loads((dest / "MIGRATED_FROM.json").read_text(encoding="utf-8"))["acl_method"] == "posix-copystat"


OWNER_BASE = "O:BA"
DACL_BASE = "D:PAI(A;;FA;;;BA)(A;;FA;;;SY)(A;;0x1200a9;;;BU)"
SDDL_BASE = (OWNER_BASE, DACL_BASE)


def _fake_sddl(monkeypatch, staging_edit=None, source_edit=None):
    """Mock the PowerShell enumeration: every expected path of the tree gets the same (owner, DACL) tuple; the edits change one side."""
    def fake(root):
        m = {rel: SDDL_BASE for rel in data_migrate._expected_rels(root)}
        edit = staging_edit if ".STAGING_" in str(root) else source_edit
        if edit:
            edit(m)
        return m

    monkeypatch.setattr(data_migrate, "_sddl_map", fake)


def _copy2_only(monkeypatch):
    monkeypatch.setattr(data_migrate, "_robocopy_exe", lambda: None)
    monkeypatch.setattr(data_migrate, "_icacls_restore", lambda s, d: True)


@needs_windows
def test_robocopy_missing_uses_copy2_then_icacls(tmp_path, capsys, monkeypatch):
    src = _make_source(tmp_path)
    before = _tree(src)
    _copy2_only(monkeypatch)
    _fake_sddl(monkeypatch)  # the full populated tree is enumerated on both sides
    dest = tmp_path / "dest"
    code, out, err = _run(capsys, "migrate", "--source", str(src), "--dest", str(dest))
    assert code == 0, err
    assert "acl_method=icacls" in out
    marker = json.loads((dest / "MIGRATED_FROM.json").read_text(encoding="utf-8"))
    assert marker["acl_method"] == "icacls" and marker["files"] == before


@needs_windows
def test_failed_restore_with_everything_verified_equal_is_sddl_verified(tmp_path, capsys, monkeypatch):
    src = _make_source(tmp_path)
    monkeypatch.setattr(data_migrate, "_robocopy_exe", lambda: None)
    monkeypatch.setattr(data_migrate, "_icacls_restore", lambda s, d: False)
    _fake_sddl(monkeypatch)
    dest = tmp_path / "dest"
    code, out, err = _run(capsys, "migrate", "--source", str(src), "--dest", str(dest))
    assert code == 0, err
    assert "acl_method=sddl-verified" in out
    assert json.loads((dest / "MIGRATED_FROM.json").read_text(encoding="utf-8"))["acl_method"] == "sddl-verified"


@needs_windows
def test_robocopy_without_security_rights_falls_back_to_icacls(tmp_path, capsys, monkeypatch):
    src = _make_source(tmp_path)
    calls = []
    real = data_migrate._robocopy

    def fake(exe, source, dest, flags):
        calls.append(flags)
        return 8 if flags == "DATS" else real(exe, source, dest, flags)

    monkeypatch.setattr(data_migrate, "_robocopy", fake)
    monkeypatch.setattr(data_migrate, "_icacls_restore", lambda s, d: True)
    _fake_sddl(monkeypatch)
    dest = tmp_path / "dest"
    code, out, err = _run(capsys, "migrate", "--source", str(src), "--dest", str(dest))
    assert code == 0, err
    assert calls == ["DATS", "DAT"] and "acl_method=icacls" in out
    assert json.loads((dest / "MIGRATED_FROM.json").read_text(encoding="utf-8"))["acl_method"] == "icacls"


class _FakeNtOs:
    """`os` as seen by data_migrate on any platform: `name == "nt"`, everything else forwarded."""
    name = "nt"

    def __getattr__(self, attr):
        return getattr(os, attr)


def _dacl_chain(monkeypatch, tmp_path, dacl_write):
    """`_copy_tree` on a faked Windows where robocopy and icacls leave a DACL difference until `_dacl_write` fixes it."""
    state = {"fixed": False, "writes": 0}
    monkeypatch.setattr(data_migrate, "os", _FakeNtOs())
    monkeypatch.setattr(data_migrate, "_robocopy_exe", lambda: "robocopy")
    monkeypatch.setattr(data_migrate, "_robocopy", lambda exe, s, d, flags: 0 if flags == "DAT" else 8)
    monkeypatch.setattr(data_migrate, "_icacls_restore", lambda s, d: False)
    monkeypatch.setattr(data_migrate, "_acl_diff", lambda s, d: [] if state["fixed"] else ["x [DACL]"])

    def fake_write(s, d):
        state["writes"] += 1
        ok = dacl_write(state)
        return ok

    monkeypatch.setattr(data_migrate, "_dacl_write", fake_write)
    return state


def test_copy_tree_records_dacl_write_when_the_owner_write_fixes_the_diff(monkeypatch, tmp_path):
    def fix(state):
        state["fixed"] = True
        return True

    state = _dacl_chain(monkeypatch, tmp_path, fix)
    assert data_migrate._copy_tree(tmp_path / "s", tmp_path / "d", [], []) == "dacl-write"
    assert state["writes"] == 1


@pytest.mark.parametrize("fixes", [False, True], ids=["write-returns-false", "diff-remains"])
def test_copy_tree_refuses_when_the_dacl_write_does_not_deliver(monkeypatch, tmp_path, fixes):
    def no_fix(state):
        return fixes  # True: the write claims success but `_acl_diff` still reports a difference

    _dacl_chain(monkeypatch, tmp_path, no_fix)
    with pytest.raises(data_migrate.Failed, match="MIGRATE_ACL_NOT_PRESERVED") as exc:
        data_migrate._copy_tree(tmp_path / "s", tmp_path / "d", [], [])
    assert all(m in str(exc.value) for m in ("icacls", "DACL write", "robocopy"))


@needs_windows
def test_dacl_write_returns_false_instead_of_raising(tmp_path, monkeypatch):
    """An enumeration error or a path-set mismatch is a plain False (the caller refuses), never an exception."""
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.mkdir()
    dst.mkdir()

    def boom(_path):
        raise RuntimeError("enumeration failed")

    monkeypatch.setattr(data_migrate, "_sddl_map", boom)
    assert data_migrate._dacl_write(src, dst) is False
    maps = {src: {".": ("O:x", "D:(A;;FA;;;SY)"), "a": ("O:x", "D:(A;;FA;;;SY)")}, dst: {".": ("O:x", "D:")}}
    monkeypatch.setattr(data_migrate, "_sddl_map", lambda p: maps[p])
    assert data_migrate._dacl_write(src, dst) is False


@needs_windows
def test_dacl_write_carries_capability_aces_and_non_inherited_dacls(tmp_path):
    """A plain data copy loses an explicit capability-SID ACE and the non-auto-inherited DACL flags; the owner DACL write restores both."""
    src = tmp_path / "src"
    (src / "dir" / "subdir").mkdir(parents=True)
    (src / "dir" / "subdir" / "f.txt").write_text("x", encoding="utf-8")
    (src / "dir" / "g.txt").write_text("y", encoding="utf-8")
    grant = subprocess.run(["icacls", str(src / "dir" / "subdir"), "/grant", "*S-1-15-3-1024-1:(OI)(CI)(RX)"],
                           capture_output=True, text=True)
    assert grant.returncode == 0, grant.stdout[-200:]
    # a protected DACL (no auto-inherit flag) on one file: inherited ACEs become explicit
    prot = subprocess.run(["icacls", str(src / "dir" / "g.txt"), "/inheritance:d"], capture_output=True, text=True)
    assert prot.returncode == 0, prot.stdout[-200:]
    dst = tmp_path / "dst"
    shutil.copytree(src, dst)  # data only, no ACLs
    assert data_migrate._acl_diff(src, dst)
    assert data_migrate._dacl_write(src, dst) is True
    assert data_migrate._acl_diff(src, dst) == []


@needs_windows
def test_robocopy_failure_is_a_failed_migration_and_the_source_is_untouched(tmp_path, capsys, monkeypatch):
    src = _make_source(tmp_path)
    before = _tree(src)
    monkeypatch.setattr(data_migrate, "_robocopy", lambda *a: 8)
    dest = tmp_path / "dest"
    code, _out, err = _run(capsys, "migrate", "--source", str(src), "--dest", str(dest))
    assert code == 1 and "robocopy failed" in err
    assert _tree(src) == before and not (tmp_path / "data.MOVED_PRE_M3").exists() and not dest.exists()


def _swap_aces(dacl: str) -> str:
    return dacl.replace("(A;;FA;;;BA)(A;;FA;;;SY)", "(A;;FA;;;SY)(A;;FA;;;BA)")


def _boom(_m):
    raise data_migrate.Failed("ACL_VERIFY_FAILED: the ACL enumeration exited with 1")


_FILE = "projects/film/a.txt"
_BAD_ENUMERATIONS = {
    "difference": (lambda m: m.update({_FILE: (OWNER_BASE, DACL_BASE.replace("0x1200a9", "FA"))}), None),
    "dacl-order": (lambda m: m.update({_FILE: (OWNER_BASE, _swap_aces(DACL_BASE))}), None),
    "protection-flag": (lambda m: m.update({"projects": (OWNER_BASE, DACL_BASE.replace("D:PAI", "D:AI"))}), None),
    "owner": (lambda m: m.update({_FILE: ("O:SY", DACL_BASE)}), None),
    "missing-on-staging": (lambda m: m.pop(_FILE), None),
    "missing-on-source": (None, lambda m: m.pop(_FILE)),
    "same-path-missing-on-both": (lambda m: m.pop(_FILE), lambda m: m.pop(_FILE)),
    "root-missing-on-both": (lambda m: m.pop("."), lambda m: m.pop(".")),
    "extra-path": (lambda m: m.update({"ghost.txt": SDDL_BASE}), None),
    "extra-path-on-both": (lambda m: m.update({"ghost.txt": SDDL_BASE}), lambda m: m.update({"ghost.txt": SDDL_BASE})),
    "empty-enumeration": (lambda m: m.clear(), lambda m: m.clear()),
    "failed-enumeration": (_boom, None),
}


@needs_windows
@pytest.mark.parametrize("case", sorted(_BAD_ENUMERATIONS))
def test_acl_problem_refuses_with_the_token_and_deletes_nothing(tmp_path, capsys, monkeypatch, case):
    src = _make_source(tmp_path)
    before = _tree(src)
    dest = tmp_path / "dest"
    staging_edit, source_edit = _BAD_ENUMERATIONS[case]
    _copy2_only(monkeypatch)  # claims success; the verification decides
    _fake_sddl(monkeypatch, staging_edit, source_edit)
    code, _out, err = _run(capsys, "migrate", "--source", str(src), "--dest", str(dest))
    assert code == 1 and "MIGRATE_ACL_NOT_PRESERVED" in err and ".FAILED_" in err, err
    assert _tree(src) == before and not (tmp_path / "data.MOVED_PRE_M3").exists() and not dest.exists()
    kept = _failed(tmp_path)
    assert len(kept) == 1 and (kept[0] / "muse_halt.json").read_bytes() == HALT_BYTES  # the copy is kept, not deleted
    assert not _staging(tmp_path)


def _two_trees(tmp_path: Path) -> tuple[Path, Path]:
    src = _make_source(tmp_path)
    staging = tmp_path / "dest.STAGING_x"
    shutil.copytree(src, staging)
    return src, staging


def test_acl_diff_is_empty_when_owner_and_dacl_match(tmp_path, monkeypatch):
    src, staging = _two_trees(tmp_path)
    _fake_sddl(monkeypatch)
    assert data_migrate._acl_diff(src, staging) == []


@pytest.mark.parametrize("case", sorted(_BAD_ENUMERATIONS))
def test_acl_diff_reports_a_problem_for_every_bad_enumeration(tmp_path, monkeypatch, case):
    src, staging = _two_trees(tmp_path)
    staging_edit, source_edit = _BAD_ENUMERATIONS[case]
    _fake_sddl(monkeypatch, staging_edit, source_edit)
    assert data_migrate._acl_diff(src, staging)


def test_acl_diff_tells_apart_dacls_that_differ_only_before_a_quoted_conditional_ace(tmp_path, monkeypatch):
    # Codex counterexample: parentheses and `D:` inside a quoted conditional-ACE string must not hide an ACE difference.
    cond = '(XA;;FR;;;WD;(@User.Title == "))D:"))'
    src, staging = _two_trees(tmp_path)
    _fake_sddl(monkeypatch, lambda m: m.update({_FILE: ("O:BA", "D:PAI(A;;FA;;;BA)" + cond)}),
               lambda m: m.update({_FILE: ("O:BA", "D:PAI(A;;FR;;;BA)" + cond)}))
    assert data_migrate._acl_diff(src, staging) == [f"{_FILE} [DACL]"]


def _fake_powershell(monkeypatch, returncode=0, stdout=b"", raises=None):
    monkeypatch.setattr(data_migrate, "_powershell_exe", lambda: "powershell")

    def run(cmd, **kw):
        if raises:
            raise raises
        return subprocess.CompletedProcess(cmd, returncode, stdout, b"")

    monkeypatch.setattr(data_migrate.subprocess, "run", run)


_ROW = b'[{"rel": ".", "owner": "O:BA", "dacl": "D:P"}]'


@pytest.mark.parametrize("kw", [
    {"returncode": 1, "stdout": _ROW},
    {"stdout": b"not json"},
    {"stdout": b""},
    {"stdout": b"[]"},
    {"stdout": _ROW.strip(b"[]")},
    {"stdout": b'[{"rel": ".", "owner": "", "dacl": "D:P"}]'},
    {"stdout": b'[{"rel": ".", "owner": "O:BA", "dacl": ""}]'},
    {"stdout": b'[{"rel": ".", "owner": "BA", "dacl": "D:P"}]'},
    {"stdout": b'[{"rel": ".", "owner": "O:BA", "dacl": "P"}]'},
    {"stdout": b'[{"rel": ".", "owner": "O:BA"}]'},
    {"stdout": b'[{"rel": ".", "dacl": "D:P"}]'},
    {"stdout": b'[{"rel": ".", "owner": null, "dacl": "D:P"}]'},
    {"stdout": b'[{"rel": ".", "owner": "O:BA", "dacl": 5}]'},
    {"stdout": b'[{"rel": ".", "owner": ["O:BA"], "dacl": "D:P"}]'},
    {"stdout": b'[{"rel": ".", "sddl": "O:BAD:P"}]'},
    {"stdout": b'[{"rel": ".", "owner": "O:BA", "dacl": "D:P"}, {"rel": ".", "owner": "O:BA", "dacl": "D:P"}]'},
    {"stdout": b'[{"owner": "O:BA", "dacl": "D:P"}]'},
    {"raises": subprocess.TimeoutExpired("powershell", 1)},
], ids=["exit-code", "not-json", "empty-output", "empty-list", "not-a-list", "empty-owner", "empty-dacl", "owner-no-prefix",
        "dacl-no-prefix", "no-dacl", "no-owner", "null-owner", "dacl-not-string", "owner-not-string", "old-sddl-field",
        "duplicate", "no-rel", "timeout"])
def test_sddl_map_fails_closed(monkeypatch, kw):
    _fake_powershell(monkeypatch, **kw)
    with pytest.raises(data_migrate.Failed, match="ACL_VERIFY_FAILED"):
        data_migrate._sddl_map(Path("x"))


def test_sddl_map_parses_the_enumeration(monkeypatch):
    rows = (b'[{"rel": ".", "owner": "O:BA", "dacl": "D:P"}, '
            b'{"rel": "a b/c.txt", "owner": "O:SY", "dacl": "D:AI"}]')
    _fake_powershell(monkeypatch, stdout=codecs.BOM_UTF8 + rows)
    assert data_migrate._sddl_map(Path("x")) == {".": ("O:BA", "D:P"), "a b/c.txt": ("O:SY", "D:AI")}


@needs_windows
def test_sddl_map_enumerates_the_whole_real_tree(tmp_path):
    f = tmp_path / "dir with spaces (x)" / "a.txt"
    f.parent.mkdir()
    f.write_text("x", encoding="utf-8")
    (tmp_path / "[br]").mkdir()
    got = data_migrate._sddl_map(tmp_path)
    assert set(got) == data_migrate._expected_rels(tmp_path) == {".", "dir with spaces (x)", "dir with spaces (x)/a.txt", "[br]"}
    assert all(o.startswith("O:") and d.startswith("D:") for o, d in got.values())


def _aces(path: Path) -> list:
    """The ACE entries of `path` from `icacls`, parsed without the path text: the leading path of the first line is
    stripped by prefix, every entry is `who:(perm)(perm)...` and is matched on its own."""
    import re

    text = subprocess.run(["icacls", str(path)], capture_output=True, text=True).stdout
    ace = re.compile(r"^(.+?):((?:\([^()]*\))+)$")
    found = []
    for i, line in enumerate(text.splitlines()):
        if not line.strip() or line.startswith("Successfully processed"):
            continue
        if i == 0 and line.startswith(str(path)):
            line = line[len(str(path)):]
        m = ace.match(line.strip())
        if m:
            found.append(f"{m.group(1)}:{m.group(2)}")
    return sorted(found)


@needs_windows
def test_plain_tree_migrates_with_a_verified_acl_method(tmp_path, capsys):
    src = _make_source(tmp_path)
    dest = tmp_path / "dest"
    code, out, err = _run(capsys, "migrate", "--source", str(src), "--dest", str(dest))
    assert code == 0, err
    assert json.loads((dest / "MIGRATED_FROM.json").read_text(encoding="utf-8"))["acl_method"] in (
        "robocopy", "icacls", "sddl-verified", "dacl-write")


@needs_windows
def test_extra_ace_survives_the_move_or_the_move_is_refused(tmp_path, capsys):
    """An explicit extra ACE must reach the copy (robocopy or icacls). An account that cannot write NTFS security
    (no restore rights) cannot carry it: then the move must be refused with MIGRATE_ACL_NOT_PRESERVED and nothing lost."""
    src = _make_source(tmp_path)
    before = _tree(src)
    target = src / "projects" / "film" / "a.txt"
    grant = subprocess.run(["icacls", str(target), "/grant", "*S-1-5-32-545:(R)"], capture_output=True, text=True)
    assert grant.returncode == 0, grant.stdout[-200:]
    want = _aces(target)
    assert any(a.endswith(":(R)") and "Users" in a for a in want), "the extra ACE was not set"
    dest = tmp_path / "dest"
    code, _out, err = _run(capsys, "migrate", "--source", str(src), "--dest", str(dest))
    if code == 0:
        marker = json.loads((dest / "MIGRATED_FROM.json").read_text(encoding="utf-8"))
        assert marker["acl_method"] in ("robocopy", "icacls", "dacl-write")
        assert _aces(dest / "projects" / "film" / "a.txt") == want
    else:
        assert code == 1 and "MIGRATE_ACL_NOT_PRESERVED" in err
        assert _tree(src) == before and not dest.exists() and not (tmp_path / "data.MOVED_PRE_M3").exists()
        assert len(_failed(tmp_path)) == 1 and not _staging(tmp_path)


# ---- step 6e: the destination / source names are re-checked at the very end -------------------------------------------
def test_rollback_detects_a_destination_recreated_while_the_quarantine_is_removed(tmp_path, capsys, monkeypatch):
    src = _make_source(tmp_path)
    before = _tree(src)
    dest = tmp_path / "dest"
    assert _run(capsys, "migrate", "--source", str(src), "--dest", str(dest))[0] == 0
    real_rmtree = data_migrate._rmtree

    def recreate_while_removing(path):
        dest.mkdir()  # a halt writer publishes in the old place while the quarantine is deleted
        (dest / "muse_halt.json").write_text("halt written during the removal", encoding="utf-8")
        real_rmtree(path)

    monkeypatch.setattr(data_migrate, "_rmtree", recreate_while_removing)
    code, out, err = _run(capsys, "rollback", "--source", str(src), "--dest", str(dest))
    assert code == 1 and "ROLLBACK_DEST_RECREATED" in err and "muse_halt.json" in err and "by hand" in err
    assert "PASS" not in out and "halt written during the removal" not in err
    assert _tree(src) == before  # the source is restored
    assert _tree(dest) == {"muse_halt.json": hashlib.sha256(b"halt written during the removal").hexdigest()}
    assert not (tmp_path / "data.MOVED_PRE_M3").exists()  # it became the source; nothing else was deleted


def test_migrate_reports_the_old_path_recreated_right_before_the_end(tmp_path, capsys, monkeypatch):
    src = _make_source(tmp_path)
    before = _tree(src)
    dest = tmp_path / "dest"
    real_exit = data_migrate._LockHolder.__exit__

    def exit_then_write(self, *exc):
        real_exit(self, *exc)
        if not src.exists():
            src.mkdir()
            (src / "muse_halt.json").write_text("late halt in the old path", encoding="utf-8")

    monkeypatch.setattr(data_migrate._LockHolder, "__exit__", exit_then_write)
    code, out, err = _run(capsys, "migrate", "--source", str(src), "--dest", str(dest))
    assert code == 1 and "MIGRATE_SOURCE_RECREATED" in err and "muse_halt.json" in err and "PASS" not in out
    assert "late halt in the old path" not in err
    assert (src / "muse_halt.json").read_text(encoding="utf-8") == "late halt in the old path"  # never touched
    moved = tmp_path / "data.MOVED_PRE_M3"
    assert _tree(moved) == before and (dest / "MIGRATED_FROM.json").is_file()  # both kept whole


def test_pass_output_states_the_limit(tmp_path, capsys):
    src = _make_source(tmp_path)
    dest = tmp_path / "dest"
    code, out, _err = _run(capsys, "migrate", "--source", str(src), "--dest", str(dest))
    assert code == 0 and "outside its reach" in out and "MUSE_HALT_FILE" in out
    code, out, _err = _run(capsys, "rollback", "--source", str(src), "--dest", str(dest))
    assert code == 0 and "outside its reach" in out
