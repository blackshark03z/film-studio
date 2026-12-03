"""S5 (MERGE_INVENTORY A3): AFP side of a stills batch. prepare_job (kind=stills) writes a request whose slots carry the
`still` block Muse's keyframe path needs; intake registers `keyframes/<slot>.png` + receipts exactly like clips.
Fixture lane outputs only: no Muse process, no network."""
from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from film_pipeline.agentic import lane_autopilot as AP
from film_pipeline.agentic import lane_intake as LI
from film_pipeline.agentic import lane_jobs as LJ
from s2_lite_support import FILM_ID, make_world, sha
from test_request_held_reconcile import _audit_rows, _lease_state
from test_s2_lite_intake import FakeMuse, attempt_of, list_takes


def stills_world(tmp_path):
    return make_world(tmp_path, kind="stills")


def png(slot_id: str) -> bytes:
    return b"\x89PNG\r\n\x1a\n" + f"still-{slot_id}".encode() * 40


def write_still(w, i: int, data: bytes | None = None, *, failed_in_batch: bool = False) -> dict:
    """What a clean stills lane leaves for slot ``i``: keyframes/<slot>.png + <slot>_receipt.json; returns the
    kf_receipt.json item and the ledger attempt."""
    s = w.slot(i)
    data = png(s["slot_id"]) if data is None else data
    kdir = w.batch_dir() / "keyframes"
    kdir.mkdir(parents=True, exist_ok=True)
    (kdir / f"{s['slot_id']}.png").write_bytes(data)
    w.clips[s["slot_id"]] = data
    digest = sha(png(s["slot_id"]))
    (kdir / f"{s['slot_id']}_receipt.json").write_text(json.dumps(
        {"batch_id": w.request["batch_id"], "shot_id": s["shot_id"], "slot_id": s["slot_id"],
         "request_id": s["request_id"], "output_file": f"{s['slot_id']}.png", "sha256": digest, "status": "ok"}),
        encoding="utf-8")
    return {"slot_id": s["slot_id"], "request_id": s["request_id"], "sha256": digest,
            "_group": "failed_keyframes" if failed_in_batch else "keyframes"}


def stills_run(w, items: list[dict]) -> None:
    kf = {"batch_id": w.request["batch_id"], "keyframes": [], "failed_keyframes": []}
    for it in items:
        kf[it.pop("_group")].append(it)
    (w.batch_dir() / "keyframes" / "kf_receipt.json").write_text(json.dumps(kf), encoding="utf-8")
    idx = list(range(len(w.slots)))
    w.write_ledger([w.attempt(i) for i in idx])
    w.write_lane_result([w.lane_child(i) for i in idx])


def intake(w, **kw):
    return LI.intake_job(w.job["job_key"], store=w.store, broker_db=w.broker.db_path, muse_runner=FakeMuse(w), **kw)


def states(w):
    return {c["slot_id"]: (c["state"], c["reason"]) for c in w.store.children(w.job["job_key"])}


def stills_takes(w):
    d = w.film / "takes"
    return sorted(p.name for p in d.iterdir() if p.is_file() and p.suffix in (".png", ".mp4")) if d.is_dir() else []


# ---- prepare -------------------------------------------------------------------------------------------------------
def test_prepare_stills_writes_the_still_block(tmp_path):
    w = stills_world(tmp_path)
    assert w.job["job_key"] == f"{FILM_ID}:w1:stills:acc_1"
    req = w.request
    assert req["kind"] == "stills" and len(req["slots"]) == 2
    ff = (tmp_path / "first_frame.png").read_bytes()
    for i, slot in enumerate(req["slots"], start=1):
        still = slot["still"]
        assert still["prompt"] == f"prompt {i}" and still["aspect_ratio"] == "16:9"
        (ref,) = still["refs"]
        p = Path(ref["path"])
        assert ref["role"] == "ref" and p.is_absolute() and p.parent.name == slot["slot_id"]   # AFP frozen copy
        assert p.read_bytes() == ff and ref["sha256"] == hashlib.sha256(ff).hexdigest()


