"""Round A tests, Muse side: ``python -m muse_studio.cli job-dir`` (contract section 5 "Job dir helper", section 14 Other).

Scratch data only: every film project lives under pytest's tmp_path and ``MUSE_DATA_DIR`` / ``AFP_STATE_DIR`` /
``MUSE_HALT_FILE`` are pinned to scratch paths for each child process. Nothing is sent, no browser opens, no real halt
file, account store or profile is touched.
"""
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Dict

import pytest

from muse_studio.core.autoprod_orchestrator import _render_fingerprint

BATCH_ID = "c0ffee123456"
SRC = Path(__file__).resolve().parents[2]  # <repo>/src


def _env(scratch: Path) -> Dict[str, str]:
    return {**os.environ, "PYTHONPATH": str(SRC), "PYTHONIOENCODING": "utf-8",
            "MUSE_DATA_DIR": str(scratch / "muse-data"), "AFP_STATE_DIR": str(scratch / "afp"),
            "MUSE_HALT_FILE": str(scratch / "muse_halt.json")}


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _make_project(root: Path) -> Path:
    """The same film project content at any root: the manifest names its files RELATIVE to the project."""
    proj = root / "film"
    shots = []
    for i, sid in enumerate(("S001", "S002", "S003"), start=1):
        rel = f"assets/keyframes/{sid}.png"
        _write(proj / rel, b"\x89PNG-frame-%d" % i)
        refs = []
        if i == 1:
            _write(proj / "assets/keyframes/plate.png", b"plate-bytes")
            refs = ["assets/keyframes/plate.png", "assets/keyframes/missing_ref.png"]
        shots.append({"shot_id": sid, "compiled_prompt": f"prompt {i} é", "duration_s": 6.0 + i,
                      "audio_mode": "NATIVE_DIALOGUE", "dialogue": "line" if i == 1 else "",
                      "speaker": "A" if i == 1 else "", "first_frame_path": rel, "extra_refs": refs})
    manifest = {"project_title": "T", "audio_mode": "NATIVE_DIALOGUE", "total_shots": 3, "target_duration_s": 27.0,
                "bible_warnings": [], "coverage_warnings": [], "staging_review": [], "shots": shots}
    _write(proj / "shots_manifest.json", json.dumps(manifest, indent=2).encode("utf-8"))
    return proj


def _digest(proj: Path, sid: str) -> str:
    shot = next(s for s in json.loads((proj / "shots_manifest.json").read_text(encoding="utf-8"))["shots"]
                if s["shot_id"] == sid)
    shot["first_frame_path"] = str(proj / shot["first_frame_path"])
    shot["extra_refs"] = [str(proj / r) for r in shot["extra_refs"]]
    return _render_fingerprint(shot, False)


def _request(proj: Path, **over) -> dict:
    req = {
        "contract": "afp-muse-lane/1", "film_id": "film_x", "wave_id": "w1", "batch_id": BATCH_ID, "kind": "video",
        "account_id": "acc_00000001", "lease": {"lease_key": "lk", "epoch": 7}, "muse_tag": "studio-rt-20261122-1",
        "quality": "max",
        "slots": [{"slot_id": f"shot_{i:02d}", "child_key": f"ck{i}", "shot_id": sid, "shot_version": 1,
                   "take_index": 1, "input_digest": _digest(proj, sid), "request_id": f"rid{i}", "depends_on": [],
                   "rebind_of": None} for i, sid in enumerate(("S001", "S003"), start=1)],
    }
    req.update(over)
    return req


