"""WP S N4: a take recovered after the lane gave up waiting must reach qc-audit.

The late path (``late_result.recover_job`` -> ``lp.reclassify_job(late_result=...)``) used to rewrite only
``lane_result.json``. The job-dir ledger kept the shot UNCONFIRMED, so ``cli._lane_custody_block`` refused the take
(LANE_CUSTODY_AMBIGUOUS) although the result had been received and classified. Fakes only: no provider, no browser."""
import asyncio
import json
import shutil
from pathlib import Path

import pytest

import muse_studio.cli as cli
from muse_studio.core import lane_producer as lp
from muse_studio.core import late_result as LR
from muse_studio.core.autoprod_orchestrator import _render_fingerprint
from muse_studio.core.headless_muse_client import write_dispatch_receipt
from muse_studio.tests.test_lane_reclassify import _old_result, _result
from muse_studio.tests.test_late_result_recovery import CHAT, FakeClient
from muse_studio.tests.test_parallel_pool_nx6 import _seed_manifest_project
from muse_studio.tests.test_qc_audit_incremental import _counting_eval
from muse_studio.tests.test_review6_fixes import BIG, _audit, _shots
from muse_studio.tests.test_round_a_lane_muse import _mini_batch

BID = "7b84c9d5ec3b"
NOW = 1_800_000_000


def _entry(sid: str, **over) -> dict:
    """What the engine leaves behind when the wait window ends: sent, no result, blocking."""
    e = {"slot_id": sid, "shot_id": sid, "batch_id": BID, "status": "UNCONFIRMED", "reason": "SUBMITTED_NO_RESULT",
         "result_eligible": False, "submitted_epoch": NOW - 600, "attempts": []}
    e.update(over)
    return e


def _world(tmp_path: Path, *, num_shots: int = 2, entries=None):
    """<tmp>/film (manifest project) with the job ``jobs/<bid>`` that gave up waiting and the published copy of its
    batch under ``BATCHES_V2/<bid>`` (what qc-audit scans)."""
    film = _seed_manifest_project(tmp_path / "film", num_shots=num_shots)
    shots = _shots(film)
    sids = list(shots)
    slots = [{"slot_id": s, "child_key": f"ck{s}", "shot_id": s, "request_id": f"rid-{s}"} for s in sids]
    req = {"contract": lp.CONTRACT, "kind": "video", "film_id": "f", "wave_id": "w", "batch_id": BID,
           "account_id": "acct-1", "quality": "360p", "slots": slots}
    job = film / "jobs" / BID
    job.mkdir(parents=True)
    (job / lp.REQUEST_NAME).write_text(json.dumps(req), encoding="utf-8")
    clips = {s: f"T{i}".encode() + b"\x00" * BIG for i, s in enumerate(sids)}
    batch = _mini_batch(tmp_path / "src", slots, batch_id=BID, clips=clips)
    shutil.copytree(batch, job / lp.BATCHES_DIR / BID)
    published = film / "BATCHES_V2" / BID
    shutil.copytree(batch, published)
    (published / "render_fingerprints.json").write_text(json.dumps(
        {"batch_id": BID, "shots": {s: _render_fingerprint(shots[s], False) for s in sids}}), encoding="utf-8")
    res = _old_result(req, status="FAILED")
    res["reason"] = "SUBMITTED_NO_RESULT"
    lp.write_json_durable(job / lp.LANE_RESULT_NAME, res)
    rows = entries(sids) if entries else [_entry(s) for s in sids]
    lp.write_json_durable(job / lp.LEDGER_NAME, {"ttl_min": 60, "entries": rows})
    write_dispatch_receipt(job / lp.BATCHES_DIR / BID, {
        "account_id": "acct-1", "batch_zip": f"{BID}.zip", "expected_result_zip": f"{BID}_result.zip",
        "submitted_at": "2026-11-29T00:00:00Z", "chat_url": CHAT})
    return film, job, sids


@pytest.fixture(autouse=True)
def _no_unpack(monkeypatch):
    monkeypatch.setattr(LR, "_unpack", lambda *a, **k: {"verified": True})


def _recover(job: Path) -> dict:
    return asyncio.run(LR.recover_job(job, FakeClient(), now=NOW))


def _ledger(job: Path) -> list:
    return json.loads((job / lp.LEDGER_NAME).read_text(encoding="utf-8"))["entries"]


def _clip(film: Path, sid: str) -> Path:
    return film / "BATCHES_V2" / BID / "verified_clips" / f"{sid}.mp4"


def _prev_ledgers(job: Path) -> list:
    return sorted(job.glob("unconfirmed_submissions.prev-*.json"))