def test_prepare_stills_keeps_the_aspect_ratio(tmp_path):
    w = stills_world(tmp_path)
    ref = tmp_path / "face.png"
    ref.write_bytes(b"face")
    spec = {"film_root": str(w.film), "muse_film": str(w.muse), "wave_id": "w9", "kind": "stills",
            "account_id": "acc_1", "lease_key": "L-w9", "epoch": 1, "muse_tag": "muse-v1.0-r15",
            "slots": [{"slot_id": "shot_01", "child_key": "k9", "shot_id": "S9", "shot_version": 1, "take_index": 1,
                       "input_digest": sha(b"x"), "prompt_text": "p", "aspect_ratio": "9:16",
                       "inputs": [{"role": "ref", "path": str(ref)}]}]}
    out = LJ.prepare_job(spec, store=w.store)
    assert out["ok"], out
    job = w.store.find_job(out["job_key"])
    req = json.loads((Path(job["job_dir_path"]) / "batch_request.json").read_text(encoding="utf-8"))
    assert req["slots"][0]["still"]["aspect_ratio"] == "9:16"


# ---- intake ------------------------------------------------------------------------------------------------------
def test_clean_stills_run_registers_png_takes(tmp_path):
    w = stills_world(tmp_path)
    assert w.check(0, 1)["go"]
    stills_run(w, [write_still(w, 0), write_still(w, 1)])
    out = intake(w)
    assert out["ok"] and out["state"] == "REGISTERED" and not out["attention"], out
    assert states(w) == {"shot_01": ("REGISTERED", "RESULT_EXACT_EVIDENCE"),
                         "shot_02": ("REGISTERED", "RESULT_EXACT_EVIDENCE")}
    assert stills_takes(w) == ["S1_v1_t1.png", "S2_v1_t1.png"]
    assert (w.film / "takes" / "S1_v1_t1.png").read_bytes() == w.clips["shot_01"]
    takes = list_takes(w.film)
    assert len(takes) == 2 and all(t.provider == "muse" for t in takes)
    assert w.store.find_job(w.job["job_key"])["broker_settled"] == 1


@pytest.mark.parametrize("first_verdict", ["PASS", "FAIL"])
def test_request_held_still_keeps_registered_sibling_verdict(tmp_path, first_verdict):
    w = stills_world(tmp_path)
    assert w.check(0, 1)["go"]
    w.broker.hold_child(w.lease_key, lease_token=w.token, child_key=w.slot(1)["child_key"],
                        reason="LANE_RESULT_AWAITS_INTAKE")
    stills_run(w, [write_still(w, 0), write_still(w, 1)])
    w.write_lane_result([w.lane_child(0), w.lane_child(1)], simulate=False)
    receipt = w.batch_dir() / "keyframes" / "shot_02_receipt.json"
    good = receipt.read_bytes()
    receipt.write_text(json.dumps({**json.loads(good), "status": "unknown"}), encoding="utf-8")
    checked = []

    def check(_muse, items):
        checked.append([r["slot_id"] for r in items])
        rows = [{**r, "verdict": first_verdict if r["slot_id"] == "shot_01" else "PASS"} for r in items]
        resend = [r["shot_id"] for r in rows if r["verdict"] == "FAIL"]
        return {"status": "RUN", "results": rows, "resend": resend,
                "corrections": {i: "Reframe the actor" for i in resend}}

    first = intake(w, kf_checker=check)
    assert states(w) == {"shot_01": ("REGISTERED", "RESULT_EXACT_EVIDENCE"),
                         "shot_02": ("AMBIGUOUS", "RECEIPT_STATUS_UNKNOWN")}
    (old_row,) = first["kf_check"]["results"]
    assert old_row["verdict"] == first_verdict
    receipt.write_bytes(good)

    out = intake(w, reconcile_request_held=True, kf_checker=check)

    assert out["ok"] and out["state"] == "REGISTERED" and out["post"]["broker_settled"], out
    assert checked == [["shot_01"], ["shot_02"]]
    merged = json.loads(Path(out["kf_check"]["report_path"]).read_text(encoding="utf-8"))
    assert merged["results"][0] == old_row
    assert [(r["slot_id"], r["verdict"]) for r in merged["results"]] == [("shot_01", first_verdict), ("shot_02", "PASS")]
    assert merged["resend"] == first["kf_check"]["resend"]
    assert merged["corrections"] == first["kf_check"]["corrections"]


