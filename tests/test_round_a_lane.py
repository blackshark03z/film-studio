"""Round B step A4 (cross-package): the Muse lane producer against AFP's REAL film ledger and REAL ``lane record-attempt`` CLI.

The Muse lane runs as a real subprocess (`--simulate`, scratch film under tmp_path, zero sends); the film ledger it
leaves behind is read and judged by AFP's own `lane_ledger` module, and a second attempt is made through the real
`python -m film_pipeline.cli lane record-attempt`. Muse-only cases live in src/muse_studio/tests/test_round_a_lane_muse.py.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from film_pipeline.agentic import lane_intake as LI
from film_pipeline.agentic import lane_ledger as LL
from film_pipeline.production import halt as H
from s2_lite_support import FILM_ID, make_world
from test_s2_lite_intake import FakeMuse, attempt_of, intake, states
from muse_studio.tests.test_round_a_lane_muse import (  # noqa: F401  (fixtures are re-exported on purpose)
    ACCOUNT, TOKEN, Env, _wait_for, env, halted_lane, make_request, result_of)

SRC = Path(__file__).resolve().parents[1] / "src"


def _afp_record(payload: dict) -> tuple[int, dict]:
    p = subprocess.run([sys.executable, "-B", "-m", "film_pipeline.cli", "lane", "record-attempt"],
                       input=json.dumps(payload), capture_output=True, text=True, encoding="utf-8",
                       env=dict(os.environ, PYTHONPATH=str(SRC), PYTHONIOENCODING="utf-8"), timeout=60)
    return p.returncode, json.loads(p.stdout)


def _payload(env: Env, req: dict) -> dict:
    from muse_studio.core import lane_producer as lp
    return lp.attempt_payload(req, env.film)


def test_a_lane_attempts_are_afp_blocking(env: Env) -> None:
    """After a clean lane run the film ledger holds one PENDING_SEND attempt per slot, with the contract identity
    (take_index as sent, request_id), and AFP's own reader classifies them as blocking."""
    req = make_request(env.film)
    run = env.lane(req)
    assert run.code == 0, run.out + run.err
    ledger = LL.read_ledger(env.film)
    rows = [a for e in ledger["entries"] for a in e["attempts"]]
    assert sorted(a["slot_id"] for a in rows) == sorted(s["slot_id"] for s in req["slots"])
    assert all(a["status"] in LL.BLOCKING_STATUSES and a["batch_id"] == req["batch_id"] for a in rows)
    for s in req["slots"]:
        (a,) = LL.attempts_of_batch(ledger, req["batch_id"], s["slot_id"])
        assert (a["request_id"], a["take_index"], a["shot_version"]) == (s["request_id"], s["take_index"], s["shot_version"])
        assert a["child_key"] == s["child_key"] and a["account_id"] == ACCOUNT


def test_a_ledger_blocks_after_kill(env: Env) -> None:
    """kill -9 mid-send: AFP's real record-attempt CLI then refuses the same take identity from another wave, and the
    Muse lane refuses it too. Neither sends."""
    a = make_request(env.film, batch_id="aaaa11112222", wave="w1")
    p = env.start(env.argv(a, env.request_file(a)), stdin=json.dumps({"lease_token": TOKEN}) + "\n", patches="sleep")
    try:
        _wait_for(Path(env.marker + ".sending"))
    finally:
        p.kill()
        p.communicate()
    # the killed lane left PENDING_SEND (no `update-attempt` verb): still blocking, one per slot, nothing settled
    rows = [r for e in LL.read_ledger(env.film)["entries"] for r in e["attempts"]]
    assert rows and {r["status"] for r in rows} == {"PENDING_SEND"} and "PENDING_SEND" in LL.BLOCKING_STATUSES
    b = make_request(env.film, batch_id="bbbb33334444", wave="w2")
    code, out = _afp_record(_payload(env, b))
    assert code != 0 and out["code"] in ("BLOCKED_BY_FILM_LEDGER", "TAKE_IDENTITY_EXISTS"), out
    run = env.lane(b, patches="count_sends")
    assert run.code == 1 and run.json["children"] and not Path(env.marker + ".sent").exists()


