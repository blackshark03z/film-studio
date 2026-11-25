"""WP-S1 / gpt1min finding 1: the Muse receipt schema drifted. batch_receipt.json items and the per-slot receipts carry
{file, shot_id, request_id, status, sha256} with no slot_id / output_file (and the per-slot files no batch_id). The
batch items were keyed '' and the whole batch became AMBIGUOUS UNKNOWN_SLOT_IN_RESULT. Fixture = the real shape of
farmer_gpt1min job dbe4532e8bf4 (5 shots, one a `__dp_` gap-fill slot). Fakes only (tmp dirs)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from muse_studio.core import lane_producer as lp

BATCH = "dbe4532e8bf4"
SLOTS = [{"slot_id": s, "shot_id": s, "request_id": f"req-{i}", "child_key": f"{s}_v1_t1"}
         for i, s in enumerate(("SA13", "SA14", "SA14__dp_establish1"))]


def _drifted_batch(tmp: Path, mutate=None, clip_bytes=None) -> Path:
    out = tmp / "batch"
    ex = out / "verified_clips"
    ex.mkdir(parents=True)
    shots = []
    for s in SLOTS:
        data = (clip_bytes or {}).get(s["slot_id"], b"clip-" + s["slot_id"].encode() * 40)
        (ex / f"{s['slot_id']}.mp4").write_bytes(data)
        rec = {"file": f"{s['slot_id']}.mp4", "shot_id": s["shot_id"], "request_id": s["request_id"],
               "status": "success", "sha256": hashlib.sha256(data).hexdigest()}
        (ex / f"{s['slot_id']}_receipt.json").write_text(json.dumps(rec), encoding="utf-8")
        shots.append(dict(rec))
    if mutate:
        mutate(shots)
    (ex / "batch_receipt.json").write_text(json.dumps(
        {"batch_id": BATCH, "total_shots": len(shots), "succeeded": len(shots), "failed": 0, "shots": shots,
         "failed_shots": []}), encoding="utf-8")
    return out


def _states(kids):
    return [(c["custody"], c["reason"]) for c in kids]


def test_drifted_receipt_shape_maps_each_item_to_its_slot(tmp_path):
    kids, problems = lp.classify_children(SLOTS, _drifted_batch(tmp_path), BATCH)
    assert problems == []
    assert _states(kids) == [("RESULT", "RESULT_RECEIVED")] * 3
    # the per-slot receipts have no batch_id: the batch receipt vouches for them (D18), sha256 is still checked
    assert {c["evidence"]["batch_id_from"] for c in kids} == {"batch_receipt"}


def test_legacy_keys_are_unchanged():
    assert lp._batch_item_key({"slot_id": "X", "output_file": "Y.mp4"}, SLOTS) == "X"
    assert lp._batch_item_key({"output_file": "Y.mp4"}, SLOTS) == "Y"
    assert lp._batch_item_key({"slot_id": "X"}, SLOTS) == "X"
    assert lp._batch_item_key({}, SLOTS) == ""


def test_a_nameless_item_needs_a_unique_request_and_shot_match():
    assert lp._batch_item_key({"request_id": "req-1", "shot_id": "SA14"}, SLOTS) == "SA14"
    assert lp._batch_item_key({"request_id": "req-1"}, SLOTS) == "SA14"
    assert lp._batch_item_key({"request_id": "req-1", "shot_id": "SA13"}, SLOTS) == ""   # shot disagrees
    assert lp._batch_item_key({"request_id": "req-9"}, SLOTS) == ""                       # no such request
    twin = SLOTS + [{"slot_id": "SA99", "shot_id": "SA99", "request_id": "req-1"}]
    assert lp._batch_item_key({"request_id": "req-1"}, twin) == ""                        # not unique: never guess
    assert lp._batch_item_key({"request_id": "req-1"}, None) == ""


def test_a_batch_item_naming_another_request_is_a_conflict_not_a_result(tmp_path):
    def swap(shots):
        shots[0]["request_id"] = "req-1"   # file SA13.mp4 but SA14's request
    kids, _ = lp.classify_children(SLOTS, _drifted_batch(tmp_path, swap), BATCH)
    assert _states(kids)[0] == ("AMBIGUOUS", "RECEIPT_CONFLICT")
    assert _states(kids)[1:] == [("RESULT", "RESULT_RECEIVED")] * 2


def test_a_batch_item_with_another_shot_id_or_sha_is_a_conflict(tmp_path):
    def bad(shots):
        shots[1]["shot_id"] = "SA13"
        shots[2]["sha256"] = "0" * 64
    kids, _ = lp.classify_children(SLOTS, _drifted_batch(tmp_path, bad), BATCH)
    assert _states(kids) == [("RESULT", "RESULT_RECEIVED"), ("AMBIGUOUS", "RECEIPT_CONFLICT"),
                             ("AMBIGUOUS", "RECEIPT_CONFLICT")]


def test_a_clip_whose_bytes_differ_from_both_receipts_is_a_sha_mismatch(tmp_path):
    batch = _drifted_batch(tmp_path)
    (batch / "verified_clips" / "SA13.mp4").write_bytes(b"tampered")
    kids, _ = lp.classify_children(SLOTS, batch, BATCH)
    assert _states(kids)[0] == ("AMBIGUOUS", "SHA_MISMATCH")


def test_an_unmatchable_nameless_item_keeps_the_whole_batch_ambiguous(tmp_path):
    def stray(shots):
        shots.append({"shot_id": "SA77", "request_id": "req-77", "status": "success", "sha256": "1" * 64})
    kids, problems = lp.classify_children(SLOTS, _drifted_batch(tmp_path, stray), BATCH)
    assert {r for _c, r in _states(kids)} == {"UNKNOWN_SLOT_IN_RESULT"} and problems


def test_another_batch_id_on_the_batch_receipt_is_still_refused(tmp_path):
    batch = _drifted_batch(tmp_path)
    kids, _ = lp.classify_children(SLOTS, batch, "other_batch")
    assert {r for _c, r in _states(kids)} == {"RECEIPT_CONFLICT"}


def test_reclassify_cites_the_batch_own_result_zip_for_the_late_reconcile(tmp_path):
    from muse_studio.tests.test_lane_reclassify import _job, _result
    job = _job(tmp_path / "a")
    zpath = job / lp.BATCHES_DIR / "b1" / "b1_result.zip"
    zpath.write_bytes(b"own result zip")
    assert lp.reclassify_job(job, now=1_800_000_000)["changed"]
    rec = _result(job)["reclassified"]
    assert rec["result_zip"] == "b1_result.zip" and rec["result_zip_sha256"] == hashlib.sha256(b"own result zip").hexdigest()
    bare = _job(tmp_path / "b")   # no zip on disk: nothing is cited, the late reconcile keeps refusing
    assert lp.reclassify_job(bare, now=1_800_000_000)["changed"]
    assert "result_zip" not in _result(bare)["reclassified"]


def test_reclassify_looks_for_the_result_zip_name_of_its_kind():
    from muse_studio.core import late_result
    for kind in ("stills", "video"):
        assert lp.own_result_zip_name("b1", kind) == late_result.result_zip_name("b1", kind)
    assert lp.own_result_zip_name("b1", "stills") == "b1_kf_result.zip"


def test_a_job_reclassified_before_the_citation_existed_gets_it_on_a_rerun(tmp_path):
    """Interim review R3: the classification is already right, ``reclassified`` has no zip citation, the zip is on
    disk: the rerun adds the citation (the old record is kept as a prev copy); a second rerun changes nothing."""
    from muse_studio.tests.test_lane_reclassify import _job, _result
    job = _job(tmp_path)
    assert lp.reclassify_job(job, now=1_800_000_000)["changed"]          # no zip yet: nothing cited
    rec = _result(job)["reclassified"]
    assert "result_zip" not in rec
    zpath = job / lp.BATCHES_DIR / "b1" / "b1_result.zip"
    zpath.write_bytes(b"own result zip")
    out = lp.reclassify_job(job, now=1_800_000_100)
    assert out["changed"] and out["prev"]
    new = _result(job)["reclassified"]
    assert new["result_zip"] == "b1_result.zip"
    assert new["result_zip_sha256"] == hashlib.sha256(b"own result zip").hexdigest()
    assert new["at"] == rec["at"] and new["from_status"] == rec["from_status"] and new["cited_at"].endswith("Z")
    assert not lp.reclassify_job(job, now=1_800_000_200)["changed"]

