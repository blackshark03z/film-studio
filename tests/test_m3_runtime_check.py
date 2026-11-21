"""M3 step 6b: `film_studio.runtime.check` mismatches, `build_lane_argv`, the `runtime` CLI verb and the B14 parity
normalizer. Everything runs on scratch git trees under `tmp_path`; no venv build, no network, no real data."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from film_studio import cli, runtime
from film_studio.runtime import RuntimeFault

REPO = Path(__file__).resolve().parents[1]
TAG = "studio-rt-unit-1"


def _git(tree: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-C", str(tree), *args],
                          check=True, capture_output=True, text=True).stdout.strip()


def _scratch(tmp_path: Path) -> tuple:
    """A git tree with an annotated tag and a manifest (the venv/browser parts are placeholders)."""
    tree = tmp_path / "rt" / TAG
    (tree / "src" / "pkg").mkdir(parents=True)
    (tree / "constraints").mkdir()
    (tree / "src" / "pkg" / "__init__.py").write_text("X = 1\n", encoding="utf-8")
    (tree / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    (tree / "constraints" / "runtime.txt").write_text("a==1\n", encoding="utf-8")
    _git(tree, "init", "-q")
    _git(tree, "add", "src", "pyproject.toml", "constraints")
    _git(tree, "commit", "-q", "-m", "scratch")
    _git(tree, "tag", "-a", TAG, "-m", "runtime")
    commit = _git(tree, "rev-parse", "HEAD")
    venv = tmp_path / "rt" / f"{TAG}.venv"
    manifest = {
        "schema": 1, "tag": TAG, "tag_object_id": _git(tree, "rev-parse", f"refs/tags/{TAG}"), "commit": commit,
        "root_tree_id": _git(tree, "rev-parse", f"{commit}^{{tree}}"), "tree": str(tree), "venv": str(venv),
        "browsers": str(tmp_path / "rt" / f"{TAG}.browsers"), "source_sha256": runtime.source_sha256(tree, commit),
        "python_executable": str(runtime.venv_python(venv)), "python_version": "3.11.9", "python_exe_sha256": "0" * 64,
        "venv_fingerprint": "1" * 64, "browser_revision": "1255", "browser_exe_sha256": "2" * 64,
        "browser_executables": {"x": "3" * 64},
    }
    return tree, commit, manifest


def _write(tmp_path: Path, manifest: dict, sidecar: bool = True) -> Path:
    path = tmp_path / "rt" / (TAG + runtime.MANIFEST_SUFFIX)
    path.write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")
    if sidecar:
        path.with_name(path.name[: -len(".json")] + ".sha256").write_text(runtime.sha256_file(path) + "\n", encoding="utf-8")
    return path


def _codes(manifest_path: Path) -> set:
    return {p["code"] for p in runtime.check(manifest_path)}


# --- check ----------------------------------------------------------------------------------------------------

def test_check_clean_tree_has_no_tree_or_hash_problems(tmp_path):
    _, _, manifest = _scratch(tmp_path)
    codes = _codes(_write(tmp_path, manifest))
    # the venv and browsers are placeholders here, so only those parts may complain
    assert codes <= {"RUNTIME_INTERPRETER", "RUNTIME_BROWSER"}, codes


def test_check_modified_tracked_file(tmp_path):
    tree, _, manifest = _scratch(tmp_path)
    path = _write(tmp_path, manifest)
    (tree / "src" / "pkg" / "__init__.py").write_text("X = 2\n", encoding="utf-8")
    assert {"RUNTIME_SOURCE_HASH", "RUNTIME_TREE_DIRTY"} <= _codes(path)


def test_check_untracked_importable_file(tmp_path):
    tree, _, manifest = _scratch(tmp_path)
    path = _write(tmp_path, manifest)
    (tree / "src" / "pkg" / "evil.py").write_text("print('x')\n", encoding="utf-8")
    assert {"RUNTIME_UNTRACKED_IMPORTABLE", "RUNTIME_TREE_DIRTY"} <= _codes(path)
    # an untracked non-importable file is only dirt
    (tree / "src" / "pkg" / "evil.py").unlink()
    (tree / "src" / "pkg" / "note.txt").write_text("n\n", encoding="utf-8")
    assert "RUNTIME_UNTRACKED_IMPORTABLE" not in _codes(path)


def test_check_moved_or_remade_tag(tmp_path):
    tree, _, manifest = _scratch(tmp_path)
    path = _write(tmp_path, manifest)
    _git(tree, "tag", "-d", TAG)
    _git(tree, "tag", "-a", TAG, "-m", "remade")  # same commit, new tag object
    codes = _codes(path)
    assert "RUNTIME_TAG_MOVED" in codes and "RUNTIME_COMMIT_MISMATCH" not in codes


def test_check_head_moved(tmp_path):
    tree, _, manifest = _scratch(tmp_path)
    path = _write(tmp_path, manifest)
    (tree / "src" / "pkg" / "__init__.py").write_text("X = 3\n", encoding="utf-8")
    _git(tree, "commit", "-q", "-am", "next")
    assert {"RUNTIME_COMMIT_MISMATCH", "RUNTIME_SOURCE_HASH"} <= _codes(path)


def test_check_manifest_hash_sidecar(tmp_path):
    _, _, manifest = _scratch(tmp_path)
    path = _write(tmp_path, manifest)
    path.write_text(path.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    assert "RUNTIME_MANIFEST_HASH" in _codes(path)
    assert "RUNTIME_MANIFEST_HASH" not in {p["code"] for p in runtime.check(path, runtime.sha256_file(path))}


def test_check_manifest_without_recorded_hash(tmp_path):
    _, _, manifest = _scratch(tmp_path)
    assert "RUNTIME_MANIFEST_HASH" in _codes(_write(tmp_path, manifest, sidecar=False))


def test_check_unreadable_and_incomplete_manifest(tmp_path):
    (tmp_path / "rt").mkdir()
    assert _codes(tmp_path / "rt" / "nope.json") == {"RUNTIME_MANIFEST_UNREADABLE"}
    path = _write(tmp_path, {"schema": 1, "tag": TAG})
    assert "RUNTIME_MANIFEST_INCOMPLETE" in _codes(path)


def test_check_tree_missing(tmp_path):
    _, _, manifest = _scratch(tmp_path)
    manifest["tree"] = str(tmp_path / "gone")
    assert "RUNTIME_TREE_MISSING" in _codes(_write(tmp_path, manifest))


def test_venv_fingerprint_is_order_independent():
    assert runtime.venv_fingerprint(["b==2", "a==1"]) == runtime.venv_fingerprint(["a==1", "b==2"])
    assert runtime.venv_fingerprint(["a==1"]) != runtime.venv_fingerprint(["a==2"])


def test_venv_foreign_code_is_reported(tmp_path):
    site = tmp_path / "site-packages"
    (site / "film_studio").mkdir(parents=True)
    assert runtime.venv_foreign_problems(["requests==2.0"], site)
    assert runtime.venv_foreign_problems(["film-studio==0.1"], tmp_path)
    assert not runtime.venv_foreign_problems(["requests==2.0"], tmp_path)


# --- build_lane_argv ------------------------------------------------------------------------------------------

def _lane_env(tmp_path: Path) -> dict:
    d = tmp_path / "lane"
    return {"PATH": "p", "SYSTEMROOT": "s", "SECRET_TOKEN": "x", "PYTHONPATH": "evil", "MUSE_DATA_DIR": str(d / "data"),
            "MUSE_HALT_FILE": str(d / "data" / "muse_halt.json"), "MUSE_LEASES_FILE": str(d / "data" / "lane_leases.json"),
            "AFP_STATE_DIR": str(d / "afp")}


def test_build_lane_argv_shape(tmp_path):
    _, _, manifest = _scratch(tmp_path)
    path = _write(tmp_path, manifest)
    argv, env, cwd = runtime.build_lane_argv(path, ["videos", "C:/x/fixture", "--simulate"], _lane_env(tmp_path))
    assert argv == [manifest["python_executable"], "-m", "muse_studio.pool_runner", "videos", "C:/x/fixture", "--simulate"]
    assert cwd == manifest["tree"]
    assert env["PYTHONPATH"] == str(Path(manifest["tree"]) / "src")
    assert env["PYTHONDONTWRITEBYTECODE"] == "1" and env["STUDIO_LANE_MODE"] == "1"
    assert env["STUDIO_RUNTIME_MANIFEST"] == str(path.resolve())
    assert env["PLAYWRIGHT_BROWSERS_PATH"] == manifest["browsers"]
    for name in ("MUSE_DATA_DIR", "MUSE_HALT_FILE", "MUSE_LEASES_FILE", "AFP_STATE_DIR"):
        assert env[name] == _lane_env(tmp_path)[name]
    assert "SECRET_TOKEN" not in env  # scrubbed; the caller's PYTHONPATH never leaks through


@pytest.mark.parametrize("bad", [["-c", "print(1)"], ["-m", "other"], ["-cprint(1)"], ["evil.py"], ["x.PYW"], ["a\nb"], [""], ["a\0b"]])
def test_build_lane_argv_refuses_free_commands(tmp_path, bad):
    _, _, manifest = _scratch(tmp_path)
    with pytest.raises(RuntimeFault) as exc:
        runtime.build_lane_argv(_write(tmp_path, manifest), bad, _lane_env(tmp_path))
    assert exc.value.code == "RUNTIME_LAUNCH_ARGS"


def test_build_lane_argv_requires_absolute_lane_paths(tmp_path):
    _, _, manifest = _scratch(tmp_path)
    path = _write(tmp_path, manifest)
    for name in ("MUSE_DATA_DIR", "MUSE_HALT_FILE", "MUSE_LEASES_FILE", "AFP_STATE_DIR"):
        env = _lane_env(tmp_path)
        if name != "MUSE_HALT_FILE":  # an unset halt path is derived, never left unset (see the halt tests below)
            del env[name]
            with pytest.raises(RuntimeFault) as exc:
                runtime.build_lane_argv(path, ["videos", "x"], env)
            assert exc.value.code == "RUNTIME_LAUNCH_ENV" and name in exc.value.detail
        env[name] = "relative/path"
        with pytest.raises(RuntimeFault):
            runtime.build_lane_argv(path, ["videos", "x"], env)


def test_build_lane_argv_always_sets_an_absolute_halt_file(tmp_path):
    _, _, manifest = _scratch(tmp_path)
    path = _write(tmp_path, manifest)
    env_in = _lane_env(tmp_path)
    del env_in["MUSE_HALT_FILE"]  # unset: derived from the validated MUSE_DATA_DIR, never left to the child default
    _, env, _ = runtime.build_lane_argv(path, ["videos", "x"], env_in)
    assert env["MUSE_HALT_FILE"] == str((tmp_path / "lane" / "data" / "muse_halt.json").resolve())
    assert Path(env["MUSE_HALT_FILE"]).is_absolute()
    env_in["MUSE_HALT_FILE"] = "   "  # blank counts as unset
    assert runtime.build_lane_argv(path, ["videos", "x"], env_in)[1]["MUSE_HALT_FILE"] == env["MUSE_HALT_FILE"]
    mine = str(tmp_path / "elsewhere" / "halt.json")
    env_in["MUSE_HALT_FILE"] = mine  # the caller's absolute value wins
    assert runtime.build_lane_argv(path, ["videos", "x"], env_in)[1]["MUSE_HALT_FILE"] == mine


def test_build_lane_argv_halt_default_is_the_machine_halt_for_the_process_env(tmp_path, monkeypatch):
    from film_studio.paths import machine_muse_halt_file
    _, _, manifest = _scratch(tmp_path)
    path = _write(tmp_path, manifest)
    for name, value in _lane_env(tmp_path).items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("MUSE_HALT_FILE")
    _, env, _ = runtime.build_lane_argv(path, ["videos", "x"])  # environ=os.environ
    assert env["MUSE_HALT_FILE"] == str(machine_muse_halt_file())


def test_clean_child_env_passes_the_halt_file_through(tmp_path, monkeypatch):
    halt = str(tmp_path / "halt.json")
    monkeypatch.setenv("MUSE_HALT_FILE", halt)
    monkeypatch.setenv("SECRET_TOKEN", "x")
    env = runtime._clean_child_env()
    assert env["MUSE_HALT_FILE"] == halt and "SECRET_TOKEN" not in env
    monkeypatch.delenv("MUSE_HALT_FILE")
    assert "MUSE_HALT_FILE" not in runtime._clean_child_env()


# --- build scanner: every hit fails unless its exact (path, rule) is a reviewed allowlist row ---------------------

def _scan_tree(tmp_path: Path, allow_rows: "list | None") -> Path:
    """A scratch tree with the real scanner, one file holding a credential-looking assignment (assembled at run time so
    this source file holds no such literal) and an optional allowlist."""
    tree = tmp_path / "scan"
    (tree / "tools").mkdir(parents=True)
    (tree / "src").mkdir()
    (tree / "tools" / "secret_scan.py").write_text((REPO / "tools" / "secret_scan.py").read_text(encoding="utf-8"),
                                                    encoding="utf-8")
    (tree / "src" / "conf.py").write_text("db_" + "pass" + 'word = "' + "Zx9qL2mWv8Rt" + '"\n', encoding="utf-8")
    if allow_rows is not None:
        (tree / "tools" / "secret_scan_allow.txt").write_text("\n".join(allow_rows) + "\n", encoding="utf-8")
    return tree


RULE = "content-credential-assignment"


def test_scanner_unlisted_credential_hit_fails_the_build(tmp_path):
    problems, summary = runtime.scanner_problems(_scan_tree(tmp_path, None))
    assert problems == [f"src/conf.py [{RULE}]"] and summary["hits_failed"] == 1
    problems, _ = runtime.scanner_problems(_scan_tree(tmp_path / "b", ["other/file.py|" + RULE + "|reviewed elsewhere"]))
    assert problems == [f"src/conf.py [{RULE}]"]  # a row for another path does not cover it
    problems, _ = runtime.scanner_problems(_scan_tree(tmp_path / "c", ["src/conf.py|content-cookie-export|wrong rule"]))
    assert problems == [f"src/conf.py [{RULE}]"]  # a row for another rule does not cover it


def test_scanner_allowlisted_hit_passes(tmp_path):
    tree = _scan_tree(tmp_path, [f"src/conf.py|{RULE}|scratch test value, reviewed, not a real credential"])
    problems, summary = runtime.scanner_problems(tree)
    assert problems == [] and summary == {"hits_failed": 0, "hits_allowed": 1}


@pytest.mark.parametrize("row", [f"src/conf.py|{RULE}|", f"src/conf.py|{RULE}", "src/conf.py||why", "|" + RULE + "|why",
                                  f"src/*.py|{RULE}|glob path", "src/conf.py|*|any rule"])
def test_scanner_rejects_malformed_or_broad_allowlist_rows(tmp_path, row):
    problems, summary = runtime.scanner_problems(_scan_tree(tmp_path, [row]))
    assert problems and summary == {} and all("allowlist line 1" in p for p in problems)


def test_scanner_no_rule_or_path_is_skipped(tmp_path):
    """The old noise-rule and out-of-scope skips are gone: a hit under tests/ or with the former noise rule fails."""
    assert not hasattr(runtime, "_SCANNER_NOISE_RULES") and not hasattr(runtime, "_SCOPE_PREFIXES")
    tree = _scan_tree(tmp_path, None)
    (tree / "tests").mkdir()
    (tree / "src" / "conf.py").replace(tree / "tests" / "conf.py")
    problems, _ = runtime.scanner_problems(tree)
    assert problems == [f"tests/conf.py [{RULE}]"]


def test_scanner_mocked_hit_output_is_not_filtered(tmp_path, monkeypatch):
    tree = _scan_tree(tmp_path, None)
    out = f"secret_scan tree x: 1 hit(s), 0 allowed, 1 file(s)\nsrc/other.py | tree | {RULE} | line 3\n"
    monkeypatch.setattr(runtime.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, out, ""))
    assert runtime.scanner_problems(tree)[0] == [f"src/other.py [{RULE}]"]


def test_shipped_allowlist_rows_are_all_exact_and_reasoned():
    assert runtime.allowlist_problems(REPO / "tools" / "secret_scan_allow.txt") == []


# --- CLI ------------------------------------------------------------------------------------------------------

def test_cli_runtime_check_reports_json_and_exit_code(tmp_path, capsys):
    tree, _, manifest = _scratch(tmp_path)
    path = _write(tmp_path, manifest)
    (tree / "src" / "pkg" / "__init__.py").write_text("X = 9\n", encoding="utf-8")
    assert cli.main(["runtime", "check", str(path)]) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is False and any(e["code"] == "RUNTIME_SOURCE_HASH" for e in out["errors"])


def test_cli_runtime_build_refuses_bad_tag(tmp_path, capsys):
    assert cli.main(["runtime", "build", "not-a-runtime-tag", "--root", str(tmp_path / "rt")]) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is False and not (tmp_path / "rt").exists()


def test_runtime_root_resolution(tmp_path, monkeypatch):
    monkeypatch.delenv(runtime.RUNTIME_ROOT_ENV, raising=False)
    assert runtime.runtime_root(None) == Path(runtime.DEFAULT_RUNTIME_ROOT)
    monkeypatch.setenv(runtime.RUNTIME_ROOT_ENV, str(tmp_path))
    assert runtime.runtime_root(None) == tmp_path
    assert runtime.runtime_root(tmp_path / "x") == tmp_path / "x"


# --- B14 parity normalizer ------------------------------------------------------------------------------------

def _load_parity():
    spec = importlib.util.spec_from_file_location("b14_parity", REPO / "tools" / "b14_parity.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["b14_parity"] = mod
    spec.loader.exec_module(mod)
    return mod


def _fake_run(root: Path, prefix: str, clip_bytes: bytes = b"clip-a", leak_ts: str = "2026-11-21T10:00:00") -> Path:
    """A one-batch run directory shaped like the pool_runner output (see the B14 baseline)."""
    bid = f"POOL_{prefix}_R01_B01"
    prompt_sha, image_sha = "b" * 64, "c" * 64
    rid = hashlib.sha256(f"{bid}:S01:{prompt_sha}:{image_sha}".encode()).hexdigest()  # the documented derivation
    bdir = root / "BATCHES_V2" / bid
    (bdir / "verified_clips").mkdir(parents=True)
    (bdir / f"{bid}_manifest.json").write_text(json.dumps({
        "batch_id": bid, "shots": [{"slot_id": "shot_01", "shot_id": "S01", "request_id": rid, "prompt_sha256": prompt_sha,
                                                        "image_sha256": image_sha}]}), encoding="utf-8")
    (bdir / "verified_clips" / "shot_01.mp4").write_bytes(clip_bytes)
    receipt = {"batch_id": bid, "failed_shots": [], "created_at": leak_ts, "shots": [
        {"slot_id": "shot_01", "shot_id": "S01", "request_id": rid, "output_file": "shot_01.mp4", "status": "ok",
         "sha256": hashlib.sha256(clip_bytes).hexdigest()}]}
    (bdir / "verified_clips" / "batch_receipt.json").write_text(json.dumps(receipt), encoding="utf-8")
    with zipfile.ZipFile(bdir / f"{bid}_result.zip", "w") as zf:
        zf.writestr("shot_01.mp4", clip_bytes)
        zf.writestr("batch_receipt.json", json.dumps(receipt))
    (bdir / "render_fingerprints.json").write_text(json.dumps({"batch_id": bid, "shots": {"S01": "f" * 64}}), encoding="utf-8")
    stdout = {"status": "COMPLETE", "total_shots": 1, "passed_count": 1, "remaining_shot_ids": [],
              "sends_by_shot": {"S01": 1}, "takes_by_shot": {"S01": 1}, "batch_errors": [],
              "qc_audit_report": str(root / "qc.json")}
    (root / "run_stdout.json").write_text(json.dumps(stdout), encoding="utf-8")
    return root


def test_parity_ignores_pool_prefix_timestamps_and_paths(tmp_path):
    parity = _load_parity()
    a = _fake_run(tmp_path / "a", "2611211633191528a6", leak_ts="2026-11-21T10:00:00")
    b = _fake_run(tmp_path / "b", "2611221044050123ff", leak_ts="2026-11-22T11:11:11")
    assert parity.compare(parity.normalize_run(a), parity.normalize_run(b)) == []
    assert parity.main([str(a), str(b)]) == 0


def test_parity_detects_a_changed_clip_hash(tmp_path):
    parity = _load_parity()
    a = _fake_run(tmp_path / "a", "2611211633191528a6")
    b = _fake_run(tmp_path / "b", "2611221044050123ff", clip_bytes=b"clip-b")
    diff = parity.compare(parity.normalize_run(a), parity.normalize_run(b))
    assert diff and any("sha256" in line for line in diff)
    assert parity.main([str(a), str(b)]) == 1


def test_parity_detects_a_missing_request_id_and_a_changed_send_count(tmp_path):
    parity = _load_parity()
    a = _fake_run(tmp_path / "a", "2611211633191528a6")
    b = _fake_run(tmp_path / "b", "2611221044050123ff")
    mf = next((b / "BATCHES_V2").rglob("*_manifest.json"))
    data = json.loads(mf.read_text(encoding="utf-8"))
    del data["shots"][0]["request_id"]
    mf.write_text(json.dumps(data), encoding="utf-8")
    out = json.loads((b / "run_stdout.json").read_text(encoding="utf-8"))
    out["sends_by_shot"]["S01"] = 2
    (b / "run_stdout.json").write_text(json.dumps(out), encoding="utf-8")
    diff = parity.compare(parity.normalize_run(a), parity.normalize_run(b))
    assert any("request_id" in line for line in diff) and any("send_attempts" in line for line in diff)


def test_parity_request_ids_that_embed_the_batch_id_normalize_equal(tmp_path):
    parity = _load_parity()
    a = _fake_run(tmp_path / "a", "2611211633191528a6")
    b = _fake_run(tmp_path / "b", "2611221044050123ff")
    norm_a, norm_b = parity.normalize_run(a), parity.normalize_run(b)
    assert norm_a["children"]["S01"]["attempts"][0]["request_id"] == "REQ(BATCH-01/S01)"
    assert parity.compare(norm_a, norm_b) == []


def test_parity_receipt_hash_is_taken_after_id_normalization(tmp_path):
    parity = _load_parity()
    n = parity.Normalizer(["POOL_aa_R01_B01"])
    one = json.dumps({"batch_id": "POOL_aa_R01_B01", "x": 1}).encode()
    two = json.dumps({"batch_id": "POOL_aa_R01_B01", "x": 1}).replace("aa", "bb").encode()
    assert n.json_sha256(one) == parity.Normalizer(["POOL_bb_R01_B01"]).json_sha256(two)
    assert n.json_sha256(one) != n.json_sha256(json.dumps({"batch_id": "POOL_aa_R01_B01", "x": 2}).encode())


def test_parity_ordinals_follow_creation_order():
    parity = _load_parity()
    n = parity.Normalizer(["POOL_a_R02_B01", "POOL_a_R01_B02", "POOL_a_R01_B01", "POOL_a_R10_B01"])
    assert [n.ordinal[k] for k in ("POOL_a_R01_B01", "POOL_a_R01_B02", "POOL_a_R02_B01", "POOL_a_R10_B01")] == ["BATCH-01", "BATCH-02", "BATCH-03", "BATCH-04"]


def _set_manifest_request_id(run: Path, value: str) -> None:
    mf = next((run / "BATCHES_V2").rglob("*_manifest.json"))
    data = json.loads(mf.read_text(encoding="utf-8"))
    data["shots"][0]["request_id"] = value
    mf.write_text(json.dumps(data), encoding="utf-8")


def test_parity_request_id_not_matching_the_derivation_is_kept_verbatim(tmp_path):
    """A request_id that is not the documented derivation is NOT relabelled: it stays as is and shows as a diff."""
    parity = _load_parity()
    a = _fake_run(tmp_path / "a", "2611211633191528a6")
    b = _fake_run(tmp_path / "b", "2611221044050123ff")
    _set_manifest_request_id(a, "e" * 64)
    _set_manifest_request_id(b, "e" * 64)  # the same foreign value in both runs: still no label, still verbatim
    norm_a = parity.normalize_run(a)
    assert norm_a["children"]["S01"]["attempts"][0]["request_id"] == "e" * 64
    _set_manifest_request_id(b, "f" * 64)
    diff = parity.compare(norm_a, parity.normalize_run(b))
    assert any("request_id" in line and "e" * 8 in line for line in diff)
    # the id for another shot, or one derived for another batch, is not a match either
    other = hashlib.sha256(b"POOL_2611221044050123ff_R01_B02:S01:" + b"b" * 64 + b":" + b"c" * 64).hexdigest()
    _set_manifest_request_id(b, other)
    assert parity.normalize_run(b)["children"]["S01"]["attempts"][0]["request_id"] == other


def test_parity_request_id_derivation_helper_covers_shots_and_keyframes():
    parity = _load_parity()
    shot = {"shot_id": "S01", "prompt_sha256": "p", "image_sha256": "i"}
    assert parity.expected_request_id("B", shot, "shots") == hashlib.sha256(b"B:S01:p:i").hexdigest()
    kf = {"kf_id": "K1", "prompt_sha256": "p"}
    assert parity.expected_request_id("B", kf, "keyframes") == hashlib.sha256(b"B:K1:p").hexdigest()
    assert parity.expected_request_id("B", {"shot_id": "S01", "prompt_sha256": "p"}, "shots") is None  # input missing
    n = parity.Normalizer(["POOL_aa_R01_B01"])
    assert n.add_request("x", "BATCH-01", "S01", None) is False and n.request_ids == {}
    assert n.add_request("x", "BATCH-01", "S01", "y") is False and n.request_ids == {}
    assert n.add_request("x", "BATCH-01", "S01", "x") is True and n.request_ids == {"x": "REQ(BATCH-01/S01)"}


def test_parity_only_listed_volatile_fields_are_normalized():
    parity = _load_parity()
    n = parity.Normalizer(["POOL_aa_R01_B01"])
    out = n.obj({"created_at": "2026-11-21T10:00:00", "pid": 4242, "elapsed_s": 1.5, "tmp_dir": "x",
                 "duration_s": 5.0, "created_by": "a", "note": "built 2026-11-21T10:00:00", "status": "ok"})
    assert [k for k, v in out.items() if v == "<VOLATILE>"] == ["created_at", "pid", "elapsed_s", "tmp_dir"]
    assert out["duration_s"] == 5.0 and out["created_by"] == "a" and out["status"] == "ok"
    assert out["note"] == "built 2026-11-21T10:00:00"  # a timestamp in free text is content, not a listed field
    assert n.obj({"created_at": 1}) != n.obj({})  # the key is kept: a missing volatile field is still a diff


def test_parity_retry_at_is_kept_as_a_relative_offset_never_removed():
    parity = _load_parity()
    n = parity.Normalizer([])
    one = n.obj({"created_at": "2026-11-21T10:00:00Z", "retry_at": "2026-11-21T10:05:00Z"})
    two = n.obj({"created_at": "2026-11-22T23:00:00Z", "retry_at": "2026-11-22T23:05:00Z"})
    assert one["retry_at"] == "+300s" and one == two
    assert n.obj({"created_at": "2026-11-21T10:00:00Z", "retry_at": "2026-11-21T10:09:00Z"}) != one  # a real change shows
    assert "retry_at" in n.obj({"retry_at": "soon"}) and n.obj({"retry_at": "soon"})["retry_at"] == "soon"
    assert n.obj({"retry_at": "2026-11-21T10:05:00Z"})["retry_at"] == "2026-11-21T10:05:00Z"  # no anchor: verbatim
    nested = n.obj({"ts": 1000, "entries": [{"retry_at": 1060}]})  # an enclosing record is the anchor; epoch numbers too
    assert nested["entries"][0]["retry_at"] == "+60s" and nested["ts"] == "<VOLATILE>"


def test_parity_known_run_roots_are_rewritten_and_distinct_paths_stay_distinct(tmp_path):
    parity = _load_parity()
    n = parity.Normalizer([], [("C:\\m3tmp\\b14_plus", "<RUN_ROOT>"), ("D:/runs/two", "<RUN_ROOT>")])
    assert n.text("C:\\m3tmp\\b14_plus\\verified_clips\\S01.mp4") == "<RUN_ROOT>/verified_clips/S01.mp4"
    assert n.text("c:/M3TMP/b14_plus/qc.json") == "<RUN_ROOT>/qc.json"
    assert n.text("D:\\runs\\two") == "<RUN_ROOT>"
    # distinct targets stay distinct (the old basename collapse made these equal)
    assert n.text("D:/runs/two/a/x.json") != n.text("D:/runs/two/b/x.json")
    assert n.text("E:/other/a/x.json") == "E:/other/a/x.json" != n.text("E:/other/b/x.json")  # unknown root: verbatim
    assert n.text("D:/runs/twofold/x.json") == "D:/runs/twofold/x.json"  # a sibling that merely shares the prefix
    assert n.text("C:/Users/me/x.json") == "C:/Users/me/x.json"


def test_parity_a_changed_path_target_under_the_run_root_is_a_diff(tmp_path):
    parity = _load_parity()
    a = _fake_run(tmp_path / "a", "2611211633191528a6")
    b = _fake_run(tmp_path / "b", "2611221044050123ff")
    for run, name in ((a, "qc.json"), (b, "qc.json")):
        out = json.loads((run / "run_stdout.json").read_text(encoding="utf-8"))
        out["qc_audit_report"] = str(run / name)
        (run / "run_stdout.json").write_text(json.dumps(out), encoding="utf-8")
    assert parity.compare(parity.normalize_run(a), parity.normalize_run(b)) == []  # run roots differ, rest equal
    out = json.loads((b / "run_stdout.json").read_text(encoding="utf-8"))
    out["qc_audit_report"] = str(b / "elsewhere" / "qc.json")
    (b / "run_stdout.json").write_text(json.dumps(out), encoding="utf-8")
    assert any("qc_audit_report" in line for line in parity.compare(parity.normalize_run(a), parity.normalize_run(b)))
    out["qc_audit_report"] = "E:/foreign/qc.json"  # outside every known root: verbatim, so a diff
    (b / "run_stdout.json").write_text(json.dumps(out), encoding="utf-8")
    assert any("qc_audit_report" in line for line in parity.compare(parity.normalize_run(a), parity.normalize_run(b)))
    # the baseline's recorded root is declared with --baseline-root
    out["qc_audit_report"] = "C:/m3tmp/b14_plus/qc.json"
    (a / "run_stdout.json").write_text(json.dumps(out), encoding="utf-8")
    out["qc_audit_report"] = str(b / "qc.json")
    (b / "run_stdout.json").write_text(json.dumps(out), encoding="utf-8")
    assert parity.compare(parity.normalize_run(a), parity.normalize_run(b))
    assert parity.compare(parity.normalize_run(a, run_roots=["C:/m3tmp/b14_plus"]), parity.normalize_run(b)) == []


def test_parity_unreadable_input_exits_2(tmp_path):
    parity = _load_parity()
    assert parity.main([str(tmp_path / "nope"), str(tmp_path / "nope2")]) == 2