def test_a_record_before_enter_order(env: Env) -> None:
    """The film-ledger attempt is durable before the send starts: at the moment the send hangs, AFP's reader already
    shows PENDING_SEND for every slot (the record preceded Enter)."""
    req = make_request(env.film)
    p = env.start(env.argv(req, env.request_file(req)), stdin=json.dumps({"lease_token": TOKEN}) + "\n", patches="sleep")
    try:
        _wait_for(Path(env.marker + ".sending"))
        rows = [a for e in LL.read_ledger(env.film)["entries"] for a in e["attempts"]]
        assert [a["status"] for a in rows] == ["PENDING_SEND"] * len(req["slots"])
    finally:
        p.kill()
        p.communicate()


def test_a_lane_result_children_cross(env: Env) -> None:
    """lane_result.json children carry exactly the request's child_keys and request_ids (what AFP intake matches on)."""
    req = make_request(env.film)
    assert env.lane(req).code == 0
    res = result_of(env, req)
    assert [(c["slot_id"], c["child_key"], c["request_id"]) for c in res["children"]] == [
        (s["slot_id"], s["child_key"], s["request_id"]) for s in req["slots"]]


# ---- A4: the record the lane writes must be one intake can accept ---------------------------------------------------
def _record_world(w) -> dict:
    """Record every slot of the world's request through the REAL ``lane_ledger.record_attempts`` (what ``lane
    record-attempt`` runs), the way the lane does before Enter."""
    (w.muse / LL.FILM_DIR_MARKER).write_text(json.dumps({"film_id": FILM_ID}), encoding="utf-8")
    slots = [{k: s[k] for k in ("slot_id", "child_key", "shot_id", "shot_version", "take_index", "input_digest",
                                "request_id")} | {"rebind_of": None} for s in w.slots]
    out = LL.record_attempts({"muse_film": str(w.muse), "film_id": FILM_ID, "wave_id": w.request["wave_id"],
                              "batch_id": w.request["batch_id"], "account_id": w.request["account_id"], "slots": slots})
    assert out["ok"], out
    return out


def test_a_recorded_attempt_is_result_eligible(tmp_path: Path) -> None:
    """The A4 blocker: a fresh record is PENDING_SEND and result_eligible TRUE (false is reserved for a design change)."""
    w = make_world(tmp_path, n=1)
    _record_world(w)
    (a,) = [a for e in w.read_ledger()["entries"] for a in e["attempts"]]
    assert (a["status"], a["result_eligible"], a["fenced"]) == ("PENDING_SEND", True, False)


def test_a_record_then_result_is_accepted_and_settles_the_attempt(tmp_path: Path) -> None:
    """End to end on AFP's side: record-attempt -> broker check -> lane RESULT (clip + receipt + lane_result.json) ->
    intake REGISTERS the take and settles the recorded attempt RESOLVED / RESULT_RECEIVED (no `update-attempt` verb: the
    attempt stays PENDING_SEND for the whole lane run and only intake settles it)."""
    w = make_world(tmp_path, n=2)
    _record_world(w)
    assert w.check(0, 1)["go"]
    for i in (0, 1):
        w.write_clip(i)
        w.write_receipt(i)
    assert {a["status"] for e in w.read_ledger()["entries"] for a in e["attempts"]} == {"PENDING_SEND"}
    w.write_lane_result([w.lane_child(0), w.lane_child(1)])
    out = intake(w, muse_runner=FakeMuse(w))
    assert out["ok"] and out["state"] == "REGISTERED" and not out["attention"], out
    assert states(w) == {"shot_01": ("REGISTERED", "RESULT_EXACT_EVIDENCE"),
                         "shot_02": ("REGISTERED", "RESULT_EXACT_EVIDENCE")}
    for i in (0, 1):
        a = attempt_of(w, i)
        assert (a["status"], a["reason"], a["result_eligible"]) == ("RESOLVED", "RESULT_RECEIVED", True)


