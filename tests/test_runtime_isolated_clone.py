"""An isolated build must enforce tag identity, scanner and no-reuse gates."""
import subprocess

import pytest

from film_studio import runtime


def test_standalone_clone_uses_tag_without_remote_or_shared_git_dir(tmp_path, monkeypatch):
    top = tmp_path / "dev"
    root = tmp_path / "lanes"
    tag = "studio-rt-unit-301"
    top.mkdir()

    def git(directory, *args):
        return subprocess.run(["git", "-C", str(directory), "-c", "user.name=Unit",
                               "-c", "user.email=test@example.invalid", *args],
                              check=True, capture_output=True, text=True).stdout.strip()

    git(top, "init", "-q")
    git(top, "commit", "--allow-empty", "-m", "pinned")
    git(top, "tag", "-a", tag, "-m", "annotated")
    git(top, "commit", "--allow-empty", "-m", "next")
    monkeypatch.setattr(runtime, "scanner_problems", lambda tree: (["test sentinel"], {}))
    with pytest.raises(runtime.RuntimeFault, match="test sentinel"):
        runtime.build(tag, root=root, repo=top, standalone_clone=True, prune_keep=None)
    tree = runtime.layout(root, tag)["tree"]
    assert not git(tree, "remote")
    assert git(tree, "rev-parse", "HEAD") == git(top, "rev-parse", tag + "^{commit}")
    assert git(tree, "rev-parse", tag) == git(top, "rev-parse", tag)
    assert (tree / ".git").is_dir() and not (tree / ".git/objects/info/alternates").exists()
    with pytest.raises(runtime.RuntimeFault, match="never re-made"):
        runtime.build(tag, root=root, repo=top, standalone_clone=True, prune_keep=None)
