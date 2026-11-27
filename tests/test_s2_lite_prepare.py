"""S2-lite: job rows, frozen inputs and ``batch_request.json`` (contract section 5)."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from film_pipeline.agentic import lane_jobs as LJ
from s2_lite_support import FAKE_COMMIT, FILM_ID, MUSE_TAG, make_world, sha, write_fake_runtime


def _spec(w):
    ff = w.tmp / "first_frame.png"
    return {"film_root": str(w.film), "muse_film": str(w.muse), "wave_id": "w9", "kind": "video", "account_id": "acc_1",
            "lease_key": "L-w9", "epoch": 1, "muse_tag": "muse-v1.0-r15",
            "slots": [{"slot_id": "shot_01", "child_key": "k9", "shot_id": "S9", "shot_version": 1, "take_index": 1,
                       "input_digest": sha(b"x"), "prompt_text": "p", "inputs": [{"role": "first_frame", "path": str(ff)}]}]}


def test_job_dir_is_12_hex_of_the_job_key_and_the_request_is_exactly_the_contract(tmp_path):
    w = make_world(tmp_path)
    job = w.job
    assert job["job_key"] == f"{FILM_ID}:w1:video:acc_1"
    assert job["job_dir"] == LJ.job_dir_name(job["job_key"]) and len(job["job_dir"]) == 12
    assert w.job_dir == w.muse / "jobs" / job["job_dir"]
    assert list(w.request) == ["contract", "film_id", "wave_id", "batch_id", "kind", "account_id", "lease", "muse_tag",
                               "muse_commit", "runtime_manifest_sha256", "quality", "slots"]
    assert w.request["contract"] == "afp-muse-lane/1" and w.request["batch_id"] == job["job_dir"]
    assert w.request["lease"] == {"lease_key": "L-w1", "epoch": 1}
    assert list(w.slot(0)) == ["slot_id", "child_key", "shot_id", "shot_version", "take_index", "input_digest",
                               "request_id", "depends_on", "rebind_of"]
    assert w.slot(0)["rebind_of"] is None and w.slot(0)["depends_on"] == []
    # no capability anywhere in the request
    assert w.token not in (w.job_dir / "batch_request.json").read_text(encoding="utf-8")
    assert "token" not in (w.job_dir / "batch_request.json").read_text(encoding="utf-8").lower()
    assert job["state"] == "ADMITTED" and job["request_sha256"] == sha((w.job_dir / "batch_request.json").read_bytes())


def test_inputs_are_frozen_with_their_hashes_and_the_job_holds_the_frozen_digest(tmp_path):
    w = make_world(tmp_path)
    frozen = w.film / "takes" / "jobs" / w.job["job_dir"]
    doc = json.loads((frozen / "frozen.json").read_text(encoding="utf-8"))
    assert doc["frozen_digest"] == w.job["frozen_digest"] and len(w.job["frozen_digest"]) == 64
    slot = doc["slots"][0]
    assert slot["inputs"][0]["sha256"] == sha(b"png-bytes")
    assert (frozen / "shot_01" / slot["inputs"][0]["file"]).read_bytes() == b"png-bytes"
    assert (frozen / "shot_01" / "prompt.txt").read_text(encoding="utf-8") == "prompt 1"
    assert slot["prompt_sha256"] == sha(b"prompt 1")


def test_prepare_is_idempotent_and_a_changed_input_is_refused_while_the_job_is_live(tmp_path):
    w = make_world(tmp_path)
    spec = _spec(w)
    spec.update(wave_id="w1", lease_key="L-w1")   # the same job key as the world's job: other slots -> other digest
    again = LJ.prepare_job(spec, store=w.store)
    assert not again["ok"] and again["code"] == "JOB_DIGEST_CONFLICT"
    # the identical spec returns the existing job without rewriting anything
    same = LJ.prepare_job(_spec(w), store=w.store)
    first = LJ.prepare_job(_spec(w), store=w.store)
    assert same["ok"] and first["ok"] and first["created"] is False and first["job_dir"] == same["job_dir"]
    assert len(w.store.children(same["job_key"])) == 1


def test_the_job_dir_is_created_exclusively(tmp_path):
    w = make_world(tmp_path)
    spec = _spec(w)
    job_dir = w.muse / "jobs" / LJ.job_dir_name(LJ.make_job_key(FILM_ID, "w9", "video", "acc_1"))
    job_dir.mkdir(parents=True)
    (job_dir / "stray.txt").write_text("not ours", encoding="utf-8")
    out = LJ.prepare_job(spec, store=w.store)
    assert not out["ok"] and out["code"] == "JOB_DIR_EXISTS"
    assert (job_dir / "stray.txt").read_text(encoding="utf-8") == "not ours" and not (job_dir / "batch_request.json").exists()


@pytest.mark.parametrize("mutate, code", [
    (lambda s: s.update(lease_token="x"), "SECRET_IN_SPEC"),
    (lambda s: s["slots"][0].update(cookie="x"), "SECRET_IN_SPEC"),
    (lambda s: s.update(extra=1), "SPEC_INVALID"),
    (lambda s: s.update(kind="reels"), "KIND_NOT_SUPPORTED"),
    (lambda s: s.update(kind="stills"), "SPEC_INVALID"),   # a first frame is not a stills input (role ref only)
    (lambda s: s["slots"][0].update(aspect_ratio="16:9"), "SPEC_INVALID"),   # aspect_ratio is for stills only
    (lambda s: (s.update(kind="stills"), s["slots"][0].update(aspect_ratio="4:3", inputs=[
        {"role": "ref", "path": s["slots"][0]["inputs"][0]["path"]}])), "SPEC_INVALID"),
    (lambda s: (s.update(kind="stills"), s["slots"][0].update(inputs=[
        {"role": "ref", "path": s["slots"][0]["inputs"][0]["path"]}] * 5)), "SPEC_INVALID"),   # at most 4 refs
    (lambda s: (s.update(kind="stills"), s["slots"][0].update(inputs=[
        {"role": "ref", "path": s["slots"][0]["inputs"][0]["path"]}] * 2)), "SPEC_INVALID"),   # one name per ref
    (lambda s: (s.update(kind="stills"), s["slots"][0].update(slot_id="kf", inputs=[
        {"role": "ref", "path": s["slots"][0]["inputs"][0]["path"]}])), "SPEC_INVALID"),   # kf_receipt.json is reserved
    (lambda s: (s.update(kind="stills"), s["slots"][0].update(slot_id="Batch", inputs=[
        {"role": "ref", "path": s["slots"][0]["inputs"][0]["path"]}])), "SPEC_INVALID"),   # case-insensitive on Windows
    (lambda s: (s.update(kind="stills"), s.update(slots=[
        {**s["slots"][0], "slot_id": f"shot_{k:02d}", "child_key": f"k{k}", "shot_id": f"S{k}",
         "inputs": [{"role": "ref", "path": s["slots"][0]["inputs"][0]["path"]}]} for k in range(1, 6)])),
     "SPEC_INVALID"),   # a stills batch holds at most 4 slots
    (lambda s: s["slots"][0].pop("prompt_text"), "SPEC_INVALID"),
    (lambda s: s["slots"][0].update(input_digest="nothex"), "SPEC_INVALID"),
    (lambda s: s["slots"][0]["inputs"][0].update(path="C:/nope/missing.png"), "INPUT_MISSING"),
    (lambda s: s["slots"].append(copy.deepcopy(s["slots"][0])), "SPEC_INVALID"),
    (lambda s: s["slots"].append({**s["slots"][0], "slot_id": "shot_02", "child_key": "k10", "take_index": 2}),
     "SPEC_INVALID"),   # two takes of one shot version never share a batch
])
def test_a_bad_spec_is_refused_and_nothing_is_written(tmp_path, mutate, code):
    w = make_world(tmp_path)
    spec = _spec(w)
    mutate(spec)
    out = LJ.prepare_job(spec, store=w.store)
    assert not out["ok"] and out["code"] == code
    assert not (w.muse / "jobs" / LJ.job_dir_name(LJ.make_job_key(FILM_ID, "w9", "video", "acc_1"))).exists()


def test_take_identity_rules_and_rebind(tmp_path):
    w = make_world(tmp_path, n=1)
    spec = _spec(w)
    spec["slots"][0].update(shot_id="S1", child_key="k9", slot_id="shot_01")
    # S1 v1 is held by the world's PENDING child: another wave may not take it
    busy = LJ.prepare_job(spec, store=w.store)
    assert not busy["ok"] and busy["code"] == "SHOT_VERSION_BUSY"
    # settle the first attempt NOT_SENT in the job DB (what intake does), then the identity needs a rebind
    with w.store.transaction() as conn:
        conn.execute("UPDATE children SET state = 'NOT_SENT' WHERE job_key = ?", (w.job["job_key"],))
    plain = LJ.prepare_job(spec, store=w.store)
    assert not plain["ok"] and plain["code"] == "TAKE_IDENTITY_EXISTS"
    wrong = copy.deepcopy(spec)
    wrong["slots"][0]["rebind_of"] = {"batch_id": "deadbeef0000", "request_id": w.slot(0)["request_id"]}
    assert LJ.prepare_job(wrong, store=w.store)["code"] == "REBIND_REFUSED"
    good = copy.deepcopy(spec)
    good["slots"][0]["rebind_of"] = {"batch_id": w.job["job_dir"], "request_id": w.slot(0)["request_id"]}
    out = LJ.prepare_job(good, store=w.store)
    assert out["ok"], out
    request = json.loads(Path(out["batch_request"]).read_text(encoding="utf-8"))
    assert request["slots"][0]["rebind_of"] == {"batch_id": w.job["job_dir"], "request_id": w.slot(0)["request_id"]}
    assert request["slots"][0]["request_id"] != w.slot(0)["request_id"]   # a fresh attempt id


def test_a_job_state_change_and_its_event_are_one_transaction(tmp_path):
    w = make_world(tmp_path)
    kinds = [e["kind"] for e in w.store.events(job_key=w.job["job_key"])]
    assert kinds == ["JOB_QUEUED", "JOB_ADMITTED"]
    # the events.jsonl projection is derived from the rows, id-keyed
    lines = [json.loads(x) for x in (w.film / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [x["kind"] for x in lines] == kinds and lines[0]["id"] < lines[1]["id"]
    assert LJ.project_events(w.store, w.film, FILM_ID) == 0   # nothing new, nothing duplicated
    # a failing transaction leaves neither the state change nor its event
    with pytest.raises(RuntimeError):
        with w.store.transaction() as conn:
            conn.execute("UPDATE jobs SET state = 'AMBIGUOUS' WHERE job_key = ?", (w.job["job_key"],))
            LJ.add_event(conn, film_id=FILM_ID, job_key=w.job["job_key"], kind="X")
            raise RuntimeError("boom")
    assert w.store.find_job(w.job["job_key"])["state"] == "ADMITTED"
    assert len(w.store.events(job_key=w.job["job_key"])) == 2


# ---- the runtime identity comes from the pinned runtime, never from the caller (contract s5, s12) -----------------------
def test_request_carries_the_runtime_identity_the_muse_lane_accepts(tmp_path, monkeypatch):
    from film_studio.runtime import layout
    from muse_studio.core.lane_producer import check_runtime, validate_lane_request
    rt = tmp_path / "rt"
    ident = write_fake_runtime(rt, commit="abc123def456")
    monkeypatch.setenv("STUDIO_RUNTIME_ROOT", str(rt))
    w = make_world(tmp_path)
    assert w.request["muse_commit"] == "abc123def456"
    assert w.request["runtime_manifest_sha256"] == ident["runtime_manifest_sha256"]
    manifest = layout(rt, MUSE_TAG)["manifest"]
    assert w.request["runtime_manifest_sha256"] == sha(manifest.read_bytes())
    # the identity the lane computes from the very same manifest (tag, commit, manifest file sha256)
    lane_ident = {"tag": MUSE_TAG, "commit": "abc123def456", "manifest_sha256": sha(manifest.read_bytes())}
    check_runtime(w.request, lane_ident)
    validate_lane_request(w.request, film_project=w.muse, job_dir=w.job_dir, account_id="acc_1")
    # persisted with the job and in the frozen job document
    assert (w.job["muse_commit"], w.job["runtime_manifest_sha256"]) == ("abc123def456", ident["runtime_manifest_sha256"])
    doc = json.loads((w.film / "takes" / "jobs" / w.job["job_dir"] / "frozen.json").read_text(encoding="utf-8"))
    assert doc["muse_commit"] == "abc123def456" and doc["runtime_manifest_sha256"] == ident["runtime_manifest_sha256"]


def test_the_lane_refuses_a_request_whose_commit_differs_from_its_runtime(tmp_path):
    from muse_studio.core.lane_producer import LaneRefusal, check_runtime
    w = make_world(tmp_path)
    other = {"tag": MUSE_TAG, "commit": "not-the-commit", "manifest_sha256": w.request["runtime_manifest_sha256"]}
    with pytest.raises(LaneRefusal):
        check_runtime(w.request, other)


def test_missing_manifest_is_runtime_unavailable(tmp_path, monkeypatch):
    monkeypatch.setenv("STUDIO_RUNTIME_ROOT", str(tmp_path / "no-such-root"))
    store = LJ.JobStore(tmp_path / "jobs.sqlite3")
    res = LJ.prepare_job(_plain_spec(tmp_path), store=store)
    assert not res["ok"] and res["code"] == "RUNTIME_UNAVAILABLE"
    assert store.find_job(LJ.make_job_key(FILM_ID, "w9", "video", "acc_1")) is None


def test_manifest_of_another_tag_or_without_commit_is_runtime_unavailable(tmp_path, monkeypatch):
    from film_studio.runtime import layout
    rt = tmp_path / "rt"
    write_fake_runtime(rt)
    monkeypatch.setenv("STUDIO_RUNTIME_ROOT", str(rt))
    manifest = layout(rt, MUSE_TAG)["manifest"]
    sidecar = layout(rt, MUSE_TAG)["manifest_sha256"]
    store = LJ.JobStore(tmp_path / "jobs.sqlite3")
    spec = _plain_spec(tmp_path)
    for doc in ({"tag": "another-tag", "commit": FAKE_COMMIT}, {"tag": MUSE_TAG, "commit": ""}, {"tag": MUSE_TAG},
                ["not", "a", "dict"]):
        manifest.write_text(json.dumps(doc), encoding="utf-8")
        sidecar.unlink(missing_ok=True)
        res = LJ.prepare_job(copy.deepcopy(spec), store=store)
        assert not res["ok"] and res["code"] == "RUNTIME_UNAVAILABLE", doc
    manifest.write_text("{not json", encoding="utf-8")
    res = LJ.prepare_job(copy.deepcopy(spec), store=store)
    assert not res["ok"] and res["code"] == "RUNTIME_UNAVAILABLE"


def test_sidecar_mismatch_is_runtime_unavailable(tmp_path, monkeypatch):
    from film_studio.runtime import layout
    rt = tmp_path / "rt"
    write_fake_runtime(rt)
    monkeypatch.setenv("STUDIO_RUNTIME_ROOT", str(rt))
    layout(rt, MUSE_TAG)["manifest_sha256"].write_text("0" * 64 + "  m.json\n", encoding="utf-8")
    res = LJ.prepare_job(_plain_spec(tmp_path), store=LJ.JobStore(tmp_path / "jobs.sqlite3"))
    assert not res["ok"] and res["code"] == "RUNTIME_UNAVAILABLE" and "sidecar" in res["reason"]


def test_a_spec_cannot_name_the_runtime_identity(tmp_path):
    store = LJ.JobStore(tmp_path / "jobs.sqlite3")
    for key in ("muse_commit", "runtime_manifest_sha256"):
        spec = _plain_spec(tmp_path)
        spec[key] = "forged"
        res = LJ.prepare_job(spec, store=store)
        assert not res["ok"] and res["code"] == "SPEC_INVALID", key


def test_a_replay_under_another_runtime_identity_is_refused_not_reused(tmp_path, monkeypatch):
    w = make_world(tmp_path)
    again = LJ.prepare_job(_world_spec(w), store=w.store)
    assert again["ok"] and again["created"] is False   # same runtime: idempotent
    rt = tmp_path / "rt2"
    write_fake_runtime(rt, commit="a-different-commit")
    monkeypatch.setenv("STUDIO_RUNTIME_ROOT", str(rt))
    changed = LJ.prepare_job(_world_spec(w), store=w.store)
    assert not changed["ok"] and changed["code"] == "JOB_DIGEST_CONFLICT"


def test_a_v2_database_migrates_to_v3_with_the_identity_columns(tmp_path):
    import sqlite3
    db = tmp_path / "old.sqlite3"
    LJ.JobStore(db)
    with sqlite3.connect(db) as conn:
        conn.execute("ALTER TABLE jobs DROP COLUMN muse_commit")
        conn.execute("ALTER TABLE jobs DROP COLUMN runtime_manifest_sha256")
        conn.execute("PRAGMA user_version = 2")
    LJ.JobStore(db)
    with sqlite3.connect(db) as conn:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(jobs)")}
        assert {"muse_commit", "runtime_manifest_sha256"} <= cols
        assert conn.execute("PRAGMA user_version").fetchone()[0] == LJ.SCHEMA_VERSION == 3


def _plain_spec(tmp_path):
    film, muse = tmp_path / "afp" / FILM_ID, tmp_path / "muse" / FILM_ID
    film.mkdir(parents=True, exist_ok=True)
    muse.mkdir(parents=True, exist_ok=True)
    (film / "film.json").write_text(json.dumps({"film_id": FILM_ID}), encoding="utf-8")
    ff = tmp_path / "first_frame.png"
    ff.write_bytes(b"png-bytes")
    return {"film_root": str(film), "muse_film": str(muse), "wave_id": "w9", "kind": "video", "account_id": "acc_1",
            "lease_key": "L-w9", "epoch": 1, "muse_tag": MUSE_TAG, "quality": "max",
            "slots": [{"slot_id": "shot_01", "child_key": "k9", "shot_id": "S9", "shot_version": 1, "take_index": 1,
                       "input_digest": sha(b"x"), "prompt_text": "p", "inputs": [{"role": "first_frame", "path": str(ff)}]}]}


def _world_spec(w):
    from muse_studio.core.design_check import render_fingerprint
    shots = [{"shot_id": f"S{i}", "compiled_prompt": f"prompt {i}", "duration_s": 5} for i in (1, 2)]
    ff = w.tmp / "first_frame.png"
    return {"film_root": str(w.film), "muse_film": str(w.muse), "wave_id": "w1", "kind": "video", "account_id": "acc_1",
            "lease_key": "L-w1", "epoch": 1, "muse_tag": MUSE_TAG, "quality": "max",
            "slots": [{"slot_id": f"shot_{i:02d}", "child_key": f"c{i}", "shot_id": f"S{i}", "shot_version": 1,
                       "take_index": 1, "input_digest": render_fingerprint(shots[i - 1], False),
                       "prompt_text": f"prompt {i}", "inputs": [{"role": "first_frame", "path": str(ff)}]}
                      for i in (1, 2)]}


def test_a_retried_video_slot_carries_its_correction_into_the_request_and_the_frozen_prompt(tmp_path):
    plain, fixed = _plain_spec(tmp_path), _plain_spec(tmp_path)
    fixed["slots"][0].update(prompt_text="p No zoom.", prompt_suffix="No zoom.")
    store = LJ.JobStore(tmp_path / "jobs.sqlite3")
    res = LJ.prepare_job(fixed, store=store)
    assert res["ok"], res
    job_dir = next((tmp_path / "muse" / FILM_ID / "jobs").iterdir())
    request = json.loads((job_dir / "batch_request.json").read_text(encoding="utf-8"))
    assert request["slots"][0]["prompt_suffix"] == "No zoom."
    frozen = tmp_path / "afp" / FILM_ID / "takes" / "jobs" / job_dir.name
    assert (frozen / "shot_01" / "prompt.txt").read_text(encoding="utf-8") == "p No zoom."
    # the same key without the correction is another request, never silently the same one
    assert LJ.prepare_job(plain, store=store)["code"] == "JOB_DIGEST_CONFLICT"


def test_a_slot_without_a_correction_has_no_prompt_suffix_key(tmp_path):
    assert LJ.prepare_job(_plain_spec(tmp_path), store=LJ.JobStore(tmp_path / "jobs.sqlite3"))["ok"]
    job_dir = next((tmp_path / "muse" / FILM_ID / "jobs").iterdir())
    request = json.loads((job_dir / "batch_request.json").read_text(encoding="utf-8"))
    assert "prompt_suffix" not in request["slots"][0]


@pytest.mark.parametrize("update", [
    {"prompt_suffix": ""}, {"prompt_suffix": " No zoom."}, {"prompt_suffix": 3},
    {"prompt_suffix": "No zoom."},    # prompt_text does not end with it: the sent and the frozen prompt would differ
])
def test_a_bad_prompt_suffix_is_refused(tmp_path, update):
    spec = _plain_spec(tmp_path)
    spec["slots"][0].update(update)
    res = LJ.prepare_job(spec, store=LJ.JobStore(tmp_path / "jobs.sqlite3"))
    assert not res["ok"] and res["code"] == "SPEC_INVALID" and "prompt_suffix" in res["reason"]
