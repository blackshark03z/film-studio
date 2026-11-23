"""S5 (MERGE_INVENTORY A3): AFP side of a stills batch. prepare_job (kind=stills) writes a request whose slots carry the
`still` block Muse's keyframe path needs; intake registers `keyframes/<slot>.png` + receipts exactly like clips.
Fixture lane outputs only: no Muse process, no network."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from film_pipeline.agentic import lane_intake as LI
from film_pipeline.agentic import lane_jobs as LJ
from s2_lite_support import FILM_ID, make_world, sha
from test_s2_lite_intake import FakeMuse, list_takes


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


def intake(w):
    return LI.intake_job(w.job["job_key"], store=w.store, broker_db=w.broker.db_path, muse_runner=FakeMuse(w))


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
