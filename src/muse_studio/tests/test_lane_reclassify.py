"""Backlog R1 / F4: ``lane reclassify <job_dir>`` recomputes a FINISHED job's lane_result.json offline (no network, no
send, nothing renamed) with the F2 classifier; the old result is kept byte-exact as ``lane_result.prev-<utc>.json``."""
from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from muse_studio import pool_runner
from muse_studio.core import lane_producer as lp
from muse_studio.tests.test_round_a_lane_muse import _index_named_batch, _named_slots


def _tree(root: Path) -> Dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def _old_result(req: dict, *, status: str = "INCOMPLETE", reason: str = "UNKNOWN_SLOT_IN_RESULT",
                marks: Optional[Dict[str, str]] = None, **extra: Any) -> dict:
    """What the pilot-2b lane wrote: every child AMBIGUOUS because the clips were index-named."""
    kids: List[dict] = []
    for s in req["slots"]:
        c = {"slot_id": s["slot_id"], "child_key": s["child_key"], "request_id": s["request_id"],
             "custody": "AMBIGUOUS", "reason": reason, "evidence": {}}
        if marks and s["slot_id"] in marks:
            c[lp.INELIGIBLE_KEY] = marks[s["slot_id"]]
        kids.append(c)
    res = lp.build_result(req=req, status=status, reason="SLOTS_NOT_ALL_RESULT", children=kids,
                          ident={"tag": "studio-rt-test", "commit": "c" * 40, "manifest_sha256": "m" * 64},
                          incarnation_id="inc-1", simulate=False)
    res.update(extra)
    return res


def _job(tmp_path: Path, *, marks: Optional[Dict[str, str]] = None, status: str = "INCOMPLETE",
         only: Optional[List[str]] = None, ledger_marks: Optional[Dict[str, str]] = None, **extra: Any) -> Path:
    """<tmp>/film/jobs/b1 with an index-named batch, a pilot-2b-shaped old result and a job-dir ledger."""
    slots = _named_slots()
    req = {"contract": lp.CONTRACT, "kind": "video", "film_id": "f", "wave_id": "w", "batch_id": "b1",
           "account_id": "acct-1", "quality": "360p", "slots": slots}
    job_dir = tmp_path / "film" / "jobs" / "b1"
    job_dir.mkdir(parents=True)
    (job_dir / lp.REQUEST_NAME).write_text(json.dumps(req), encoding="utf-8")
    built = _index_named_batch(tmp_path / "src", slots, only=only)
    shutil.copytree(built, job_dir / lp.BATCHES_DIR / "b1")
    lp.write_json_durable(job_dir / lp.LANE_RESULT_NAME, _old_result(req, status=status, marks=marks, **extra))
    entries = [{"slot_id": s["slot_id"], "attempts": [], **({lp.INELIGIBLE_KEY: ledger_marks[s["slot_id"]]}
                                                           if ledger_marks and s["slot_id"] in ledger_marks else {})}
               for s in slots]
    (job_dir / lp.LEDGER_NAME).write_text(json.dumps({"entries": entries}), encoding="utf-8")
    return job_dir


def _result(job_dir: Path) -> dict:
    return json.loads((job_dir / lp.LANE_RESULT_NAME).read_text(encoding="utf-8"))


def _prevs(job_dir: Path) -> List[Path]:
    return sorted(job_dir.glob("lane_result.prev-*.json"))


def test_index_named_clips_with_exact_receipts_flip_to_result_and_the_old_result_is_kept(tmp_path):
    job = _job(tmp_path)
    old_bytes = (job / lp.LANE_RESULT_NAME).read_bytes()
    batch_before = _tree(job / lp.BATCHES_DIR)
    ledger_before = (job / lp.LEDGER_NAME).read_bytes()
    out = lp.reclassify_job(job, now=1_800_000_000)
    assert out["changed"] and out["batch_id"] == "b1"
    assert {tuple(v) for v in out["before"].values()} == {("AMBIGUOUS", "UNKNOWN_SLOT_IN_RESULT")}
    assert {v[0] for v in out["after"].values()} == {"RESULT"} and set(out["after"]) == {"S15", "S16", "S20"}
    res = _result(job)
    assert res["status"] == "COMPLETED" and res["reason"] == "ALL_SLOTS_RESULT"
    assert [c["custody"] for c in res["children"]] == ["RESULT"] * 3
    assert [c["evidence"]["mapped_from"] for c in res["children"]] == ["shot_01.mp4", "shot_02.mp4", "shot_03.mp4"]
    assert res["reclassified"]["from_status"] == "INCOMPLETE" and res["reclassified"]["at"].endswith("Z")
    assert res["incarnation_id"] == "inc-1" and res["muse_tag"] == "studio-rt-test"
    prevs = _prevs(job)                                                     # the old result is kept byte-exact
    assert [p.name for p in prevs] == [out["prev"]] and prevs[0].read_bytes() == old_bytes
    assert _tree(job / lp.BATCHES_DIR) == batch_before                      # nothing renamed, moved or deleted
    assert (job / lp.LEDGER_NAME).read_bytes() == ledger_before             # the job-dir ledger is read, never written