def test_a_still_that_does_not_match_its_receipt_is_not_registered(tmp_path):
    w = stills_world(tmp_path)
    assert w.check(0, 1)["go"]
    stills_run(w, [write_still(w, 0, b"\x89PNG other bytes" * 30), write_still(w, 1)])
    intake(w)
    st = states(w)
    assert st["shot_01"][0] != "REGISTERED" and st["shot_02"] == ("REGISTERED", "RESULT_EXACT_EVIDENCE"), st
    assert stills_takes(w) == ["S2_v1_t1.png"]


def test_kf_receipt_contradicting_the_slot_receipt_is_ambiguous(tmp_path):
    w = stills_world(tmp_path)
    assert w.check(0, 1)["go"]
    stills_run(w, [write_still(w, 0, failed_in_batch=True), write_still(w, 1)])
    intake(w)
    st = states(w)
    assert st["shot_01"][1] == "BATCH_RECEIPT_CONTRADICTS_SLOT_RECEIPT", st
    assert st["shot_02"] == ("REGISTERED", "RESULT_EXACT_EVIDENCE")


def test_kf_receipt_of_another_batch_registers_nothing(tmp_path):
    w = stills_world(tmp_path)
    assert w.check(0, 1)["go"]
    stills_run(w, [write_still(w, 0), write_still(w, 1)])
    kf = w.batch_dir() / "keyframes" / "kf_receipt.json"
    kf.write_text(json.dumps({**json.loads(kf.read_text(encoding="utf-8")), "batch_id": "elsewhere"}), encoding="utf-8")
    intake(w)
    assert all(st[0] != "REGISTERED" for st in states(w).values()), states(w)
    assert stills_takes(w) == []


def test_kf_receipt_entry_of_another_batch_is_not_registered(tmp_path):
    """Top-level batch_id is right, but one entry names another batch: that slot is not registered."""
    w = stills_world(tmp_path)
    assert w.check(0, 1)["go"]
    stills_run(w, [write_still(w, 0), write_still(w, 1)])
    kf = w.batch_dir() / "keyframes" / "kf_receipt.json"
    data = json.loads(kf.read_text(encoding="utf-8"))
    data["keyframes"][0]["batch_id"] = "elsewhere"
    kf.write_text(json.dumps(data), encoding="utf-8")
    intake(w)
    st = states(w)
    assert st["shot_01"][0] != "REGISTERED" and st["shot_02"] == ("REGISTERED", "RESULT_EXACT_EVIDENCE"), st
    assert stills_takes(w) == ["S2_v1_t1.png"]


def test_a_clip_in_a_stills_batch_is_not_a_take(tmp_path):
    """A stills job only takes images: an .mp4 named for the slot never becomes a take."""
    w = stills_world(tmp_path)
    assert w.check(0, 1)["go"]
    items = [write_still(w, 1)]
    w.write_clip(0, name="shot_01.mp4", sub="keyframes")
    s = w.slot(0)
    (w.batch_dir() / "keyframes" / "shot_01_receipt.json").write_text(json.dumps(
        {"batch_id": w.request["batch_id"], "shot_id": s["shot_id"], "slot_id": s["slot_id"],
         "request_id": s["request_id"], "sha256": sha(w.clips["shot_01"]), "status": "ok"}), encoding="utf-8")
    stills_run(w, items)
    intake(w)
    st = states(w)
    assert st["shot_01"][0] != "REGISTERED" and st["shot_02"][0] == "REGISTERED", st
    assert stills_takes(w) == ["S2_v1_t1.png"]


