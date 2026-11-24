"""Round B step A3: `cli job-dir` / `core/job_dir.py` (contract section 5, section 14 Round A test row).

Scratch data only: every film project lives under pytest's tmp_path; `MUSE_DATA_DIR` / `AFP_STATE_DIR` are pinned to
scratch dirs (by the isolation plugin and again explicitly for the subprocess). Nothing is sent and no browser opens.
"""
import copy
import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from muse_studio import cli
from muse_studio.core import job_dir as jd
from muse_studio.core.autoprod_orchestrator import _render_fingerprint

BATCH_ID = "a1b2c3d4e5f6"
SRC = Path(__file__).resolve().parents[2]  # <repo>/src


def _write(path: Path, data: bytes) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return str(path)


def _make_project(root: Path) -> Path:
    proj = root / "film"
    kf = proj / "assets" / "keyframes"
    shots = []
    for i, sid in enumerate(("S001", "S002", "S003"), start=1):
        shots.append({
            "shot_id": sid,
            "compiled_prompt": f"prompt {i} é",
            "duration_s": 6.0 + i,
            "audio_mode": "NATIVE_DIALOGUE",
            "dialogue": "line" if i == 1 else "",
            "speaker": "A" if i == 1 else "",
            "first_frame_path": _write(kf / f"{sid}.png", b"\x89PNG-frame-%d" % i),
            "extra_refs": [_write(kf / "plate.png", b"plate-bytes"), str(kf / "missing_ref.png")] if i == 1 else [],
        })
    manifest = {"project_title": "T", "audio_mode": "NATIVE_DIALOGUE", "total_shots": 3, "target_duration_s": 27.0,
                "bible_warnings": [], "coverage_warnings": [], "staging_review": [], "shots": shots}
    _write(proj / "shots_manifest.json", json.dumps(manifest, indent=2).encode("utf-8"))
    return proj


def _request(proj: Path, shot_ids=("S001", "S003"), kind="video", **over) -> dict:
    manifest = json.loads((proj / "shots_manifest.json").read_text(encoding="utf-8"))
    by_id = {s["shot_id"]: s for s in manifest["shots"]}
    req = {
        "contract": "afp-muse-lane/1", "film_id": "film_x", "wave_id": "w1", "batch_id": BATCH_ID, "kind": kind,
        "account_id": "acc_00000001", "lease": {"lease_key": "lk", "epoch": 7}, "muse_tag": "studio-rt-20261122-1",
        "quality": "max",
        "slots": [{"slot_id": f"shot_{i:02d}", "child_key": f"ck{i}", "shot_id": sid, "shot_version": 1,
                   "take_index": 1, "input_digest": _render_fingerprint(by_id[sid], False),
                   "request_id": f"rid{i}", "depends_on": [], "rebind_of": None}
                  for i, sid in enumerate(shot_ids, start=1)],
    }
    req.update(over)
    return req


