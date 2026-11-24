"""L59: runtime tag retention (`runtime prune`, the build hook) and the LOW_DISK preflight of lane prepare.

Everything lives under `tmp_path`: scratch tag dirs (no git worktree, no venv), a scratch jobs DB, a stubbed git removal and
stubbed disk usage. Nothing touches the real runtime root, the real jobs DB, a browser or a provider."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
from pathlib import Path

import pytest

from film_pipeline.agentic import lane_jobs as LJ
from film_studio import cli, runtime
from film_studio.runtime import RuntimeFault
from s2_lite_support import FILM_ID, make_world, sha

GB = 1024 ** 3


def _tag(root: Path, tag: str, *, size: int = 10, manifest: bool = True, parts=("tree", "venv", "browsers")) -> str:
    """One scratch runtime tag; returns the sha256 of its manifest file."""
    paths = runtime.layout(root, tag)
    root.mkdir(parents=True, exist_ok=True)
    for key in parts:
        paths[key].mkdir()
        (paths[key] / "blob.bin").write_bytes(b"x" * size)
    digest = ""
    if manifest:
        raw = json.dumps({"tag": tag}).encode()
        paths["manifest"].write_bytes(raw)
        digest = hashlib.sha256(raw).hexdigest()
        paths["manifest_sha256"].write_text(f"{digest} *{paths['manifest'].name}\n", encoding="utf-8")
    return digest


def _jobs_db(path: Path, rows: "list[tuple[str, str]]") -> Path:
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE jobs (job_key TEXT, state TEXT, runtime_manifest_sha256 TEXT)")
    conn.executemany("INSERT INTO jobs VALUES (?, ?, ?)", [(f"k{i}", st, h) for i, (st, h) in enumerate(rows)])
    conn.commit()
    conn.close()
    return path


@pytest.fixture
def rm_calls(monkeypatch):
    """Stub the git worktree removal: record the call, remove the dir like git would."""
    calls = []

    def fake(tree: Path) -> str:
        calls.append(Path(tree).name.split(".prune-")[0])   # D28: the tree arrives staged under a `.prune-<stamp>` name
        import shutil
        shutil.rmtree(tree)
        return "git_worktree_remove"

    monkeypatch.setattr(runtime, "_remove_worktree", fake)
    return calls


def _left(root: Path, tag: str) -> "set[str]":
    paths = runtime.layout(root, tag)
    return {k for k, p in paths.items() if os.path.lexists(p)}


ALL = {"tree", "venv", "browsers", "manifest", "manifest_sha256"}
MANIFESTS = {"manifest", "manifest_sha256"}


def test_keeps_newest_two_sorted_numerically_and_keeps_the_manifests(tmp_path, rm_calls):
    root = tmp_path / "rt"
    for t in ("studio-rt-20261123-9", "studio-rt-20261123-10", "studio-rt-20261124-15", "studio-rt-20261124-16",
              "studio-rt-20261124-17"):
        _tag(root, t, size=100)
    out = runtime.prune(root, keep=2, jobs_db=tmp_path / "none.sqlite3")
    assert out["ok"] and out["jobs_db"] == "missing" and not out["dry_run"]
    assert {r["tag"] for r in out["removed"]} == {"studio-rt-20261123-9", "studio-rt-20261123-10", "studio-rt-20261124-15"}
    assert all(r["parts"] == ["tree", "venv", "browsers"] and r["bytes"] == 300 for r in out["removed"])
    assert out["bytes_freed"] == 900
    assert {k["tag"]: k["reason"] for k in out["kept"]} == {"studio-rt-20261124-16": "newest_2",
                                                            "studio-rt-20261124-17": "newest_2"}
    assert _left(root, "studio-rt-20261124-17") == ALL and _left(root, "studio-rt-20261124-16") == ALL
    for t in ("studio-rt-20261123-9", "studio-rt-20261123-10", "studio-rt-20261124-15"):
        assert _left(root, t) == MANIFESTS   # only the manifest files remain
    assert sorted(rm_calls) == ["studio-rt-20261123-10", "studio-rt-20261123-9", "studio-rt-20261124-15"]


def test_nine_sorts_below_ten_not_above(tmp_path, rm_calls):
    root = tmp_path / "rt"
    for t in ("studio-rt-20261124-9", "studio-rt-20261124-10", "studio-rt-20261124-11"):
        _tag(root, t)
    out = runtime.prune(root, keep=2, jobs_db=tmp_path / "none.sqlite3")
    assert [r["tag"] for r in out["removed"]] == ["studio-rt-20261124-9"]


def test_a_tag_named_by_a_queued_or_admitted_job_is_kept_others_are_not(tmp_path, rm_calls):
    root = tmp_path / "rt"
    old = {t: _tag(root, t) for t in ("studio-rt-20261123-6", "studio-rt-20261123-7", "studio-rt-20261123-8")}
    _tag(root, "studio-rt-20261124-16")
    _tag(root, "studio-rt-20261124-17")
    db = _jobs_db(tmp_path / "jobs.sqlite3", [("QUEUED", old["studio-rt-20261123-6"]),
                                              ("ADMITTED", old["studio-rt-20261123-7"]),
                                              ("REGISTERED", old["studio-rt-20261123-8"])])
    out = runtime.prune(root, keep=2, jobs_db=db)
    assert out["jobs_db"] == "ok"
    assert [r["tag"] for r in out["removed"]] == ["studio-rt-20261123-8"]   # a settled job does not hold its tag
    reasons = {k["tag"]: k["reason"] for k in out["kept"]}
    assert reasons["studio-rt-20261123-6"] == reasons["studio-rt-20261123-7"] == "queued_or_admitted_job"
    assert _left(root, "studio-rt-20261123-6") == ALL


def test_the_jobs_db_is_opened_read_only_and_an_unreadable_one_prunes_nothing(tmp_path, rm_calls):
    root = tmp_path / "rt"
    for t in ("studio-rt-20261124-1", "studio-rt-20261124-2", "studio-rt-20261124-3"):
        _tag(root, t)
    db = _jobs_db(tmp_path / "jobs.sqlite3", [])
    before = (db.read_bytes(), db.stat().st_mtime_ns)
    runtime.prune(root, keep=2, jobs_db=db, dry_run=True)
    assert (db.read_bytes(), db.stat().st_mtime_ns) == before
    bad = tmp_path / "bad.sqlite3"
    bad.write_bytes(b"this is not a sqlite database" * 20)
    with pytest.raises(RuntimeFault) as exc:
        runtime.prune(root, keep=2, jobs_db=bad)
    assert exc.value.code == "RUNTIME_PRUNE_JOBS_DB" and rm_calls == []
    wrong = tmp_path / "wrong.sqlite3"   # a DB without the jobs table is unreadable too
    sqlite3.connect(wrong).close()
    with pytest.raises(RuntimeFault):
        runtime.prune(root, keep=2, jobs_db=wrong)
    assert all(_left(root, t) == ALL for t in ("studio-rt-20261124-1", "studio-rt-20261124-2", "studio-rt-20261124-3"))


def test_dry_run_removes_nothing_and_reports_the_bytes(tmp_path, rm_calls):
    root = tmp_path / "rt"
    for t in ("studio-rt-20261124-1", "studio-rt-20261124-2", "studio-rt-20261124-3"):
        _tag(root, t, size=50)
    out = runtime.prune(root, keep=1, dry_run=True, jobs_db=tmp_path / "none.sqlite3")
    assert out["dry_run"] and out["bytes_freed"] == 300 and len(out["removed"]) == 2
    assert rm_calls == [] and all(_left(root, t) == ALL for t in ("studio-rt-20261124-1", "studio-rt-20261124-2"))


def test_tags_without_a_manifest_or_with_an_odd_name_are_kept_and_not_counted(tmp_path, rm_calls):
    root = tmp_path / "rt"
    _tag(root, "studio-rt-20261124-5", manifest=False)           # failed or in-progress build: retired by hand
    _tag(root, "studio-rt-unit-1")                                 # does not sort by date and number
    for t in ("studio-rt-20261124-1", "studio-rt-20261124-2", "studio-rt-20261124-3"):
        _tag(root, t)
    out = runtime.prune(root, keep=2, jobs_db=tmp_path / "none.sqlite3")
    assert [r["tag"] for r in out["removed"]] == ["studio-rt-20261124-1"]
    reasons = {k["tag"]: k["reason"] for k in out["kept"]}
    assert reasons["studio-rt-20261124-5"] == "no_manifest" and reasons["studio-rt-unit-1"] == "unsortable_name"
    assert _left(root, "studio-rt-20261124-5") == {"tree", "venv", "browsers"}


def test_already_pruned_tags_do_not_take_a_keep_slot(tmp_path, rm_calls):
    root = tmp_path / "rt"
    _tag(root, "studio-rt-20261124-9", parts=())                  # only its manifest files are left
    for t in ("studio-rt-20261124-1", "studio-rt-20261124-2", "studio-rt-20261124-3"):
        _tag(root, t)
    out = runtime.prune(root, keep=2, jobs_db=tmp_path / "none.sqlite3")
    assert [r["tag"] for r in out["removed"]] == ["studio-rt-20261124-1"]
    assert "studio-rt-20261124-9" not in {k["tag"] for k in out["kept"]}


def test_protected_tag_is_kept_even_when_old(tmp_path, rm_calls):
    root = tmp_path / "rt"
    for t in ("studio-rt-20261124-1", "studio-rt-20261124-2", "studio-rt-20261124-3"):
        _tag(root, t)
    out = runtime.prune(root, keep=1, jobs_db=tmp_path / "none.sqlite3", protect=("studio-rt-20261124-1",))
    assert [r["tag"] for r in out["removed"]] == ["studio-rt-20261124-2"]


def _link_dir(link: Path, target: Path) -> bool:
    """A symlink, else an NTFS junction. False when neither can be made here."""
    try:
        os.symlink(target, link, target_is_directory=True)
        return True
    except (OSError, NotImplementedError):
        pass
    if os.name == "nt":
        done = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True)
        return done.returncode == 0
    return False


def test_a_junction_is_never_followed_or_deleted(tmp_path, rm_calls):
    root = tmp_path / "rt"
    for t in ("studio-rt-20261124-1", "studio-rt-20261124-2", "studio-rt-20261124-3"):
        _tag(root, t)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "precious.txt").write_text("keep me", encoding="utf-8")
    venv = runtime.layout(root, "studio-rt-20261124-1")["venv"]
    (venv / "blob.bin").unlink()
    venv.rmdir()
    if not _link_dir(venv, outside):
        pytest.skip("cannot create a symlink or junction here")
    nested = runtime.layout(root, "studio-rt-20261124-1")["browsers"] / "cache"   # a junction nested inside a component
    assert _link_dir(nested, outside)
    out = runtime.prune(root, keep=2, jobs_db=tmp_path / "none.sqlite3")
    assert (outside / "precious.txt").read_text(encoding="utf-8") == "keep me"
    assert os.path.lexists(venv) and os.path.lexists(nested)
    reasons = {s["path"]: s["reason"] for s in out["skipped"]}
    assert str(venv) in reasons and "reparse_point" in reasons[str(venv)]
    assert str(runtime.layout(root, "studio-rt-20261124-1")["browsers"]) in reasons
    assert out["removed"] == [{"tag": "studio-rt-20261124-1", "parts": ["tree"], "bytes": 10}]   # the clean part still goes
    os.rmdir(venv)    # remove the links themselves, never through them
    os.rmdir(nested)


def _locked_rename(monkeypatch, locked_suffix: str):
    """Make ``os.rename`` of a path ending in ``locked_suffix`` fail like a directory held by a running process."""
    real = os.rename
    calls = []

    def fake(src, dst, *a, **kw):
        calls.append((Path(src).name, Path(dst).name))
        if str(src).endswith(locked_suffix):
            raise PermissionError(13, "The process cannot access the file because it is being used by another process")
        return real(src, dst, *a, **kw)

    monkeypatch.setattr(runtime.os, "rename", fake)
    return calls


def test_d28_a_locked_part_keeps_the_whole_tag_and_removes_nothing(tmp_path, rm_calls, monkeypatch):
    # 2026-11-25: .browsers was deleted while tree + venv were locked by a python from the venv -> half-removed tag
    root = tmp_path / "rt"
    for t in ("studio-rt-20261124-1", "studio-rt-20261124-2", "studio-rt-20261124-3"):
        _tag(root, t)
    calls = _locked_rename(monkeypatch, ".venv")
    out = runtime.prune(root, keep=2, jobs_db=tmp_path / "none.sqlite3")
    old = "studio-rt-20261124-1"
    assert _left(root, old) == ALL                      # every part is still there under its own name
    assert not rm_calls and out["removed"] == [] and out["bytes_freed"] == 0
    assert {"tag": old, "reason": "in_use_or_locked"} in out["kept"]
    assert any("in_use_or_locked" in s["reason"] and s["path"].endswith(".venv") for s in out["skipped"])
    assert not [p for p in os.listdir(root) if ".prune-" in p]   # nothing left staged
    # the tree was staged first and put back; the venv's rename was the one that failed
    assert calls[0][0] == old and calls[1][0].endswith(".venv") and calls[2][1] == old


def test_d28_a_locked_last_part_rolls_back_the_earlier_renames(tmp_path, rm_calls, monkeypatch):
    root = tmp_path / "rt"
    for t in ("studio-rt-20261124-1", "studio-rt-20261124-2", "studio-rt-20261124-3"):
        _tag(root, t, size=7)
    _locked_rename(monkeypatch, ".browsers")
    out = runtime.prune(root, keep=2, jobs_db=tmp_path / "none.sqlite3")
    assert _left(root, "studio-rt-20261124-1") == ALL
    paths = runtime.layout(root, "studio-rt-20261124-1")
    assert all((paths[k] / "blob.bin").read_bytes() == b"x" * 7 for k in ("tree", "venv", "browsers"))
    assert out["removed"] == [] and not rm_calls


def test_d28_a_delete_failure_after_staging_puts_the_part_back(tmp_path, monkeypatch):
    root = tmp_path / "rt"
    for t in ("studio-rt-20261124-1", "studio-rt-20261124-2", "studio-rt-20261124-3"):
        _tag(root, t)
    monkeypatch.setattr(runtime, "_remove_worktree", lambda tree: __import__("shutil").rmtree(tree))
    real = runtime.shutil.rmtree

    def fake_rmtree(p, *a, **kw):
        if str(p).split(".prune-")[0].endswith(".venv"):
            raise PermissionError(13, "locked file inside")
        return real(p, *a, **kw)

    monkeypatch.setattr(runtime.shutil, "rmtree", fake_rmtree)
    out = runtime.prune(root, keep=2, jobs_db=tmp_path / "none.sqlite3")
    old = "studio-rt-20261124-1"
    assert _left(root, old) == {"venv"} | MANIFESTS     # tree and browsers are gone, the venv is back under its name
    assert not [p for p in os.listdir(root) if ".prune-" in p]
    assert out["removed"] == [{"tag": old, "parts": ["tree", "browsers"], "bytes": 20}]
    assert any("remove_failed" in s["reason"] for s in out["skipped"])


def test_d28_dry_run_renames_nothing(tmp_path, rm_calls, monkeypatch):
    root = tmp_path / "rt"
    for t in ("studio-rt-20261124-1", "studio-rt-20261124-2", "studio-rt-20261124-3"):
        _tag(root, t)
    calls = _locked_rename(monkeypatch, ".venv")
    out = runtime.prune(root, keep=2, dry_run=True, jobs_db=tmp_path / "none.sqlite3")
    assert calls == [] and _left(root, "studio-rt-20261124-1") == ALL
    assert out["removed"][0]["parts"] == ["tree", "venv", "browsers"]


def test_d28_a_leftover_staged_part_is_not_taken_for_a_tag(tmp_path, rm_calls):
    root = tmp_path / "rt"
    for t in ("studio-rt-20261124-1", "studio-rt-20261124-2", "studio-rt-20261124-3"):
        _tag(root, t)
    (root / "studio-rt-20261124-1.venv.prune-9-9").mkdir()
    out = runtime.prune(root, keep=2, jobs_db=tmp_path / "none.sqlite3")
    assert all(".prune-" not in k["tag"] for k in out["kept"])
    assert (root / "studio-rt-20261124-1.venv.prune-9-9").is_dir()


def test_worktree_removal_falls_back_to_rmtree(tmp_path, monkeypatch):
    tree = tmp_path / "studio-rt-x"
    tree.mkdir()
    (tree / "f.txt").write_text("a", encoding="utf-8")
    seen = []

    def fake_run(cmd, **kw):
        seen.append(cmd)
        return subprocess.CompletedProcess(cmd, 1, "", "fatal: not a git repository")

    monkeypatch.setattr(runtime.subprocess, "run", fake_run)
    assert runtime._remove_worktree(tree) == "rmtree" and not tree.exists()
    assert seen and seen[0][:2] == ["git", "-C"]


def test_worktree_removal_uses_force_force_from_the_common_git_dir(tmp_path, monkeypatch):
    tree = tmp_path / "studio-rt-x"
    tree.mkdir()
    gdir = tmp_path / "main" / ".git"
    gdir.mkdir(parents=True)
    seen = []

    def fake_run(cmd, **kw):
        seen.append(cmd)
        if "rev-parse" in cmd:
            return subprocess.CompletedProcess(cmd, 0, str(gdir) + "\n", "")
        tree.rmdir()
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(runtime.subprocess, "run", fake_run)
    assert runtime._remove_worktree(tree) == "git_worktree_remove"
    assert seen[1] == ["git", "-C", str(gdir), "worktree", "remove", "--force", "--force", str(tree)]


def test_cli_prune_prints_a_json_summary(tmp_path, rm_calls, capsys):
    root = tmp_path / "rt"
    for t in ("studio-rt-20261124-1", "studio-rt-20261124-2", "studio-rt-20261124-3"):
        _tag(root, t)
    code = cli.main(["runtime", "prune", "--root", str(root), "--keep", "2", "--dry-run",
                     "--jobs-db", str(tmp_path / "none.sqlite3")])
    out = json.loads(capsys.readouterr().out)
    assert code == 0 and out["dry_run"] and [r["tag"] for r in out["removed"]] == ["studio-rt-20261124-1"]
    code = cli.main(["runtime", "prune", "--root", str(root), "--keep", "-1"])
    assert code == 1 and json.loads(capsys.readouterr().out)["errors"][0]["code"] == "RUNTIME_PRUNE_ARGS"


def _fake_build_env(monkeypatch, tmp_path):
    """build() without git, uv or a browser: stop at the point where it returns the summary."""
    calls = {}

    def fake_prune(root, keep=2, dry_run=False, jobs_db=None, protect=()):
        calls["prune"] = {"root": Path(root), "keep": keep, "protect": tuple(protect)}
        return {"ok": True}

    monkeypatch.setattr(runtime, "prune", fake_prune)
    return calls


def test_build_calls_prune_with_keep_2_unless_no_prune(tmp_path, monkeypatch):
    seen = []

    def fake_build(tag, root=None, repo=None, browsers_from=None, prune_keep=2, jobs_db=None):
        seen.append(prune_keep)
        return {"tag": tag}

    monkeypatch.setattr(runtime, "build", fake_build)
    assert cli.main(["runtime", "build", "studio-rt-20261124-18", "--root", str(tmp_path)]) == 0
    assert cli.main(["runtime", "build", "studio-rt-20261124-18", "--root", str(tmp_path), "--no-prune"]) == 0
    assert seen == [2, None]


def test_a_prune_failure_never_fails_a_finished_build(tmp_path, monkeypatch):
    """The tail of build(): the manifest is written and self-checked, then prune runs; its error is reported, not raised."""
    root = tmp_path / "rt"
    tag = "studio-rt-20261124-18"
    paths = runtime.layout(root, tag)
    root.mkdir()
    monkeypatch.setattr(runtime, "prune", lambda *a, **k: (_ for _ in ()).throw(RuntimeFault("RUNTIME_PRUNE_JOBS_DB", "x")))
    # drive the real build() tail through its public pieces: stub every earlier stage
    dev = tmp_path / "dev"
    dev.mkdir()

    def fake_git(tree, *args, check=True):
        if "--show-toplevel" in args:
            return str(dev)
        if "cat-file" in args:
            return "tag"
        if "status" in args:
            return ""
        return "abc"

    monkeypatch.setattr(runtime, "_git", fake_git)
    monkeypatch.setattr(runtime, "tree_forbidden_problems", lambda t: [])
    monkeypatch.setattr(runtime, "scanner_problems", lambda t: ([], {}))
    monkeypatch.setattr(runtime.shutil, "which", lambda n: "uv")
    monkeypatch.setattr(runtime, "venv_python", lambda v: Path("py"))
    monkeypatch.setattr(runtime, "venv_freeze", lambda v: (["a==1"], tmp_path))
    monkeypatch.setattr(runtime, "venv_foreign_problems", lambda *a: [])
    monkeypatch.setattr(runtime, "interpreter_info", lambda v: {"version": "3.11.9", "base_executable": str(tmp_path / "b")})
    monkeypatch.setattr(runtime, "browser_executables", lambda b: {"chromium-1/chrome.exe": "h"})
    monkeypatch.setattr(runtime, "sha256_file", lambda p: "0" * 64)
    monkeypatch.setattr(runtime, "source_sha256", lambda t, c: "s")
    monkeypatch.setattr(runtime, "venv_fingerprint", lambda lines: "f")
    monkeypatch.setattr(runtime, "check", lambda m, h: [])

    def fake_run(cmd, **kw):
        if "worktree" in cmd or "install" in cmd or "venv" in cmd:
            pass
        return subprocess.CompletedProcess(cmd, 0, "Chrome 1.0\n", "")

    monkeypatch.setattr(runtime, "_run", fake_run)
    src = tmp_path / "br"
    src.mkdir()
    out = runtime.build(tag, root=root, repo=dev, browsers_from=src)
    assert out["prune"]["ok"] is False and "RuntimeFault" in out["prune"]["error"]
    assert paths["manifest"].is_file()


# --- LOW_DISK preflight --------------------------------------------------------------------------------------------

def _spec(w):
    ff = w.tmp / "first_frame.png"
    return {"film_root": str(w.film), "muse_film": str(w.muse), "wave_id": "w9", "kind": "video", "account_id": "acc_1",
            "lease_key": "L-w9", "epoch": 1, "muse_tag": "muse-v1.0-r15",
            "slots": [{"slot_id": "shot_01", "child_key": "k9", "shot_id": "S9", "shot_version": 1, "take_index": 1,
                       "input_digest": sha(b"x"), "prompt_text": "p", "inputs": [{"role": "first_frame", "path": str(ff)}]}]}


def _job_rows(w):
    return w.store.read("SELECT job_key FROM jobs")


def test_prepare_refuses_low_disk_before_any_row_or_file(tmp_path, monkeypatch):
    w = make_world(tmp_path)
    before = len(_job_rows(w))
    monkeypatch.setenv("AFP_MIN_FREE_GB", "5")
    monkeypatch.setattr(LJ, "_free_bytes", lambda p: 4 * GB)
    out = LJ.prepare_job(_spec(w), store=w.store)
    assert out["ok"] is False and out["code"] == "LOW_DISK"
    assert out["free_bytes"] == 4 * GB and out["min_free_bytes"] == 5 * GB and "AFP_MIN_FREE_GB" in out["reason"]
    assert len(_job_rows(w)) == before
    job_dir = w.muse / "jobs" / LJ.job_dir_name(LJ.make_job_key(FILM_ID, "w9", "video", "acc_1"))
    assert not job_dir.exists()


def test_prepare_passes_with_enough_free_space_and_the_threshold_is_configurable(tmp_path, monkeypatch):
    w = make_world(tmp_path)
    monkeypatch.setenv("AFP_MIN_FREE_GB", "5")
    monkeypatch.setattr(LJ, "_free_bytes", lambda p: 5 * GB)   # exactly the minimum is enough
    assert LJ.prepare_job(_spec(w), store=w.store)["ok"] is True
    w2 = make_world(tmp_path / "second")
    spec = _spec(w2)
    monkeypatch.setattr(LJ, "_free_bytes", lambda p: 7 * GB)
    monkeypatch.setenv("AFP_MIN_FREE_GB", "8")
    assert LJ.prepare_job(spec, store=w2.store)["code"] == "LOW_DISK"
    monkeypatch.setenv("AFP_MIN_FREE_GB", "0")                    # 0 switches the check off
    monkeypatch.setattr(LJ, "_free_bytes", lambda p: 0)
    assert LJ.prepare_job(spec, store=w2.store)["ok"] is True


def test_low_disk_does_not_disturb_an_already_prepared_job(tmp_path, monkeypatch):
    w = make_world(tmp_path)
    spec = _spec(w)
    monkeypatch.setenv("AFP_MIN_FREE_GB", "5")
    monkeypatch.setattr(LJ, "_free_bytes", lambda p: 50 * GB)
    first = LJ.prepare_job(spec, store=w.store)
    assert first["ok"] is True
    key = first["job_key"]
    assert w.store.read("SELECT state FROM jobs WHERE job_key = ?", (key,))[0]["state"] != "QUEUED"
    monkeypatch.setattr(LJ, "_free_bytes", lambda p: 1)
    again = LJ.prepare_job(spec, store=w.store)       # settled: answered from the row, never a LOW_DISK refusal
    assert again.get("code") != "LOW_DISK" and again["ok"] is True and again["job_key"] == key
    assert [r["job_key"] for r in w.store.read("SELECT job_key FROM jobs")].count(key) == 1


def test_bad_threshold_value_falls_back_to_the_default(monkeypatch):
    monkeypatch.setenv("AFP_MIN_FREE_GB", "lots")
    assert LJ.min_free_bytes() == 5 * GB
    monkeypatch.delenv("AFP_MIN_FREE_GB")
    assert LJ.min_free_bytes() == 5 * GB
    monkeypatch.setenv("AFP_MIN_FREE_GB", "2.5")
    assert LJ.min_free_bytes() == int(2.5 * GB)


def test_free_bytes_probes_the_nearest_existing_ancestor(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(LJ.shutil, "disk_usage", lambda p: seen.append(Path(p)) or type("U", (), {"free": 42})())
    assert LJ._free_bytes(tmp_path / "not" / "yet" / "made") == 42 and seen == [tmp_path]