@pytest.fixture
def rejected_still_world(tmp_path):
    w = make_world(tmp_path, n=3, kind="stills", slot_ids=["KF_S1", "KF_S2", "PROP_PHONE__sheet"])
    assert w.check(0, 1, 2)["go"]
    w.broker.hold_child(w.lease_key, lease_token=w.token, child_key=w.slot(2)["child_key"],
                        reason="LANE_RESULT_AWAITS_INTAKE")
    assert _lease_state(w) == "QUARANTINED_PENDING_RECONCILE"
    keyframes = w.batch_dir() / "keyframes"
    keyframes.mkdir()
    kf = {"batch_id": w.request["batch_id"], "keyframes": [], "failed_keyframes": []}
    for i, slot in enumerate(w.slots):
        failed = i == 2
        name = f"{slot['slot_id']}.png"
        path = keyframes / name
        with Image.new("RGB", (1920, 1280) if failed else (2048, 1152), (i, 0, 0)) as image:
            image.save(path)
        digest = sha(path.read_bytes())
        status = "failed" if failed else "ok"
        rec = {"slot_id": slot["slot_id"], "status": status, "sha256": digest}
        w.write_receipt(i, digest, name=f"keyframes/{slot['slot_id']}_receipt.json", output_file=name,
                        status=status, bytes=path.stat().st_size,
                        reason="generated image dimensions 1920x1280, expected 2048x1152 (16:9)" if failed else "")
        if failed:
            rec["error"] = "unexpected dimensions"
        kf["failed_keyframes" if failed else "keyframes"].append(rec)
    (keyframes / "kf_receipt.json").write_text(json.dumps(kf), encoding="utf-8")
    archive = w.batch_dir() / f"{w.request['batch_id']}_kf_result.zip"
    with zipfile.ZipFile(archive, "w") as result:
        for path in keyframes.iterdir():
            result.write(path, path.relative_to(w.batch_dir()).as_posix())
    w.write_ledger([w.attempt(i) for i in range(3)])
    w.write_lane_result([w.lane_child(0), w.lane_child(1), w.lane_child(2, "FAILED_TERMINAL")], simulate=False)
    return w, archive


def _custody(w):
    ctx = SimpleNamespace(muse=w.muse, D=w.tmp, _custody=None, _job_children=None,
                          cfg={"jobs_db": str(w.store.path), "broker_db": str(w.broker.db_path)})
    ctx._ledger_attempts = lambda: AP.Ctx._ledger_attempts(ctx)
    ctx._custody_default = lambda jd, info: AP.Ctx._custody_default(ctx, jd, info)
    return ctx


@pytest.mark.parametrize("mode", ["normal", "request-held", "late"])
def test_rejected_still_resolves_at_full_spend_and_stays_out_of_takes(rejected_still_world, mode):
    w, archive = rejected_still_world
    slot = w.slot(2)["slot_id"]
    member = f"keyframes/{slot}.png"
    with zipfile.ZipFile(archive) as result:
        original = result.read(member)
    digest = sha(original)
    hold = mode == "request-held"
    late = mode == "late"
    if hold:
        receipt = w.batch_dir() / f"keyframes/{slot}_receipt.json"
        good = receipt.read_bytes()
        receipt.write_text(json.dumps({**json.loads(good), "sha256": "0" * 64}), encoding="utf-8")
        first = intake(w)
        assert states(w)[slot] == ("AMBIGUOUS", "LANE_RECEIPT_DISAGREE")
        assert first["post"]["broker_settled"] is False
        assert w.store.find_job(w.job["job_key"])["broker_settled"] == 0
        assert _lease_state(w) == "QUARANTINED_PENDING_RECONCILE"
        assert w.child_row(2)["final"] == 0 and all(w.child_row(i)["final"] for i in (0, 1))
        assert AP.Ctx._request_held_eligible(_custody(w), w.job["job_dir"])
        siblings = w.store.children(w.job["job_key"])[:2]
        attempts = [attempt_of(w, i) for i in (0, 1)]
        qc = w.store.find_job(w.job["job_key"])["qc_state"]
        kf_report = Path(first["kf_check"]["report_path"]).read_bytes()
        receipt.write_bytes(good)
        with w.store.transaction() as conn:
            conn.execute("UPDATE jobs SET broker_settled = 1 WHERE job_key = ?", (w.job["job_key"],))
    elif late:
        lane_path = w.job_dir / "lane_result.json"
        recovered = json.loads(lane_path.read_text(encoding="utf-8"))
        w.write_lane_result([w.lane_child(i, "AMBIGUOUS") for i in range(3)], simulate=False)
        assert intake(w)["state"] == "AMBIGUOUS"
        recovered["late_result"] = {"result_zip": archive.name, "result_zip_sha256": sha(archive.read_bytes()),
                                    "chat_url_source": "operator", "unpack_verified": True}
        lane_path.write_text(json.dumps(recovered), encoding="utf-8")

    out = intake(w, reconcile_request_held=hold, reconcile_late_result=late)
    assert out["ok"] and out["state"] == "REGISTERED" and out["post"]["broker_settled"] is True, out
    failure = w.store.children(w.job["job_key"])[2]
    suffix = {"normal": "", "request-held": "_REQUEST_HELD", "late": "_LATE"}[mode]
    assert (failure["state"], failure["reason"]) == ("FAILED_TERMINAL", "RECEIPT_EXPLICIT_FAILURE" + suffix)
    assert not failure["take_id"] and not failure["clip_sha256"]
    evidence = json.loads(failure["evidence"])
    assert evidence["rejected_clip_sha256"] == evidence["failed_receipt"]["rejected_clip_sha256"] == digest
    if hold or late:
        mark = "reconcile_request_held_failed" if hold else "reconcile_late_failed"
        assert evidence[mark]["rejected_clip_sha256"] == digest
        assert [r[0] for r in _audit_rows(w, mark.upper())] == [failure["child_key"]]
    assert (w.film / "takes" / "quarantine" / w.job["job_dir"] / f"{slot}.png").read_bytes() == original
    assert stills_takes(w) == ["S1_v1_t1.png", "S2_v1_t1.png"] and len(list_takes(w.film)) == 2
    assert attempt_of(w, 2)["reason"] == "RESULT_REJECTED"
    assert w.child_row(2)["spent"] == 1.0 and _lease_state(w) == "RELEASED"
    assert w.store.find_job(w.job["job_key"])["broker_settled"] == 1
    assert AP.Ctx.custody_clear(_custody(w), w.job["job_dir"], {}) == (True, "")
    if hold:
        assert w.store.children(w.job["job_key"])[:2] == siblings
        assert [attempt_of(w, i) for i in (0, 1)] == attempts
        assert w.store.find_job(w.job["job_key"])["qc_state"] == qc
        assert Path(first["kf_check"]["report_path"]).read_bytes() == kf_report
    with zipfile.ZipFile(archive) as result:
        assert result.read(member) == original


