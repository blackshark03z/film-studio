"""WP ship2-readiness W3 (D36): an exact RESULT of a shot re-designed after the send closes INELIGIBLE_SPENT (superseded:
paid, kept on disk, never registered) so the new shot version is not blocked. The plain intake does it behind
``lane_stability_v1`` (flag off: held as before, ``test_s2_lite_intake``); a job already held closes by the command."""
from __future__ import annotations

import json
import sqlite3

import pytest

from film_pipeline.agentic import lane_autopilot as AP
from film_pipeline.agentic import lane_intake as LI
from test_s2_lite_intake import _finished_lane, attempt_of, intake, states, take_files
from test_ship2_not_delivered import _flag

HELD = "SLOT_INELIGIBLE_DESIGN_CHANGED"
SPENT = ("INELIGIBLE_SPENT", "INELIGIBLE_SPENT_DESIGN_CHANGED")


def _audit(w):
    with sqlite3.connect(w.broker.db_path) as conn:
        return conn.execute("SELECT child_key FROM child_audit WHERE lease_key = ? AND action = "
                            "'RECONCILE_INELIGIBLE_SPENT' ORDER BY child_key", (w.lease_key,)).fetchall()


def _assert_superseded(w, i):
    a = attempt_of(w, i)
    assert (a["status"], a["reason"]) == ("RESOLVED", "INELIGIBLE_SPENT") and a["reason"] in AP.PAID_RESOLVED
    assert "superseded" in a["history"][-1]["note"]
    row = w.child_row(i)
    assert row["final"] == 1 and row["spent"] > 0                    # a real render: it still counts


def _frozen(w):
    return (w.store.find_job(w.job["job_key"])["state"], states(w), (w.muse / "film_send_ledger.json").read_bytes(),
            [w.child_row(i) for i in range(len(w.slots))], take_files(w), _audit(w))


def test_the_first_intake_supersedes_only_the_redesigned_shot(tmp_path):
    w = _finished_lane(tmp_path)
    _flag(w.muse)
    w.redesign(0)
    out = intake(w)
    assert states(w) == {"shot_01": SPENT, "shot_02": ("REGISTERED", "RESULT_EXACT_EVIDENCE")}, out
    assert len(take_files(w)) == 1
    _assert_superseded(w, 0)
    assert len(_audit(w)) == 1 and w.store.find_job(w.job["job_key"])["broker_settled"] == 1
    assert any((w.muse / "BATCHES_V2" / w.request["batch_id"]).rglob("*.mp4"))   # the result is kept


def test_a_removed_shot_and_an_inexact_result_stay_held(tmp_path):
    w = _finished_lane(tmp_path)
    _flag(w.muse)
    w.remove_shot(0)
    intake(w)
    assert states(w)["shot_01"] == ("AMBIGUOUS", "SLOT_INELIGIBLE_SHOT_REMOVED")

    w = _finished_lane(tmp_path / "b", n=1)
    _flag(w.muse)
    w.redesign(0)
    for clip in w.batch_dir().rglob("*.mp4"):
        clip.write_bytes(clip.read_bytes() + b"changed")
    intake(w)
    assert states(w)["shot_01"] == ("AMBIGUOUS", "INTEGRITY_FAILED")
    assert w.child_row(0)["final"] == 0 and attempt_of(w, 0)["status"] != "RESOLVED"


def _held(tmp_path, n=2):
    """Held by an intake that did not supersede (the flag was off), as ship1e left job D36."""
    w = _finished_lane(tmp_path, n=n)
    path = w.job_dir / "lane_result.json"   # a real lane says so; the command refuses an unproven run
    path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), "simulate": False}), encoding="utf-8")
    for i in range(n):
        w.redesign(i)
    intake(w)
    assert {s for s in states(w).values()} == {("AMBIGUOUS", HELD)}, states(w)
    return w


def test_the_command_closes_a_job_held_for_a_design_change(tmp_path):
    w = _held(tmp_path)
    before = _frozen(w)
    plan = intake(w, reconcile_not_delivered=True, dry_run=True)
    assert plan["code"] == "DRY_RUN" and len(plan["plan"]) == 2, plan
    assert _frozen(w) == before
    out = intake(w, reconcile_not_delivered=True)
    assert out["ok"], out
    assert set(states(w).values()) == {SPENT}, states(w)
    assert w.store.find_job(w.job["job_key"])["state"] == "FAILED" and not take_files(w)
    for i in range(2):
        _assert_superseded(w, i)
    assert len(_audit(w)) == 2


def test_the_command_refuses_a_result_that_is_not_exact(tmp_path):
    w = _held(tmp_path)
    next(iter(w.batch_dir().rglob("*.mp4"))).unlink()
    before = _frozen(w)
    out = intake(w, reconcile_not_delivered=True)
    assert out["code"] == "RECONCILE_REFUSED", out
    assert _frozen(w) == before


def test_the_command_leaves_a_job_with_a_decided_sibling_alone(tmp_path):
    w = _finished_lane(tmp_path)
    w.redesign(0)
    intake(w)
    before = _frozen(w)
    out = intake(w, reconcile_not_delivered=True)
    assert out["code"] == "RECONCILE_NOT_APPLICABLE", out
    assert _frozen(w) == before


@pytest.mark.parametrize("flag", [False, True])
def test_the_autopilot_counts_a_superseded_render(tmp_path, flag):
    w = _finished_lane(tmp_path, n=1)
    _flag(w.muse, flag)
    w.redesign(0)
    intake(w)
    from types import SimpleNamespace
    ctx = SimpleNamespace(_job_children=None, cfg={"jobs_db": str(w.tmp / "jobs.sqlite3")})
    assert AP.Ctx._uncounted_shots(ctx, w.job["job_dir"]) == {}
    assert states(w)["shot_01"] == (SPENT if flag else ("AMBIGUOUS", HELD))
    assert LI.SUPERSEDED_HELD_REASON == HELD
