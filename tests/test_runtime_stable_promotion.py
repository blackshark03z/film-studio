"""Tests for Dev vs Stable Production runtime promotion (`runtime.promote_stable`, `resolve_stable`, `prune` protection, CLI)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from film_studio import cli, runtime
from film_studio.runtime import RuntimeFault


def _fake_tag(root: Path, tag: str, commit: str = "deadbeef" * 5) -> str:
    paths = runtime.layout(root, tag)
    root.mkdir(parents=True, exist_ok=True)
    for key in ("tree", "venv", "browsers"):
        paths[key].mkdir(parents=True, exist_ok=True)
        (paths[key] / "blob.bin").write_bytes(b"x" * 32)
    manifest = {
        "schema": 1,
        "tag": tag,
        "commit": commit,
        "source_sha256": "a" * 64,
        "tree": str(paths["tree"]),
        "venv": str(paths["venv"]),
        "python_executable": str(paths["venv"] / "Scripts" / "python.exe"),
        "browsers": str(paths["browsers"]),
    }
    raw = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode("utf-8")
    paths["manifest"].write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()
    paths["manifest_sha256"].write_text(f"{digest} *{paths['manifest'].name}\n", encoding="utf-8")
    return digest


def test_promote_stable_writes_pointer_workspace_and_protects_from_prune(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "rt"
    ws = tmp_path / "stable_ws"
    monkeypatch.setattr(runtime, "check", lambda m, sha=None: [])
    monkeypatch.setattr(
        runtime,
        "_remove_worktree",
        lambda tree: (__import__("shutil").rmtree(tree), "git_worktree_remove")[1],
    )

    _fake_tag(root, "studio-rt-20261204-66")
    _fake_tag(root, "studio-rt-20261204-67")
    _fake_tag(root, "studio-rt-20261204-68")

    rec = runtime.promote_stable("studio-rt-20261204-66", root=root, workspace=ws, verify=True)
    assert rec["tag"] == "studio-rt-20261204-66"
    assert (ws / "projects").is_dir()
    assert (ws / "films").is_dir()
    assert (ws / "logs").is_dir()
    assert (ws / "run_stable.ps1").is_file()

    loaded = runtime.resolve_stable(root)
    assert loaded is not None
    assert loaded["tag"] == "studio-rt-20261204-66"

    # Even with keep=1 (only -68 kept as newest_1), -66 MUST be kept with reason="stable_pinned" while -67 is pruned!
    pruned = runtime.prune(root, keep=1, jobs_db=tmp_path / "none.sqlite3")
    removed_tags = {r["tag"] for r in pruned["removed"]}
    kept_by_tag = {k["tag"]: k["reason"] for k in pruned["kept"]}
    assert removed_tags == {"studio-rt-20261204-67"}
    assert kept_by_tag["studio-rt-20261204-66"] == "stable_pinned"
    assert kept_by_tag["studio-rt-20261204-68"] == "newest_1"


def test_promote_stable_refuses_broken_runtime_and_cli_roundtrip(tmp_path: Path, monkeypatch, capsys) -> None:
    root = tmp_path / "rt"
    ws = tmp_path / "stable_ws"
    _fake_tag(root, "studio-rt-20261204-66")

    monkeypatch.setattr(runtime, "check", lambda m, sha=None: [{"code": "RUNTIME_TREE_DIRTY", "detail": "dirty"}])
    with pytest.raises(RuntimeFault) as exc_info:
        runtime.promote_stable("studio-rt-20261204-66", root=root, workspace=ws, verify=True)
    assert exc_info.value.code == "RUNTIME_STABLE_CHECK_FAILED"
    assert runtime.resolve_stable(root) is None

    # CLI promote + stable --check succeeds once runtime.check passes
    monkeypatch.setattr(runtime, "check", lambda m, sha=None: [])
    monkeypatch.setenv("MUSE_HALT_FILE", str(tmp_path / "muse_halt.json"))
    rc1 = cli.main(["runtime", "promote", "studio-rt-20261204-66", "--root", str(root), "--workspace", str(ws)])
    assert rc1 == 0
    out1 = json.loads(capsys.readouterr().out.strip())
    assert out1["ok"] is True and out1["tag"] == "studio-rt-20261204-66"

    rc2 = cli.main(["runtime", "stable", "--root", str(root), "--check"])
    assert rc2 == 0
    out2 = json.loads(capsys.readouterr().out.strip())
    assert out2["ok"] is True and out2["errors"] == []