def test_legacy_paid_rejection_counts_using_the_exact_child_evidence(rejected_still_world):
    w, _ = rejected_still_world
    assert intake(w)["post"]["broker_settled"]
    attempts = [attempt_of(w, i) for i in range(3)]
    attempts[2]["reason"] = "FAILED_TERMINAL"
    w.write_ledger(attempts)

    rows, error = AP.Ctx._ledger_attempts(_custody(w))

    assert not error and AP._paid_renders(rows, w.slot(2)["shot_id"]) == 1
    assert attempt_of(w, 2)["reason"] == "FAILED_TERMINAL"
    attempts[2]["request_id"] = "another-request"
    w.write_ledger(attempts)
    rows, error = AP.Ctx._ledger_attempts(_custody(w))
    assert not error and AP._paid_renders(rows, w.slot(2)["shot_id"]) == 0


@pytest.mark.parametrize("problem", ["missing hash", "wrong name", "wrong bytes", "wrong batch hash", "duplicate"])
def test_a_failed_still_with_unproven_media_stays_held(rejected_still_world, problem):
    w, _ = rejected_still_world
    slot = w.slot(2)["slot_id"]
    keyframes = w.batch_dir() / "keyframes"
    clip = keyframes / f"{slot}.png"
    receipt = keyframes / f"{slot}_receipt.json"
    rec = json.loads(receipt.read_text(encoding="utf-8"))
    if problem == "missing hash":
        rec.pop("sha256")
    elif problem == "wrong name":
        rec["output_file"] = "other.png"
    elif problem == "wrong bytes":
        clip.write_bytes(b"other bytes")
    elif problem == "wrong batch hash":
        batch = keyframes / "kf_receipt.json"
        kf = json.loads(batch.read_text(encoding="utf-8"))
        kf["failed_keyframes"][0]["sha256"] = "0" * 64
        batch.write_text(json.dumps(kf), encoding="utf-8")
    elif problem == "duplicate":
        duplicate = keyframes / "duplicate" / clip.name
        duplicate.parent.mkdir()
        duplicate.write_bytes(clip.read_bytes())
    receipt.write_text(json.dumps(rec), encoding="utf-8")
    first = intake(w)
    assert states(w)[slot] == ("AMBIGUOUS", "LANE_RECEIPT_DISAGREE")
    assert first["post"]["broker_settled"] is False and w.child_row(2)["final"] == 0
    assert intake(w, reconcile_request_held=True)["code"] == "RECONCILE_REFUSED"
    assert not (w.film / "takes" / "quarantine" / w.job["job_dir"] / clip.name).exists()