def test_a_recorded_never_sent_attempt_settles_from_broker_not_sent(tmp_path: Path) -> None:
    """A recorded-but-never-sent attempt (the lane died or refused after record-attempt, before Enter): the broker commits
    NOT_SENT, the lane child claims NOT_SENT_PROVEN, and intake settles the REAL recorded attempt RESOLVED / NOT_SENT and
    fences it. The lane wrote nothing to the film ledger after the record (no `update-attempt` verb)."""
    w = make_world(tmp_path, n=1)
    _record_world(w)
    assert w.settle_not_sent(0)["ok"]                 # never passed the pre-Enter check
    assert attempt_of(w, 0)["status"] == "PENDING_SEND"
    w.write_lane_result([w.lane_child(0, "NOT_SENT_PROVEN")])
    out = intake(w)
    assert out["state"] == "NOT_SENT" and states(w)["shot_01"] == ("NOT_SENT", "BROKER_COMMITTED_NOT_SENT")
    a = attempt_of(w, 0)
    assert (a["status"], a["reason"], a["fenced"]) == ("RESOLVED", "NOT_SENT", True)


def test_a_ineligible_attempt_makes_the_result_ambiguous(tmp_path: Path) -> None:
    """Negative case: the same recorded attempt with result_eligible false (the A5 design-change mark) is AMBIGUOUS and
    nothing is registered or settled."""
    w = make_world(tmp_path, n=1)
    _record_world(w)
    assert w.check(0)["go"]
    w.write_clip(0)
    w.write_receipt(0)
    ledger = w.read_ledger()
    ledger["entries"][0]["attempts"][0]["result_eligible"] = False
    (w.muse / LL.LEDGER_NAME).write_text(json.dumps(ledger), encoding="utf-8")
    w.write_lane_result([w.lane_child(0)])
    out = intake(w, muse_runner=FakeMuse(w))
    assert out["state"] == "AMBIGUOUS", out
    assert states(w)["shot_01"] == ("AMBIGUOUS", "LEDGER_ATTEMPT_FENCED_OR_INELIGIBLE")
    a = attempt_of(w, 0)
    assert (a["status"], a["result_eligible"]) == ("PENDING_SEND", False)
    assert not (w.film / "takes").exists() or not list((w.film / "takes").glob("*.mp4"))


# ---- A5.3: a REAL halted lane_result is what intake alarms on --------------------------------------------------------
@pytest.mark.parametrize("name", ["HALT_PUBLICATION_PENDING", "HALT_PENDING_UNWRITTEN"])
def test_a_real_halted_lane_result_raises_the_intake_alarm(env: Env, tmp_path: Path, monkeypatch, name: str) -> None:
    """The lane's own lane_result (not a hand-written one) for a halt that could not be published: intake sets the AFP
    halt even without the exit code, and raises ALARM MUSE_<name>."""
    _req, run, real = halted_lane(env, monkeypatch, name)
    assert run.code == 4 and real["halt_publication"] == name, run.out + run.err
    w = make_world(tmp_path / "world", n=1)
    w.clean_run()
    w.write_lane_result([w.lane_child(0, "NOT_SENT_PROVEN")], status=real["status"],
                        halt_publication=real["halt_publication"], broker_halt=real["broker_halt"])
    out = LI.intake_job(w.job["job_key"], store=w.store, broker_db=w.broker.db_path, run_muse_steps=False,
                        lane_stopper=lambda reason: {"matched": [], "killed": [], "failed": [], "error": ""})   # B7a: never a real stop-all
    assert out["post"].get("halt_set") is True and H.is_halted(), out
    assert [e["state"] for e in w.store.events(job_key=w.job["job_key"]) if e["kind"] == "ALARM"] == [f"MUSE_{name}"]