def test_a_second_run_is_unchanged_and_writes_nothing(tmp_path):
    job = _job(tmp_path)
    assert lp.reclassify_job(job, now=1_800_000_000)["changed"]
    snap = _tree(job)
    again = lp.reclassify_job(job, now=1_800_000_100)
    assert again["changed"] is False and again["prev"] is None
    assert _tree(job) == snap and len(_prevs(job)) == 1


def test_two_runs_in_the_same_second_never_overwrite_a_previous_copy(tmp_path):
    job = _job(tmp_path)
    first_bytes = (job / lp.LANE_RESULT_NAME).read_bytes()
    lp.reclassify_job(job, now=1_800_000_000)
    # make the next recompute differ again (an index clip is removed) so a second prev-copy is needed
    (job / lp.BATCHES_DIR / "b1" / "verified_clips" / "shot_03.mp4").unlink()
    second_bytes = (job / lp.LANE_RESULT_NAME).read_bytes()
    out = lp.reclassify_job(job, now=1_800_000_000)
    assert out["changed"]
    prevs = _prevs(job)
    assert len(prevs) == 2 and {p.read_bytes() for p in prevs} == {first_bytes, second_bytes}


def test_an_unprovable_clip_keeps_the_batch_ambiguous(tmp_path):
    job = _job(tmp_path)
    rec_path = job / lp.BATCHES_DIR / "b1" / "verified_clips" / "shot_01_receipt.json"
    rec = json.loads(rec_path.read_text(encoding="utf-8"))
    rec["sha256"] = "0" * 64                                                # the receipt no longer matches the clip
    rec_path.write_text(json.dumps(rec), encoding="utf-8")
    out = lp.reclassify_job(job)                                            # the verdict stays fail-closed
    assert {v[0] for v in out["after"].values()} == {"AMBIGUOUS"} and set(out["after"]) == {"S15", "S16", "S20"}
    res = _result(job)
    assert res["status"] == "INCOMPLETE" and [c["custody"] for c in res["children"]] == ["AMBIGUOUS"] * 3
    assert not any("mapped_from" in c["evidence"] for c in res["children"])


def test_marks_from_the_old_result_and_the_job_ledger_survive_and_hold_the_child(tmp_path):
    job = _job(tmp_path, marks={"S15": "DESIGN_CHANGED"}, ledger_marks={"S16": "DESIGN_CHANGED"})
    ledger_before = (job / lp.LEDGER_NAME).read_bytes()
    out = lp.reclassify_job(job)
    assert out["changed"]
    kids = {c["slot_id"]: c for c in _result(job)["children"]}
    for sid in ("S15", "S16"):
        assert kids[sid]["custody"] == "AMBIGUOUS" and kids[sid]["reason"] == "DESIGN_CHANGED"
        assert kids[sid][lp.INELIGIBLE_KEY] == "DESIGN_CHANGED"
        assert kids[sid]["evidence"]["classified_custody"] == "RESULT"      # the evidence is there; the mark still wins
    assert kids["S20"]["custody"] == "RESULT" and lp.INELIGIBLE_KEY not in kids["S20"]
    assert _result(job)["status"] == "INCOMPLETE"
    assert (job / lp.LEDGER_NAME).read_bytes() == ledger_before             # a mark is never cleared here


def test_halt_and_broker_fields_of_the_old_result_are_carried_over(tmp_path):
    job = _job(tmp_path, broker_halt={"code": "X"}, record={"k": 1}, stage="DONE")
    lp.reclassify_job(job)
    res = _result(job)
    assert res["broker_halt"] == {"code": "X"} and res["record"] == {"k": 1} and res["stage"] == "DONE"


@pytest.mark.parametrize("status,extra", [("HALTED", {}), ("REFUSED", {}), ("INCOMPLETE", {"halted": {"code": "H"}})])
def test_a_job_that_did_not_finish_normally_is_refused_and_nothing_changes(tmp_path, status, extra):
    job = _job(tmp_path, status=status, **extra)
    snap = _tree(job)
    with pytest.raises(lp.LaneRefusal) as ei:
        lp.reclassify_job(job)
    assert ei.value.code == "RECLASSIFY_NOT_APPLICABLE" and _tree(job) == snap