def _req_file(tmp_path: Path, req: dict, name="req/batch_request.json") -> Path:
    p = tmp_path / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(req, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return p


def _snapshot(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def _jobs_listing(proj: Path) -> list:
    root = proj / "jobs"
    return sorted(p.name for p in root.iterdir()) if root.exists() else []


@pytest.fixture()
def proj(tmp_path):
    return _make_project(tmp_path)


def test_a_job_dir_deterministic(tmp_path, proj):
    req = _req_file(tmp_path, _request(proj))
    out = jd.build_job_dir(proj, req)
    job = proj / "jobs" / BATCH_ID
    assert out["status"] == "created" and Path(out["job_dir"]) == job.resolve()
    first = _snapshot(job)
    assert set(first) >= {"batch_request.json", "shots_manifest.json", "render_fingerprints.json"}
    assert any(k.startswith("assets/keyframes/") for k in first)
    assert first["batch_request.json"] == req.read_bytes()

    # same input again, into the same place: verified as unchanged, bytes untouched
    again = jd.build_job_dir(proj, req)
    assert again["status"] == "unchanged" and _snapshot(job) == first

    # rebuilt from nothing: byte-identical for every file
    import shutil
    shutil.rmtree(job)
    jd.build_job_dir(proj, req)
    assert _snapshot(job) == first
    assert _jobs_listing(proj) == [BATCH_ID]  # no temp dir left behind


def test_a_job_dir_contents(tmp_path, proj):
    jd.build_job_dir(proj, _req_file(tmp_path, _request(proj)))
    job = proj / "jobs" / BATCH_ID
    manifest = json.loads((job / "shots_manifest.json").read_text(encoding="utf-8"))
    assert [s["shot_id"] for s in manifest["shots"]] == ["S001", "S003"]  # subset, in slot order
    assert manifest["total_shots"] == 2 and manifest["project_title"] == "T"
    s1 = manifest["shots"][0]
    for raw in [s1["first_frame_path"], *s1["extra_refs"]]:
        p = Path(raw)
        assert p.is_file() and job.resolve() in p.resolve().parents  # frozen copy inside the job dir
    assert len(s1["extra_refs"]) == 1  # the missing reference is dropped, as the engine does
    assert Path(s1["first_frame_path"]).read_bytes() == b"\x89PNG-frame-1"
    assert not (job / "assets" / "keyframes" / "S002.png").exists()  # S002 is not in this batch


def test_a_job_dir_fingerprint_equals_engine(tmp_path, proj):
    jd.build_job_dir(proj, _req_file(tmp_path, _request(proj)))
    job = proj / "jobs" / BATCH_ID
    fp = json.loads((job / "render_fingerprints.json").read_text(encoding="utf-8"))
    src = {s["shot_id"]: s for s in json.loads((proj / "shots_manifest.json").read_text(encoding="utf-8"))["shots"]}
    frozen = {s["shot_id"]: s for s in json.loads((job / "shots_manifest.json").read_text(encoding="utf-8"))["shots"]}
    assert fp["batch_id"] == BATCH_ID and fp["simulate"] is False
    assert set(fp["shots"]) == {"S001", "S003"}
    for sid, digest in fp["shots"].items():
        assert digest == _render_fingerprint(src[sid], False)  # the engine's own function on the source shot
        assert digest == _render_fingerprint(frozen[sid], False)  # ... and on the frozen copy the lane will send


def test_a_job_dir_json_layout_is_fixed(tmp_path, proj):
    jd.build_job_dir(proj, _req_file(tmp_path, _request(proj)))
    job = proj / "jobs" / BATCH_ID
    for name in ("shots_manifest.json", "render_fingerprints.json"):
        raw = (job / name).read_bytes()
        obj = json.loads(raw.decode("utf-8"))
        assert raw == (json.dumps(obj, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
        assert b"\r" not in raw


def test_a_job_dir_sends_nothing(tmp_path, proj, monkeypatch, capsys):
    def boom(*a, **k):
        raise AssertionError("network used by job-dir")

    monkeypatch.setattr(socket.socket, "connect", boom)
    monkeypatch.setattr(socket, "create_connection", boom)
    monkeypatch.setattr(socket, "getaddrinfo", boom)
    req = _req_file(tmp_path, _request(proj))
    assert cli.main(["job-dir", str(proj), str(req)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True and out["batch_id"] == BATCH_ID


def test_a_job_dir_imports_no_afp_package(tmp_path):
    scratch = tmp_path / "scratch"
    env = {**os.environ, "PYTHONPATH": str(SRC), "MUSE_DATA_DIR": str(scratch / "muse-data"),
           "AFP_STATE_DIR": str(scratch / "afp"), "MUSE_HALT_FILE": str(scratch / "muse_halt.json")}
    afp = "film_" + "pipeline"
    code = ("import sys; import muse_studio.cli, muse_studio.core.job_dir; "
            f"bad = sorted(m for m in sys.modules if m.split('.')[0] == {afp!r}); print(','.join(bad))")
    done = subprocess.run([sys.executable, "-s", "-c", code], env=env, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-400:]
    assert done.stdout.strip() == ""


def test_a_job_dir_opens_no_browser(tmp_path, proj, monkeypatch):
    """The engine module may import playwright at module load; the helper must never start it."""
    pw = pytest.importorskip("playwright.sync_api")
    apw = pytest.importorskip("playwright.async_api")

    def boom(*a, **k):
        raise AssertionError("browser started by job-dir")

    monkeypatch.setattr(pw, "sync_playwright", boom)
    monkeypatch.setattr(apw, "async_playwright", boom)
    monkeypatch.setattr(subprocess, "Popen", boom)
    assert jd.build_job_dir(proj, _req_file(tmp_path, _request(proj)))["status"] == "created"


def test_a_job_dir_cli_runs_as_module(tmp_path, proj):
    scratch = tmp_path / "scratch"
    env = {**os.environ, "PYTHONPATH": str(SRC), "MUSE_DATA_DIR": str(scratch / "muse-data"),
           "AFP_STATE_DIR": str(scratch / "afp"), "MUSE_HALT_FILE": str(scratch / "muse_halt.json")}
    req = _req_file(tmp_path, _request(proj))
    done = subprocess.run([sys.executable, "-m", "muse_studio.cli", "job-dir", str(proj), str(req)],
                          env=env, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-400:]
    assert json.loads(done.stdout)["status"] == "created"


# ---- refusals: each one writes nothing ----------------------------------------------------------------------------

def _refused(proj, req_path, code):
    with pytest.raises(jd.JobDirError) as ei:
        jd.build_job_dir(proj, req_path)
    assert ei.value.code == code
    assert _jobs_listing(proj) in ([], [BATCH_ID])  # never a temp dir
    return ei.value


def test_refuse_stale_input_writes_nothing(tmp_path, proj):
    req = _request(proj)
    req["slots"][1]["input_digest"] = "0" * 64
    _refused(proj, _req_file(tmp_path, req), "STALE_INPUT")
    assert _jobs_listing(proj) == []


def test_refuse_digest_after_first_frame_changed(tmp_path, proj):
    req_path = _req_file(tmp_path, _request(proj))
    (proj / "assets" / "keyframes" / "S001.png").write_bytes(b"edited after the request was frozen")
    _refused(proj, req_path, "STALE_INPUT")
    assert _jobs_listing(proj) == []


def test_refuse_shot_not_in_manifest(tmp_path, proj):
    req = _request(proj)
    req["slots"][0]["shot_id"] = "S999"
    _refused(proj, _req_file(tmp_path, req), "SHOT_NOT_IN_MANIFEST")


def test_refuse_missing_first_frame_for_video_but_not_stills(tmp_path, proj):
    manifest_p = proj / "shots_manifest.json"
    manifest = json.loads(manifest_p.read_text(encoding="utf-8"))
    req_video = _req_file(tmp_path, _request(proj), "r1/batch_request.json")
    req_stills = _request(proj, kind="stills", batch_id="b0b0b0b0b0b0")
    # digests are frozen from the shots as they are; now the first frame of S001 disappears
    (proj / "assets" / "keyframes" / "S001.png").unlink()
    manifest_p.write_text(json.dumps(manifest), encoding="utf-8")
    _refused(proj, req_video, "FIRST_FRAME_MISSING")
    # stills: the frame is an output, the digest is over "no first frame": recompute it for the new state
    by_id = {s["shot_id"]: s for s in manifest["shots"]}
    for slot in req_stills["slots"]:
        slot["input_digest"] = _render_fingerprint(by_id[slot["shot_id"]], False)
        slot["still"] = {"prompt": "a still", "aspect_ratio": "16:9", "refs": []}   # S5: a stills slot names its still
    out = jd.build_job_dir(proj, _req_file(tmp_path, req_stills, "r2/batch_request.json"))
    assert out["status"] == "created"


@pytest.mark.parametrize("mutate,code", [
    (lambda r: r.update(contract="other/1"), "REQUEST_INVALID"),
    (lambda r: r.update(kind="audio"), "REQUEST_INVALID"),
    (lambda r: r.update(batch_id="../escape"), "REQUEST_INVALID"),
    (lambda r: r.update(batch_id="a/b"), "REQUEST_INVALID"),
    (lambda r: r.update(slots=[]), "REQUEST_INVALID"),
    (lambda r: r["slots"].append(dict(r["slots"][0])), "REQUEST_INVALID"),  # duplicate slot_id
    (lambda r: r["lease"].update(lease_token="x"), "REQUEST_HAS_SECRET"),
    (lambda r: r.update(api_secret="x"), "REQUEST_HAS_SECRET"),
])
def test_refuse_bad_request(tmp_path, proj, mutate, code):
    req = _request(proj)
    mutate(req)
    _refused(proj, _req_file(tmp_path, req), code)
    assert _jobs_listing(proj) == []


def test_refuse_unreadable_request_and_missing_manifest(tmp_path, proj):
    _refused(proj, tmp_path / "nope.json", "REQUEST_UNREADABLE")
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    _refused(proj, bad, "REQUEST_INVALID")
    req = _req_file(tmp_path, _request(proj))
    (proj / "shots_manifest.json").unlink()
    _refused(proj, req, "MANIFEST_MISSING")


def test_refuse_existing_different_job_dir_and_keep_it(tmp_path, proj):
    req = _req_file(tmp_path, _request(proj))
    job = proj / "jobs" / BATCH_ID
    job.mkdir(parents=True)
    (job / "stray.txt").write_bytes(b"someone else's file")
    before = _snapshot(job)
    _refused(proj, req, "JOB_DIR_EXISTS_DIFFERENT")
    assert _snapshot(job) == before and _jobs_listing(proj) == [BATCH_ID]


def test_refuse_existing_job_dir_with_other_batch_request(tmp_path, proj):
    job = proj / "jobs" / BATCH_ID
    job.mkdir(parents=True)
    (job / "batch_request.json").write_bytes(b'{"contract": "afp-muse-lane/1", "other": true}\n')
    before = _snapshot(job)
    _refused(proj, _req_file(tmp_path, _request(proj)), "JOB_DIR_EXISTS_DIFFERENT")
    assert _snapshot(job) == before


def test_refuse_changed_input_against_built_job_dir(tmp_path, proj):
    req = _request(proj)
    jd.build_job_dir(proj, _req_file(tmp_path, req))
    job = proj / "jobs" / BATCH_ID
    before = _snapshot(job)
    other = copy.deepcopy(req)
    other["wave_id"] = "w2"  # a different frozen request for the same batch_id
    _refused(proj, _req_file(tmp_path, other, "req2/batch_request.json"), "JOB_DIR_EXISTS_DIFFERENT")
    assert _snapshot(job) == before


def test_completes_dir_precreated_with_batch_request_only(tmp_path, proj):
    """AFP creates the job dir and writes batch_request.json first; the helper fills in the rest, manifest last."""
    req = _req_file(tmp_path, _request(proj))
    job = proj / "jobs" / BATCH_ID
    job.mkdir(parents=True)
    (job / "batch_request.json").write_bytes(req.read_bytes())
    out = jd.build_job_dir(proj, job / "batch_request.json")
    assert out["status"] == "completed"
    reference = tmp_path / "ref"
    ref_proj = _make_project(reference)
    jd.build_job_dir(ref_proj, _req_file(tmp_path, _request(ref_proj), "r/batch_request.json"))
    got = _snapshot(job)
    assert set(got) == set(_snapshot(ref_proj / "jobs" / BATCH_ID))
    assert jd.build_job_dir(proj, req)["status"] == "unchanged"


def test_cli_refusal_exit_code_and_json(tmp_path, proj, capsys):
    req = _request(proj)
    req["slots"][0]["input_digest"] = "f" * 64
    rc = cli.main(["job-dir", str(proj), str(_req_file(tmp_path, req))])
    out = json.loads(capsys.readouterr().out)
    assert rc == 1 and out == {"ok": False, "code": "STALE_INPUT", "reason": out["reason"]}


def test_a_job_dir_assets_are_hard_links_of_their_sources(tmp_path, proj):
    jd.build_job_dir(proj, _req_file(tmp_path, _request(proj)))
    job = proj / "jobs" / BATCH_ID
    frozen = sorted((job / "assets" / "keyframes").iterdir())
    assert frozen
    for f in frozen:
        src = next(p for p in (proj / "assets" / "keyframes").iterdir() if f.name.endswith("_" + p.name))
        assert os.path.samefile(f, src) and f.read_bytes() == src.read_bytes()   # one copy on disk

    # an atomic replace of a source (new inode) leaves the frozen bytes alone
    plate = proj / "assets" / "keyframes" / "plate.png"
    new = plate.with_name(".plate.tmp")
    new.write_bytes(b"plate-v2")
    os.replace(new, plate)
    kept = next(f for f in frozen if f.name.endswith("_plate.png"))
    assert kept.read_bytes() == b"plate-bytes" and plate.read_bytes() == b"plate-v2"


def test_a_job_dir_falls_back_to_copies_when_os_link_raises(tmp_path, proj, monkeypatch):
    def boom(*_a, **_k):
        raise OSError(18, "cross-device link")

    monkeypatch.setattr(jd.os, "link", boom)
    req = _req_file(tmp_path, _request(proj))
    out = jd.build_job_dir(proj, req)
    assert out["status"] == "created"
    job = proj / "jobs" / BATCH_ID
    frozen = sorted((job / "assets" / "keyframes").iterdir())
    assert frozen and not any(os.path.samefile(f, p) for f in frozen
                              for p in (proj / "assets" / "keyframes").iterdir())
    assert [p.name for p in (job / "assets" / "keyframes").iterdir()] == [f.name for f in frozen]  # no temp file left
