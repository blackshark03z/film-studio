"""WP ship2-readiness W8 (ship1 D51, batch f142d75e2d0a): the Muse agent wrote receipts with no ``request_id`` anywhere.
Behind ``lane_stability_v1`` such a slot is a RESULT only when content hashes prove it; each missing or different hash
keeps it held. Fixtures only: no Muse process, no network."""
from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path
from typing import Any, Callable, Dict, List

import pytest

from muse_studio.core import lane_producer as lp
from muse_studio.tests.test_lane_reclassify import _old_result
from muse_studio.tests.test_round_a_lane_muse import _named_slots

BAD = "0" * 64


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write_handoff(path: Path, slots: List[Dict[str, Any]], *, request_ids: Dict[str, str] = {},
                  stated_prompt_sha: Dict[str, str] = {}) -> Dict[str, tuple]:
    """The dispatched zip: one ``shots/<slot>_<shot>/`` folder per slot, as ``BatchPackager`` writes it."""
    expected: Dict[str, tuple] = {}
    with zipfile.ZipFile(path, "w") as z:
        for s in slots:
            sid = s["slot_id"]
            folder = f"shots/{sid}_{s['shot_id']}/"
            prompt, frame = f"prompt of {sid}".encode(), f"first frame of {sid}".encode()
            expected[sid] = (stated_prompt_sha.get(sid, _sha(prompt)), _sha(frame))
            z.writestr(folder + "prompt.txt", prompt)
            z.writestr(folder + "assets/00.png", frame)
            z.writestr(folder + "request.json", json.dumps({
                "request_id": request_ids.get(sid, s["request_id"]), "slot_id": sid, "shot_id": s["shot_id"],
                "prompt_sha256": expected[sid][0], "first_frame": {"path": "assets/00.png", "sha256": expected[sid][1]}}))
    return expected


def d51_batch(batch_dir: Path, batch_id: str, slots: List[Dict[str, Any]],
              mutate: Callable[[Dict[str, Any], Dict[str, Any], Dict[str, Any], Path], None] = None,
              **handoff: Any) -> None:
    """Clips and receipts shaped like batch f142d75e2d0a: no request_id, no slot_id, no top-level sha256 in the slot
    receipt. ``mutate(slot_receipt, batch_row, batch_receipt, batch_dir)`` damages the first slot."""
    out = batch_dir / "verified_clips"
    out.mkdir(parents=True, exist_ok=True)
    zpath = batch_dir / f"{batch_id}_handoff.zip"
    expected = write_handoff(zpath, slots, **handoff)
    receipts, rows = {}, []
    for s in slots:
        sid = s["slot_id"]
        clip = f"clip of {sid} ".encode() * 100
        (out / f"{sid}.mp4").write_bytes(clip)
        common = {"shot_id": s["shot_id"], "status": "success", "output_file": f"{sid}.mp4",
                  "receipt_file": f"{sid}_receipt.json", "prompt_sha256": expected[sid][0],
                  "first_frame_sha256": expected[sid][1]}
        receipts[sid] = {"batch_id": batch_id, **common,
                         "verification": {"sha256": _sha(clip), "size_bytes": len(clip), "file_exists": True}}
        rows.append({**common, "sha256": _sha(clip), "size_bytes": len(clip)})
    whole = {"batch_id": batch_id, "status": "success", "shots": rows, "failed_shots": [],
             "total_requested": len(rows), "total_succeeded": len(rows),
             "input": {"handoff_zip": zpath.name, "handoff_sha256": _sha(zpath.read_bytes())}}
    if mutate:
        mutate(receipts[slots[0]["slot_id"]], rows[0], whole, batch_dir)
    for sid, doc in receipts.items():
        (out / f"{sid}_receipt.json").write_text(json.dumps(doc), encoding="utf-8")
    (out / "batch_receipt.json").write_text(json.dumps(whole), encoding="utf-8")


def _set(where: int, key: str, value: Any):
    def mutate(own, row, whole, batch_dir):
        target = (own, row, whole)[where]
        if value is None:
            target.pop(key, None)
        else:
            target[key] = value
    return mutate


def _clip_changed(own, row, whole, batch_dir):
    (batch_dir / "verified_clips" / own["output_file"]).write_bytes(b"other bytes " * 100)


def _handoff_changed(own, row, whole, batch_dir):
    with zipfile.ZipFile(batch_dir / whole["input"]["handoff_zip"], "a") as z:
        z.writestr("extra.txt", "rebuilt after the send")


