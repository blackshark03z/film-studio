"""WP-S1 / gpt1min finding 1: a lane that DID receive its result zip but misclassified it (receipt schema drift ->
UNKNOWN_SLOT_IN_RESULT) leaves the job AMBIGUOUS / LANE_CUSTODY_AMBIGUOUS. After Muse ``pool_runner reclassify``
(fixed classifier) the lane result carries a ``reclassified`` record citing the batch's own result zip + sha256, and
``intake --reconcile-late-result`` registers the exact RESULTs under the same evidence rules. Fixtures only."""
from __future__ import annotations

import hashlib
import zipfile

from test_late_result_intake import ZIP, _audit_rows, _frozen
from test_s2_lite_intake import intake, states, take_files
from s2_lite_support import make_world


def _misclassified_world(tmp_path, n=2):
    w = make_world(tmp_path, n=n)
    assert w.check(*range(n))["go"]
    w.write_ledger([w.attempt(i, "PENDING_SEND") for i in range(n)])
    zpath = w.batch_dir() / ZIP
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("readme.txt", "own result")
    for i in range(n):
        w.write_clip(i)
        w.write_receipt(i)
    w.write_lane_result([w.lane_child(i, "AMBIGUOUS") for i in range(n)], status="INCOMPLETE",
                        reason="SLOTS_NOT_ALL_RESULT", simulate=False)
    first = intake(w)
    assert first["state"] == "AMBIGUOUS", first
    assert {r for _s, r in states(w).values()} == {"LANE_CUSTODY_AMBIGUOUS"}, states(w)
    return w, zpath


def _reclassified(w, zpath, *, zip_name=ZIP, sha=None, custody=None):
    rec = {"at": "2026-11-25T12:00:00Z", "from_status": "INCOMPLETE"}
    if zip_name:
        rec.update(result_zip=zip_name, result_zip_sha256=sha or hashlib.sha256(zpath.read_bytes()).hexdigest())
    custody = custody or ["RESULT"] * len(w.slots)
    w.write_lane_result([w.lane_child(i, c) for i, c in enumerate(custody)], simulate=False, reclassified=rec)


def test_a_reclassified_result_is_registered_by_the_late_reconcile(tmp_path):
    w, zpath = _misclassified_world(tmp_path)
    _reclassified(w, zpath)
    out = intake(w, reconcile_late_result=True)
    assert out["ok"] and out["state"] == "REGISTERED", out
    assert {s for s, _r in states(w).values()} == {"REGISTERED"}
    assert take_files(w) == ["S1_v1_t1.mp4", "S2_v1_t1.mp4"]
    rows = _audit_rows(w)
    assert len(rows) == 2 and all("source=reclassify" in r[2] for r in rows), rows


def test_a_reclassified_record_without_a_zip_or_with_a_wrong_sha_refuses(tmp_path):
    for kw in ({"zip_name": None}, {"sha": "0" * 64}):
        w, zpath = _misclassified_world(tmp_path / str(len(kw)) / ("a" if "zip_name" in kw else "b"))
        _reclassified(w, zpath, **kw)
        before = _frozen(w)
        out = intake(w, reconcile_late_result=True)
        assert not out["ok"] and out["code"] == "RECONCILE_NOT_APPLICABLE", out
        assert _frozen(w) == before and take_files(w) == []


def test_a_reclassified_result_is_still_all_or_nothing(tmp_path):
    w, zpath = _misclassified_world(tmp_path)
    _reclassified(w, zpath, custody=["RESULT", "AMBIGUOUS"])
    out = intake(w, reconcile_late_result=True)
    assert not out["ok"] and {s for s, _r in states(w).values()} == {"AMBIGUOUS"}, out
    assert take_files(w) == [] and _audit_rows(w) == []