def test_a_late_recovered_take_is_accepted_by_qc_audit(tmp_path, monkeypatch, capsys):
    film, job, sids = _world(tmp_path)
    _counting_eval(monkeypatch, {"T0": 90.0, "T1": 80.0})
    assert _recover(job)["status"] == "RECOVERED"
    for s in sids:
        assert cli._lane_custody_block(film, _clip(film, s), s) is None
    assert cli.main(["qc-audit", str(film)]) == 0
    capsys.readouterr()
    audit = _audit(film)
    assert sorted(audit["passed_clips"]) == sorted(sids), audit["failed_or_missing"]
    assert _result(job)["submitted_unconfirmed_shot_ids"] == []


def test_the_ledger_flip_carries_its_evidence_and_keeps_the_old_ledger(tmp_path):
    film, job, sids = _world(tmp_path)
    before = (job / lp.LEDGER_NAME).read_bytes()
    _recover(job)
    prevs = _prev_ledgers(job)
    assert len(prevs) == 1 and prevs[0].read_bytes() == before
    res = _result(job)
    kids = {c["slot_id"]: c for c in res["children"]}
    for e in _ledger(job):
        assert (e["status"], e["reason"], e["result_eligible"]) == ("RESOLVED", "RESULT_RECEIVED", True)
        assert e["resolved_at"] and e["submitted_epoch"] == NOW - 600   # the send trace is not erased
        rec = e["late_resolved"]
        assert (rec["from_status"], rec["from_reason"]) == ("UNCONFIRMED", "SUBMITTED_NO_RESULT")
        assert rec["batch_id"] == BID and rec["result_zip"] == f"{BID}_result.zip"
        assert rec["result_zip_sha256"] == res["late_result"]["result_zip_sha256"] and len(rec["result_zip_sha256"]) == 64
        assert rec["clip_sha256"] == kids[e["slot_id"]]["evidence"]["sha256"] and rec["prev_ledger"] == prevs[0].name
        assert rec["recovered_at"] == res["late_result"]["recovered_at"]
    assert [x["status"] for x in res["unconfirmed_submissions"]] == ["RESOLVED"] * len(sids)


def test_a_marked_entry_and_an_unproven_sibling_stay_unconfirmed(tmp_path):
    def rows(s):
        return [_entry(s[0]), _entry(s[1], **{lp.INELIGIBLE_KEY: "DESIGN_CHANGED"}), _entry(s[2])]

    film, job, sids = _world(tmp_path, num_shots=3, entries=rows)
    (job / lp.BATCHES_DIR / BID / "verified_clips" / f"{sids[2]}.mp4").unlink()   # no clip: custody is not RESULT
    _recover(job)
    got = {e["slot_id"]: e for e in _ledger(job)}
    assert got[sids[0]]["status"] == "RESOLVED"
    for s in sids[1:]:
        assert got[s]["status"] == "UNCONFIRMED" and "late_resolved" not in got[s]
        assert cli._lane_custody_block(film, _clip(film, s), s) is not None


def test_an_entry_of_another_batch_is_never_touched(tmp_path):
    def rows(s):
        return [_entry(s[0]), _entry(s[1]), _entry(s[0], batch_id="OTHER_BATCH"), _entry(s[1], batch_id=None)]

    film, job, sids = _world(tmp_path, entries=rows)
    before = _ledger(job)
    _recover(job)
    after = _ledger(job)
    assert [e["status"] for e in after] == ["RESOLVED", "RESOLVED", "UNCONFIRMED", "UNCONFIRMED"]
    assert after[2:] == before[2:]
    # an entry that this batch cannot vouch for keeps the take blocked
    assert "UNCONFIRMED" in cli._lane_custody_block(film, _clip(film, sids[0]), sids[0])


def test_a_crash_between_the_two_writes_stays_blocked_and_recovery_can_run_again(tmp_path, monkeypatch):
    film, job, sids = _world(tmp_path)
    real = lp.write_json_durable

    def crash_on_result(path, payload):
        if Path(path).name == lp.LANE_RESULT_NAME:
            raise OSError("disk gone")
        return real(path, payload)

    monkeypatch.setattr(lp, "write_json_durable", crash_on_result)
    with pytest.raises(OSError):
        _recover(job)
    assert _result(job)["reason"] == "SUBMITTED_NO_RESULT"
    for s in sids:
        assert cli._lane_custody_block(film, _clip(film, s), s) is not None   # the old children still block
    resolved = _ledger(job)
    monkeypatch.setattr(lp, "write_json_durable", real)
    assert _recover(job)["status"] == "RECOVERED"
    assert _ledger(job) == resolved and len(_prev_ledgers(job)) == 1   # not resolved or backed up twice
    assert [x["status"] for x in _result(job)["unconfirmed_submissions"]] == ["RESOLVED"] * len(sids)
    for s in sids:
        assert cli._lane_custody_block(film, _clip(film, s), s) is None