def test_missing_inputs_are_refused_with_their_own_code(tmp_path):
    cases = [("RECLASSIFY_NO_RESULT", lambda j: (j / lp.LANE_RESULT_NAME).unlink()),
             ("RECLASSIFY_NO_BATCH_DIR", lambda j: shutil.rmtree(j / lp.BATCHES_DIR / "b1")),
             ("RECLASSIFY_NO_LEDGER", lambda j: (j / lp.LEDGER_NAME).unlink())]
    for i, (code, breaker) in enumerate(cases):
        job = _job(tmp_path / f"c{i}")
        breaker(job)
        with pytest.raises(lp.LaneRefusal) as ei:
            lp.reclassify_job(job)
        assert ei.value.code == code, (code, ei.value.code)
        assert _prevs(job) == []


def test_a_result_of_another_batch_is_refused(tmp_path):
    job = _job(tmp_path)
    res = _result(job)
    res["batch_id"] = "other"
    (job / lp.LANE_RESULT_NAME).write_text(json.dumps(res), encoding="utf-8")
    with pytest.raises(lp.LaneRefusal) as ei:
        lp.reclassify_job(job)
    assert ei.value.code == "RECLASSIFY_BATCH_MISMATCH" and _prevs(job) == []


def test_an_unusable_request_is_refused(tmp_path):
    job = _job(tmp_path)
    (job / lp.REQUEST_NAME).write_text(json.dumps({"batch_id": "b1", "slots": [{"slot_id": "S15"}]}), encoding="utf-8")
    with pytest.raises(lp.LaneRefusal) as ei:
        lp.reclassify_job(job)
    assert ei.value.code == "RECLASSIFY_REQUEST_INVALID"


def test_a_held_batch_lock_refuses_the_reclassify(tmp_path):
    job = _job(tmp_path)
    film = job.parent.parent
    snap = _tree(job)
    with lp.BatchLock(film, "b1"):
        with pytest.raises(lp.LaneRefusal) as ei:
            lp.reclassify_job(job)
    assert ei.value.code == "RECLASSIFY_BATCH_LOCKED" and _tree(job) == snap


def test_the_cli_subcommand_runs_it_and_reports_json(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(pool_runner._runtime_bootstrap, "recheck_import_origins", lambda: None)
    job = _job(tmp_path)
    assert pool_runner.main(["reclassify", str(job)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "RECLASSIFIED" and out["changed"] and out["prev"].startswith("lane_result.prev-")
    assert pool_runner.main(["reclassify", str(job)]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "UNCHANGED"
    (job / lp.LANE_RESULT_NAME).unlink()
    assert pool_runner.main(["reclassify", str(job)]) == 1
    refused = json.loads(capsys.readouterr().out)
    assert refused["status"] == "REFUSED" and refused["code"] == "RECLASSIFY_NO_RESULT"


def test_exit_code_for_maps_a_provider_quota_out_to_8_and_keeps_halts_at_4():
    assert lp.EXIT_QUOTA_OUT == 8
    assert lp.exit_code_for({"status": "FAILED", "reason": "QUOTAEXCEEDEDEXCEPTION"}) == lp.EXIT_QUOTA_OUT
    assert lp.exit_code_for({"status": "FAILED", "reason": "OTHER"}) == lp.EXIT_INCOMPLETE
    assert lp.exit_code_for({"status": "HALTED", "reason": "QUOTAEXCEEDEDEXCEPTION"}) == lp.EXIT_HALTED
    assert lp.exit_code_for({"status": "HALT_PUBLICATION_PENDING"}) == lp.EXIT_HALTED
    assert lp.exit_code_for({"status": "COMPLETED"}) == lp.EXIT_OK


def test_muse_quota_out_text_is_a_quota_marker_but_an_outage_never_is():
    from muse_studio.core.headless_muse_client import HeadlessMuseClient as C
    # the real quota-out of 2026-11-24 12:53 (HTTP 429 / QuotaExceededException, rolling 24 h limit)
    assert C.is_quota_out_text("HTTP 429 QuotaExceededException: account video limit for the last 24 hours reached, "
                               "daily budget exhausted")
    assert C.is_quota_out_text("Account video limit for the last 24 hours reached")
    assert C.is_quota_out_text("you are out of usage")   # the older wording still counts
    # a Muse outage is not a quota-out, even when the page also carries a limit-looking word
    assert not C.is_quota_out_text("upstream_unavailable")
    assert not C.is_quota_out_text("Generation did not complete, please try again")
    assert not C.is_quota_out_text("upstream_unavailable: HTTP 503; rate limit reached, daily limit")
    assert not C.is_quota_out_text("HTTP 502 bad gateway") and not C.is_quota_out_text("")
