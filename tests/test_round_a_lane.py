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

from film_pipeline.agentic import lane_ledger as LL
from muse_studio.tests.test_round_a_lane_muse import (  # noqa: F401  (fixtures are re-exported on purpose)
    ACCOUNT, TOKEN, Env, _wait_for, env, make_request, result_of)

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