def _req_file(path: Path, req: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(req, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def _cli_job_dir(scratch: Path, proj: Path, req: Path) -> "tuple[int, dict, str]":
    done = subprocess.run([sys.executable, "-B", "-m", "muse_studio.cli", "job-dir", str(proj), str(req)],
                          env=_env(scratch), capture_output=True, text=True, encoding="utf-8", timeout=180)
    assert done.stdout.strip(), done.stderr[-400:]
    return done.returncode, json.loads(done.stdout), done.stdout


def _root_forms(root: Path) -> "list[bytes]":
    """Every spelling of the project root that can appear in a file: native, posix, JSON-escaped (longest first)."""
    forms = {str(root), root.as_posix(), json.dumps(str(root))[1:-1], json.dumps(root.as_posix())[1:-1]}
    return [f.encode("utf-8") for f in sorted(forms, key=len, reverse=True)]


def _normalized_sha(root: Path, files_root: Path) -> Dict[str, str]:
    """``relative path -> sha256`` of every file under ``files_root``, the project root replaced by a fixed token."""
    out: Dict[str, str] = {}
    for p in sorted(files_root.rglob("*")):
        if p.is_file():
            data = p.read_bytes()
            for form in _root_forms(root):
                data = data.replace(form, b"<ROOT>")
            out[p.relative_to(files_root).as_posix()] = hashlib.sha256(data).hexdigest()
    return out


def _raw(files_root: Path) -> Dict[str, bytes]:
    return {p.relative_to(files_root).as_posix(): p.read_bytes() for p in sorted(files_root.rglob("*")) if p.is_file()}


def test_a_cli_job_dir_deterministic(tmp_path):
    """The same batch_request into two fresh film projects gives a byte-identical job dir (root path normalised)."""
    proj_a, proj_b = _make_project(tmp_path / "a"), _make_project(tmp_path / "b")
    assert proj_a.resolve() != proj_b.resolve()
    req = _req_file(tmp_path / "req" / "batch_request.json", _request(proj_a))
    assert _digest(proj_a, "S001") == _digest(proj_b, "S001")   # the digest is content-addressed, not path-addressed

    shas, roots = [], []
    for proj in (proj_a, proj_b):
        code, out, _ = _cli_job_dir(tmp_path, proj, req)
        assert code == 0 and out["ok"] is True and out["status"] == "created", out
        job = proj.resolve() / "jobs" / BATCH_ID
        assert Path(out["job_dir"]) == job
        files = _raw(job)
        assert {"batch_request.json", "shots_manifest.json", "render_fingerprints.json"} <= set(files)
        assert any(k.startswith("assets/keyframes/") for k in files)
        assert files["batch_request.json"] == req.read_bytes()
        shas.append(_normalized_sha(proj.resolve(), job))
        roots.append(proj.resolve())
        # no temp dir left behind next to the job dir
        assert sorted(p.name for p in (proj / "jobs").iterdir()) == [BATCH_ID]

    assert shas[0] == shas[1]                                    # same files, same bytes once the root is normalised
    # the normalisation is not hiding a leak: the other project's root never appears in a job dir
    for proj_root, other in ((roots[0], roots[1]), (roots[1], roots[0])):
        for p in (proj_root / "jobs" / BATCH_ID).rglob("*"):
            if p.is_file():
                assert not any(form in p.read_bytes() for form in _root_forms(other))

    # running it again into the same project verifies and changes nothing
    before = _raw(roots[0] / "jobs" / BATCH_ID)
    code, out, _ = _cli_job_dir(tmp_path, proj_a, req)
    assert code == 0 and out["status"] == "unchanged"
    assert _raw(roots[0] / "jobs" / BATCH_ID) == before


# A child that blocks every way of sending, runs the CLI in-process, then reports what was called.
_NO_SEND = r"""
import contextlib, io, json, socket, subprocess, sys
import muse_studio.cli as cli
from muse_studio.core import broker_bridge, parallel_pool_engine

called = []

def boom(name):
    def f(*a, **k):
        called.append(name)
        raise AssertionError("send path used by job-dir: " + name)
    return f

socket.socket.connect = boom("socket.connect")
socket.create_connection = boom("socket.create_connection")
socket.getaddrinfo = boom("socket.getaddrinfo")
subprocess.Popen = boom("subprocess.Popen")
subprocess.run = boom("subprocess.run")
broker_bridge._call = boom("broker_bridge._call")
broker_bridge._run = boom("broker_bridge._run")
parallel_pool_engine.ParallelPoolEngine.__init__ = boom("ParallelPoolEngine.__init__")
try:
    from playwright import sync_api, async_api
    sync_api.sync_playwright = boom("sync_playwright")
    async_api.async_playwright = boom("async_playwright")
except ImportError:
    pass

buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    rc = cli.main(["job-dir", sys.argv[1], sys.argv[2]])
loaded = sorted(m for m in sys.modules if m.split(".")[0] == "film_" + "pipeline"
                or m == "muse_studio.core.browser_worker")
print(json.dumps({"rc": rc, "called": called, "loaded": loaded, "out": json.loads(buf.getvalue())}))
"""


def test_a_cli_job_dir_sends_nothing(tmp_path):
    """job-dir calls no browser, engine, broker bridge, network or child process, and loads no AFP package."""
    proj = _make_project(tmp_path / "p")
    req = _req_file(tmp_path / "req" / "batch_request.json", _request(proj))
    done = subprocess.run([sys.executable, "-B", "-s", "-c", _NO_SEND, str(proj), str(req)],
                          env=_env(tmp_path), capture_output=True, text=True, encoding="utf-8", timeout=180)
    assert done.returncode == 0, done.stderr[-600:]
    report = json.loads(done.stdout.strip().splitlines()[-1])
    assert report["rc"] == 0 and report["out"]["ok"] is True and report["out"]["status"] == "created"
    assert report["called"] == []
    assert report["loaded"] == []
    # and what it wrote is the job dir only (no lease, ledger, halt or receipt artefact in the project)
    written = {p.relative_to(proj).parts[0] for p in proj.rglob("*") if p.is_file()}
    assert written == {"assets", "jobs", "shots_manifest.json"}
    assert not (tmp_path / "muse_halt.json").exists()


@pytest.mark.parametrize("tamper", ["manifest_bytes", "other_request", "stray_file", "missing_asset_content"])
def test_a_cli_job_dir_existing_mismatch_refused(tmp_path, tamper):
    """An existing job dir that differs from what the request builds is refused and never overwritten."""
    proj = _make_project(tmp_path / "p")
    req = _req_file(tmp_path / "req" / "batch_request.json", _request(proj))
    code, out, _ = _cli_job_dir(tmp_path, proj, req)
    assert code == 0 and out["status"] == "created"
    job = proj.resolve() / "jobs" / BATCH_ID

    if tamper == "manifest_bytes":
        (job / "shots_manifest.json").write_bytes((job / "shots_manifest.json").read_bytes() + b" ")
    elif tamper == "stray_file":
        (job / "extra.txt").write_text("not from the request", encoding="utf-8")
    elif tamper == "missing_asset_content":
        asset = next((job / "assets" / "keyframes").glob("*S003.png"))
        asset.unlink()                      # assets are hard links of the sources: replace, never rewrite in place
        asset.write_bytes(b"other bytes")
    elif tamper == "other_request":
        req = _req_file(tmp_path / "req2" / "batch_request.json", _request(proj, quality="high"))  # same batch_id
    before = _raw(job)

    code, out, _ = _cli_job_dir(tmp_path, proj, req)
    assert code == 1 and out["ok"] is False and out["code"] == "JOB_DIR_EXISTS_DIFFERENT", out
    assert _raw(job) == before                                    # nothing overwritten, nothing deleted
    assert sorted(p.name for p in (proj / "jobs").iterdir()) == [BATCH_ID]   # and no temp dir left
