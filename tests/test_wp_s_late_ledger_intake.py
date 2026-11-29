"""WP S N4, AFP side: the real Muse late path now settles the job-dir ledger. The late reconcile must still register
the takes and release custody on that ledger, with no new kind of alarm. Fixtures only: no Muse process, no network."""
from __future__ import annotations

import hashlib
import json
import zipfile

from muse_studio.core import lane_producer as lp
from test_s2_lite_intake import intake, states, take_files
from test_late_result_intake import ZIP, _audit_rows
from s2_lite_support import make_world


def _job_ledger(w):
    """The job-dir ledger the engine leaves when its wait ends."""
    entries = [{"slot_id": s["slot_id"], "shot_id": s["shot_id"], "batch_id": w.request["batch_id"],
                "child_key": s["child_key"], "request_id": s["request_id"], "status": "UNCONFIRMED",
                "reason": "SUBMITTED_NO_RESULT", "result_eligible": False, "attempts": []} for s in w.slots]
    lp.write_json_durable(w.job_dir / lp.LEDGER_NAME, {"ttl_min": 60, "entries": entries})


def _late_files(w):
    zpath = w.batch_dir() / ZIP
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("readme.txt", "late result")
    (w.batch_dir() / "integrity_failed.json").write_text(json.dumps({"clips": []}), encoding="utf-8")
    for i in range(len(w.slots)):
        w.write_clip(i, sub="verified_clips")   # where the real engine puts them
        rec = w.write_receipt(i)
        rec.replace(rec.parent / "verified_clips" / rec.name)
    return {"result_zip": ZIP, "result_zip_sha256": hashlib.sha256(zpath.read_bytes()).hexdigest(),
            "chat_url_source": "operator", "recovered_at": "2026-11-29T07:00:00Z", "unpack_verified": True}


def _alarm_codes(out):
    return sorted({str(a.get("code") if isinstance(a, dict) else a).split(":")[0] for a in out.get("alarms") or []})


def _held_world_with_job_ledger(tmp_path, n=2):
    """Like ``_gave_up_world``, but the job-dir ledger is already there at the FIRST intake (the real order), so AFP's
    evidence copy of the job holds the UNCONFIRMED ledger."""
    w = make_world(tmp_path, n=n)
    assert w.check(*range(n))["go"]
    w.write_ledger([w.attempt(i, "PENDING_SEND") for i in range(n)])
    w.write_lane_result([w.lane_child(i, "AMBIGUOUS") for i in range(n)], status="FAILED",
                        reason="SUBMITTED_NO_RESULT", simulate=False)
    _job_ledger(w)
    first = intake(w)
    assert first["state"] == "AMBIGUOUS", first
    return w


def test_late_reconcile_accepts_the_ledger_the_real_late_path_writes(tmp_path):
    n = 2
    w = _held_world_with_job_ledger(tmp_path, n)
    kept = sorted((w.film.parent).rglob(lp.LEDGER_NAME))
    assert kept, "the held intake should have copied the job ledger into AFP evidence"
    kept_bytes = {p: p.read_bytes() for p in kept}
    late = _late_files(w)
    done = lp.reclassify_job(w.job_dir, late_result=late)
    assert done["changed"] and [v[0] for v in done["after"].values()] == ["RESULT"] * n, done["after"]
    entries = json.loads((w.job_dir / lp.LEDGER_NAME).read_text(encoding="utf-8"))["entries"]
    assert [e["status"] for e in entries] == ["RESOLVED"] * n and all(e["late_resolved"] for e in entries)
    out = intake(w, reconcile_late_result=True)
    print("ALARMS", out.get("alarms"))
    assert all(p.read_bytes() == b for p, b in kept_bytes.items())   # AFP never overwrites the earlier evidence
    assert {a["code"] for a in out.get("alarms") or []} <= {"AFP_EVIDENCE_CONFLICT"}, out.get("alarms")
    assert out["ok"] and out["state"] == "REGISTERED", out
    assert {r for _s, r in states(w).values()} == {"RESULT_EXACT_EVIDENCE_LATE"}
    assert len(take_files(w)) == n and len(_audit_rows(w)) == n
    assert all(w.child_row(i)["final"] == 1 and w.child_row(i)["outcome"] != "NOT_SENT" for i in range(n))
    assert w.store.find_job(w.job["job_key"])["broker_settled"] == 1