OWN, ROW, WHOLE = 0, 1, 2
# name -> damage that must keep the first slot held
MUTATIONS = {
    "slot_batch_id_missing": _set(OWN, "batch_id", None),
    "slot_batch_id_other": _set(OWN, "batch_id", "b-other"),
    "batch_id_other": _set(WHOLE, "batch_id", "b-other"),
    "batch_id_missing": _set(WHOLE, "batch_id", None),
    "input_missing": _set(WHOLE, "input", None),
    "handoff_sha_missing": _set(WHOLE, "input", {"handoff_zip": "b1_handoff.zip"}),
    "handoff_sha_other": _set(WHOLE, "input", {"handoff_sha256": BAD}),
    "handoff_changed": _handoff_changed,
    "slot_prompt_sha_missing": _set(OWN, "prompt_sha256", None),
    "slot_prompt_sha_other": _set(OWN, "prompt_sha256", BAD),
    "row_prompt_sha_missing": _set(ROW, "prompt_sha256", None),
    "row_prompt_sha_other": _set(ROW, "prompt_sha256", BAD),
    "slot_frame_sha_missing": _set(OWN, "first_frame_sha256", None),
    "slot_frame_sha_other": _set(OWN, "first_frame_sha256", BAD),
    "row_frame_sha_missing": _set(ROW, "first_frame_sha256", None),
    "row_frame_sha_other": _set(ROW, "first_frame_sha256", BAD),
    "row_clip_sha_missing": _set(ROW, "sha256", None),
    "row_clip_sha_other": _set(ROW, "sha256", BAD),
    "clip_changed": _clip_changed,
    "slot_own_sha_other": _set(OWN, "sha256", BAD),
    "slot_verification_sha_other": _set(OWN, "verification", {"sha256": BAD}),
    "slot_request_id_other": _set(OWN, "request_id", "someone-else"),
    "row_request_id_other": _set(ROW, "request_id", "someone-else"),
    "slot_shot_other": _set(OWN, "shot_id", "S99"),
    "row_shot_missing": _set(ROW, "shot_id", None),
    "slot_status_missing": _set(OWN, "status", None),
    "row_status_unknown": _set(ROW, "status", "partial"),
    "listed_as_failed": lambda own, row, whole, d: whole.update(failed_shots=[{"slot_id": row["output_file"][:-4]}]),
}


def _classify(tmp_path, mutate=None, on=True, **handoff):
    slots = _named_slots()
    batch = tmp_path / "b1"
    d51_batch(batch, "b1", slots, mutate, **handoff)
    kids, _ = lp.classify_children(slots, batch, "b1", content_identity=on)
    return slots, {k["slot_id"]: k for k in kids}


def test_receipts_without_any_request_id_are_results_when_the_content_hashes_prove_them(tmp_path):
    slots, kids = _classify(tmp_path)
    assert {k["custody"] for k in kids.values()} == {"RESULT"}, kids
    for s in slots:
        k = kids[s["slot_id"]]
        assert k["request_id"] == s["request_id"] and k["evidence"]["identity_from"] == "content_hashes"


def test_without_the_flag_those_receipts_stay_held(tmp_path):
    _, kids = _classify(tmp_path, on=False)
    assert {(k["custody"], k["reason"]) for k in kids.values()} == {("AMBIGUOUS", "RECEIPT_CONFLICT")}, kids


@pytest.mark.parametrize("name", sorted(MUTATIONS))
def test_each_missing_or_different_proof_keeps_the_slot_held(tmp_path, name):
    slots, kids = _classify(tmp_path, MUTATIONS[name])
    first = kids[slots[0]["slot_id"]]
    assert first["custody"] == "AMBIGUOUS" and "identity_from" not in first["evidence"], first


@pytest.mark.parametrize("over", ["request_id", "prompt_bytes"])
def test_a_handoff_zip_that_does_not_hold_this_request_keeps_the_slot_held(tmp_path, over):
    sid = _named_slots()[0]["slot_id"]
    handoff = {"request_ids": {sid: "another-request"}} if over == "request_id" else {"stated_prompt_sha": {sid: BAD}}
    _, kids = _classify(tmp_path, **handoff)
    assert kids[sid]["custody"] == "AMBIGUOUS", kids[sid]


@pytest.mark.parametrize("on", [True, False])
def test_reclassify_reads_the_flag_from_the_film(tmp_path, on):
    slots = _named_slots()
    req = {"contract": lp.CONTRACT, "kind": "video", "film_id": "f", "wave_id": "w", "batch_id": "b1",
           "account_id": "acct-1", "quality": "360p", "slots": slots}
    film = tmp_path / "film"
    job = film / "jobs" / "b1"
    job.mkdir(parents=True)
    (film / "story_bible.json").write_text(json.dumps({"world_rules": {"lane_stability_v1": on}}), encoding="utf-8")
    (job / lp.REQUEST_NAME).write_text(json.dumps(req), encoding="utf-8")
    d51_batch(job / lp.BATCHES_DIR / "b1", "b1", slots)
    lp.write_json_durable(job / lp.LANE_RESULT_NAME, _old_result(req, reason="RECEIPT_CONFLICT"))
    (job / lp.LEDGER_NAME).write_text(json.dumps({"entries": [{"slot_id": s["slot_id"], "attempts": []}
                                                             for s in slots]}), encoding="utf-8")
    out = lp.reclassify_job(job, now=1_800_000_000)
    assert {v[0] for v in out["after"].values()} == {"RESULT" if on else "AMBIGUOUS"}, out
