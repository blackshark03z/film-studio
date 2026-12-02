"""WP ship2-readiness W8, intake side: it proves a content-hash identity again from the files, whatever the lane result
claims. Fixtures only: no Muse process, no network."""
from __future__ import annotations

import hashlib
import json
import zipfile

import pytest

from muse_studio.core import lane_producer as lp
from muse_studio.tests.test_ship2_receipt_identity import MUTATIONS, d51_batch
from s2_lite_support import make_world
from test_s2_lite_intake import intake, states, take_files
from test_ship2_not_delivered import _flag


def _world(tmp_path, *, flag=True, mutate=None, custody="RESULT", status="COMPLETED", reason="", **extra):
    w = make_world(tmp_path, n=2, slot_ids=["S1", "S2"])
    _flag(w.muse, flag)
    assert w.check(0, 1)["go"]
    w.write_ledger([w.attempt(i, "PENDING_SEND") for i in range(2)])
    d51_batch(w.batch_dir(), w.request["batch_id"], w.request["slots"], mutate)
    w.write_lane_result([w.lane_child(i, custody, reason=reason) for i in range(2)], status=status, simulate=False,
                        **extra)
    return w


def test_intake_registers_clips_identified_by_content_hashes(tmp_path):
    w = _world(tmp_path)
    out = intake(w)
    assert out["state"] == "REGISTERED", (out, states(w))
    assert len(take_files(w)) == 2
    rows = w.store.children(w.job["job_key"])
    assert {json.loads(r["evidence"])["identity_from"] for r in rows} == {"content_hashes"}


def test_intake_without_the_flag_holds_them(tmp_path):
    w = _world(tmp_path, flag=False)
    out = intake(w)
    assert out["state"] == "AMBIGUOUS" and take_files(w) == [], (out, states(w))
    assert {s for s, _r in states(w).values()} == {"AMBIGUOUS"}, states(w)


@pytest.mark.parametrize("name", sorted(MUTATIONS))
def test_intake_holds_a_slot_whose_proof_is_missing_or_different(tmp_path, name):
    b = {}

    def mutate(own, row, whole, batch_dir):
        MUTATIONS[name](own, row, whole, batch_dir)
        b["done"] = True

    w = _world(tmp_path, mutate=mutate)
    intake(w)
    sid = w.slots[0]["slot_id"]
    assert b["done"] and states(w)[sid][0] == "AMBIGUOUS", states(w)
    assert not any(name_.startswith("S1_") for name_ in take_files(w))


def test_a_held_job_is_recovered_after_the_producer_reclassifies_it(tmp_path):
    """The f142d75e2d0a path: held after a late result, reclassified with the rule on, then the late reconcile."""
    zname = "batch_result.zip"
    w = _world(tmp_path, custody="AMBIGUOUS", status="INCOMPLETE", reason="RECEIPT_CONFLICT")
    zpath = w.batch_dir() / zname
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("readme.txt", "late result")
    late = {"result_zip": zname, "result_zip_sha256": hashlib.sha256(zpath.read_bytes()).hexdigest(),
            "chat_url_source": "operator", "unpack_verified": False}
    w.write_lane_result([w.lane_child(i, "AMBIGUOUS", reason="RECEIPT_CONFLICT") for i in range(2)],
                        status="INCOMPLETE", reason="SLOTS_NOT_ALL_RESULT", simulate=False, late_result=late)
    assert intake(w)["state"] == "AMBIGUOUS"
    kids, _ = lp.classify_children(w.request["slots"], w.batch_dir(), w.request["batch_id"],
                                   content_identity=lp.lane_stability_on(w.muse))
    assert {k["custody"] for k in kids} == {"RESULT"}, kids
    w.write_lane_result(kids, status="COMPLETED", reason="ALL_SLOTS_RESULT", simulate=False, late_result=late)
    out = intake(w, reconcile_late_result=True)
    assert out["state"] == "REGISTERED", (out, states(w))
    assert len(take_files(w)) == 2
