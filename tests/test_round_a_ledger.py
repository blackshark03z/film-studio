"""Round A tests, film ledger / rebind / reconciliation rows (contract section 14, "Round A tests").

One test per row of the spec. Everything runs on scratch dirs under ``tmp_path``: no real broker, no Muse, no network, no
send. The two concurrent-process tests start real child processes of ``film_pipeline`` against a scratch film dir.
"""
from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from film_pipeline.agentic import lane_intake as LI
from film_pipeline.agentic import lane_ledger as LL
from s2_lite_support import make_world

SRC = Path(__file__).resolve().parents[1] / "src"
ENV = {**os.environ, "PYTHONPATH": str(SRC), "PYTHONIOENCODING": "utf-8"}


# ---- helpers ----------------------------------------------------------------------------------------------------------
def slot(n: int = 1, *, shot: str = "S012", version: int = 3, take: int = 1, rebind: Any = None, batch: str = "b1",
         request: str = "") -> dict[str, Any]:
    return {"slot_id": f"{batch}_slot{n}", "child_key": f"{batch}:ck{n}", "shot_id": shot, "shot_version": version,
            "take_index": take, "input_digest": "d" * 64, "request_id": request or f"{batch}-req{n}", "rebind_of": rebind}


def payload(muse: Path, slots: list[dict[str, Any]] | None = None, *, batch: str = "b1", wave: str = "w1") -> dict[str, Any]:
    return {"muse_film": str(muse), "film_id": "f1", "wave_id": wave, "batch_id": batch, "account_id": "acc_00000001",
            "slots": slots if slots is not None else [slot(batch=batch)]}


def attempts(muse: Path) -> list[dict[str, Any]]:
    data = json.loads((muse / LL.LEDGER_NAME).read_text(encoding="utf-8"))
    return [a for e in data["entries"] for a in e["attempts"]]


def entries(muse: Path) -> list[dict[str, Any]]:
    return json.loads((muse / LL.LEDGER_NAME).read_text(encoding="utf-8"))["entries"]


def tree(root: Path) -> set[str]:
    return {str(p.relative_to(root)) for p in root.rglob("*")}


def settle(muse: Path, batch: str = "b1", n: int = 1, request: str = "", *, status: str = "RESOLVED",
           reason: str = "NOT_SENT", fenced: bool = True) -> None:
    """What intake commits after a broker settlement: patch the one attempt under the film ledger lock."""
    key = (batch, f"{batch}_slot{n}", request or f"{batch}-req{n}")

    def patch(a: dict[str, Any]) -> None:
        a.update(status=status, reason=reason, fenced=fenced)

    with LL.film_ledger_lock(muse):
        out = LL.update_attempts(muse, {key: patch})
    assert out["updated"] == [key], out


def run_record(args: list[str], stdin_text: str) -> tuple[int, dict[str, Any]]:
    done = subprocess.run([sys.executable, "-B", "-m", "film_pipeline.cli", "lane", "record-attempt", *args],
                          input=stdin_text, capture_output=True, text=True, env=ENV, timeout=90, encoding="utf-8")
    return done.returncode, json.loads(done.stdout) if done.stdout.strip() else {}


# A child that signals readiness after importing lane_ledger, waits for a shared barrier file, then records so both
# children hit the lock at the exact same instant without a blind wall-clock sleep.
_RACER = (
    "import json, pathlib, sys, time\n"
    "from film_pipeline.agentic import lane_ledger as LL\n"
    "payload, ready, go = json.loads(sys.argv[1]), pathlib.Path(sys.argv[2]), pathlib.Path(sys.argv[3])\n"
    "ready.write_text('1', encoding='utf-8')\n"
    "deadline = time.monotonic() + 60.0\n"
    "while not go.exists() and time.monotonic() < deadline:\n"
    "    time.sleep(0.001)\n"
    "print(json.dumps(LL.record_attempts(payload)))\n"
)


def race(payloads: list[dict[str, Any]], lead_s: float = 4.0) -> list[dict[str, Any]]:
    import tempfile
    del lead_s
    parent = Path(payloads[0]["muse_film"]).parent
    with tempfile.TemporaryDirectory(prefix="race_bar_", dir=str(parent)) as bar_dir:
        bar = Path(bar_dir)
        go = bar / "go"
        readies = [bar / f"ready.{i}" for i in range(len(payloads))]
        procs = [subprocess.Popen([sys.executable, "-B", "-c", _RACER, json.dumps(p), str(r), str(go)], env=ENV,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8")
                 for p, r in zip(payloads, readies)]
        deadline = time.monotonic() + 60.0
        while not all(r.exists() for r in readies):
            for p in procs:
                assert p.poll() is None, (p.stderr.read() if p.stderr else "")[-400:]
            assert time.monotonic() < deadline, "racer child never reached barrier"
            time.sleep(0.005)
        go.write_text("1", encoding="utf-8")
        out = []
        for p in procs:
            stdout, stderr = p.communicate(timeout=90)
            assert p.returncode == 0, stderr[-400:]
            out.append(json.loads(stdout.strip().splitlines()[-1]))
        return out


@pytest.fixture()
def muse(tmp_path: Path) -> Path:
    d = tmp_path / "muse_film"
    d.mkdir()
    (d / LL.FILM_DIR_MARKER).write_text("{}", encoding="utf-8")   # what AFP writes into every Muse project
    return d


# ---- film ledger --------------------------------------------------------------------------------------------------------
def test_a_ledger_concurrent_record(tmp_path: Path) -> None:
    """Two lanes recording the same take identity at the same instant: exactly one attempt, no lost entry."""
    for rnd in range(3):
        film = tmp_path / f"race{rnd}"
        film.mkdir()
        (film / LL.FILM_DIR_MARKER).write_text("{}", encoding="utf-8")
        a = payload(film, [slot(1, batch="bA")], batch="bA", wave="w1")
        b = payload(film, [slot(1, batch="bB")], batch="bB", wave="w1")   # same identity (S012, v3, take 1), same wave
        results = race([a, b])
        assert sorted(r["ok"] for r in results) == [False, True], results
        refused = next(r for r in results if not r["ok"])
        assert refused["code"] == "TAKE_IDENTITY_EXISTS", refused
        rows = attempts(film)
        assert len(rows) == 1 and len(entries(film)) == 1                       # one identity, one attempt
        winner = next(r for r in results if r["ok"])["recorded"][0]["slot_id"]
        assert rows[0]["slot_id"] == winner                                     # the attempt on disk is the winner's
        assert not [n for n in tree(film) if n.endswith(".tmp") or ".tmp" in n]  # no half-written file left behind

    # different identities at the same instant: both land (the lock serialises the read-modify-write; nothing is lost)
    film = tmp_path / "race_distinct"
    film.mkdir()
    (film / LL.FILM_DIR_MARKER).write_text("{}", encoding="utf-8")
    results = race([payload(film, [slot(1, batch="bA", take=1)], batch="bA"),
                    payload(film, [slot(1, batch="bB", take=2)], batch="bB")])
    assert [r["ok"] for r in results] == [True, True], results
    assert sorted((a["batch_id"], a["take_index"]) for a in attempts(film)) == [("bA", 1), ("bB", 2)]


def test_a_ledger_concurrent_record_cli(muse: Path) -> None:
    """The same race through two real ``afp-film lane record-attempt`` processes (exit 0 for one, 3 for the other)."""
    procs = []
    for batch in ("bA", "bB"):
        procs.append(subprocess.Popen(
            [sys.executable, "-B", "-m", "film_pipeline.cli", "lane", "record-attempt"], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=ENV, encoding="utf-8"))
    texts = [json.dumps(payload(muse, [slot(1, batch=b)], batch=b)) for b in ("bA", "bB")]
    for p, text in zip(procs, texts):   # both children are already running; the two payloads go in back to back
        p.stdin.write(text)
        p.stdin.close()
    codes, answers = [], []
    for p in procs:
        stdout = p.stdout.read()
        p.wait(timeout=90)
        codes.append(p.returncode)
        answers.append(json.loads(stdout))
    assert sorted(codes) == [0, 3], (codes, answers)
    assert len(attempts(muse)) == 1


def test_film_ledger_lock_concurrent_first_create_race(tmp_path: Path) -> None:
    """Simultaneous acquisition on a fresh empty .film_ledger.lock never raises PermissionError or writes >1 byte."""
    import concurrent.futures
    import threading
    from muse_studio.core import film_ledger_lock as MFL

    for rnd in range(40):
        film = tmp_path / f"first_create_{rnd}"
        film.mkdir()
        barrier = threading.Barrier(6)
        locks = [LL.film_ledger_lock if i % 2 == 0 else MFL.film_ledger_lock for i in range(6)]

        def acquire(lock_fn) -> None:
            barrier.wait(timeout=10.0)
            with lock_fn(film, 5.0):
                pass

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            futures = [pool.submit(acquire, fn) for fn in locks]
            for fut in futures:
                fut.result()
        assert (film / LL.LOCK_NAME).read_bytes() == b"0"


@pytest.mark.parametrize("raw", [
    "{not json",
    json.dumps({"entries": "x"}),
    json.dumps([1, 2]),
    json.dumps({"entries": [{"take_identity": {}, "attempts": "x"}]}),
    json.dumps({"entries": [{"take_identity": {}, "attempts": [1]}]}),
], ids=["garbage", "entries_not_list", "not_an_object", "attempts_not_list", "attempt_not_object"])
def test_a_ledger_unreadable_refused(muse: Path, raw: str) -> None:
    """An unreadable or invalid film ledger refuses the batch (never treated as empty) and writes no attempt."""
    path = muse / LL.LEDGER_NAME
    path.write_text(raw, encoding="utf-8")
    before_files = tree(muse)
    out = LL.record_attempts(payload(muse))
    assert out["ok"] is False and out["code"] == "FILM_LEDGER_UNREADABLE", out
    assert path.read_text(encoding="utf-8") == raw        # the bad file is left exactly as it was
    assert tree(muse) - before_files <= {LL.LOCK_NAME}      # nothing else was written (the lock file may appear)

    code, answer = run_record([], json.dumps(payload(muse)))   # same answer through the CLI, exit 3
    assert code == 3 and answer["code"] == "FILM_LEDGER_UNREADABLE"
    assert path.read_text(encoding="utf-8") == raw


def test_a_ledger_blocks_other_wave(muse: Path) -> None:
    """Wave A's PENDING_SEND (its lane killed before intake) closes the shot version to wave B."""
    assert LL.record_attempts(payload(muse, [slot(1, batch="bA")], batch="bA", wave="wA"))["ok"]
    assert attempts(muse)[0]["status"] == "PENDING_SEND"
    before = (muse / LL.LEDGER_NAME).read_bytes()

    # wave B, same shot_version (another take_index, so not an identity clash), asked through a fresh process
    code, out = run_record([], json.dumps(payload(muse, [slot(1, batch="bB", take=2)], batch="bB", wave="wB")))
    assert code == 3 and out["ok"] is False and out["code"] == "BLOCKED_BY_FILM_LEDGER", out
    assert out["slot_id"] == "bB_slot1"
    assert (muse / LL.LEDGER_NAME).read_bytes() == before     # zero attempts of wave B

    # the block is per shot version: another shot, or another version of the shot, is free
    assert LL.record_attempts(payload(muse, [slot(1, batch="bC", shot="S013")], batch="bC", wave="wB"))["ok"]
    assert LL.record_attempts(payload(muse, [slot(1, batch="bD", version=4)], batch="bD", wave="wB"))["ok"]
    # and the same wave is not blocked by its own attempt
    assert LL.record_attempts(payload(muse, [slot(1, batch="bE", take=3)], batch="bE", wave="wA"))["ok"]


# ---- rebind -------------------------------------------------------------------------------------------------------------
def test_a_rebind_accepted(muse: Path) -> None:
    """A broker-settled, fenced NOT_SENT attempt + a matching rebind_of: accepted; one identity, old attempt kept."""
    assert LL.record_attempts(payload(muse, [slot(1, batch="b1")], batch="b1", wave="w1"))["ok"]
    settle(muse, "b1")
    old = copy.deepcopy(attempts(muse)[0])
    assert (old["status"], old["reason"], old["fenced"]) == ("RESOLVED", "NOT_SENT", True)

    rebind = {"batch_id": "b1", "request_id": "b1-req1"}
    out = LL.record_attempts(payload(muse, [slot(1, batch="b2", rebind=rebind)], batch="b2", wave="w2"))
    assert out["ok"] and out["code"] == "OK", out

    ents = entries(muse)
    assert len(ents) == 1                                                 # still one take identity
    assert ents[0]["take_identity"] == {"shot_id": "S012", "shot_version": 3, "take_index": 1}
    rows = ents[0]["attempts"]
    assert len(rows) == 2 and rows[0] == old                              # the old attempt stays in history, untouched
    new = rows[1]
    assert (new["batch_id"], new["request_id"], new["status"], new["fenced"]) == ("b2", "b2-req1", "PENDING_SEND", False)

    # the chain continues only from the new current attempt: the old one can no longer be rebound again
    again = LL.record_attempts(payload(muse, [slot(1, batch="b3", rebind=rebind)], batch="b3", wave="w3"))
    assert again["ok"] is False and again["code"] in ("REBIND_REFUSED", "BLOCKED_BY_FILM_LEDGER"), again


@pytest.mark.parametrize("case, wave, code", [
    ("unfenced", "w2", "REBIND_REFUSED"),
    ("ambiguous_same_wave", "w1", "REBIND_REFUSED"),
    ("ambiguous_other_wave", "w2", "BLOCKED_BY_FILM_LEDGER"),      # an unsettled attempt of another wave blocks first
    ("wrong_request_id", "w2", "REBIND_REFUSED"),
    ("wrong_batch_id", "w2", "REBIND_REFUSED"),
    ("not_current_attempt", "w2", "REBIND_REFUSED"),
    ("reused_batch_id", "w2", "REBIND_REFUSED"),
    ("reused_request_id", "w2", "REBIND_REFUSED"),
])
def test_a_rebind_refused(muse: Path, case: str, wave: str, code: str) -> None:
    """A rebind of an unfenced, AMBIGUOUS or non-matching attempt is refused and writes nothing."""
    assert LL.record_attempts(payload(muse, [slot(1, batch="b1")], batch="b1", wave="w1"))["ok"]
    rebind = {"batch_id": "b1", "request_id": "b1-req1"}
    new_batch, new_slot = "b2", slot(1, batch="b2", rebind=rebind)
    if case == "unfenced":
        settle(muse, "b1", fenced=False)                                 # RESOLVED / NOT_SENT but the broker never fenced it
    elif case.startswith("ambiguous"):
        settle(muse, "b1", status="AMBIGUOUS", reason="", fenced=False)
    elif case == "wrong_request_id":
        settle(muse, "b1")
        rebind = {"batch_id": "b1", "request_id": "someone-else"}
    elif case == "wrong_batch_id":
        settle(muse, "b1")
        rebind = {"batch_id": "b0", "request_id": "b1-req1"}
    elif case == "not_current_attempt":
        settle(muse, "b1")
        assert LL.record_attempts(payload(muse, [slot(1, batch="b2", rebind=rebind)], batch="b2", wave="w2"))["ok"]
        settle(muse, "b2")
        new_batch, new_slot = "b3", slot(1, batch="b3", rebind=rebind)   # rebind_of still names b1, but b2 is current
    elif case == "reused_batch_id":
        settle(muse, "b1")
        new_batch, new_slot = "b1", slot(2, batch="b1", rebind=rebind)   # a new slot_id, but the old batch_id: not fresh
    elif case == "reused_request_id":
        settle(muse, "b1")
        new_slot = slot(1, batch="b2", rebind=rebind, request="b1-req1")  # the old request_id: not fresh
    before = (muse / LL.LEDGER_NAME).read_bytes()
    new_slot["rebind_of"] = rebind
    out = LL.record_attempts(payload(muse, [new_slot], batch=new_batch, wave=wave))
    assert out["ok"] is False and out["code"] == code, out
    assert (muse / LL.LEDGER_NAME).read_bytes() == before                # refused: nothing written
    assert len(entries(muse)) == 1


# ---- design change while outstanding ---------------------------------------------------------------------------------------
def _record_world(w) -> None:
    """Record every slot of the world's request through the REAL ``lane_ledger.record_attempts`` (the film-ledger attempt
    a lane writes before Enter)."""
    (w.muse / LL.FILM_DIR_MARKER).write_text(json.dumps({"film_id": "f1"}), encoding="utf-8")
    slots = [{k: s[k] for k in ("slot_id", "child_key", "shot_id", "shot_version", "take_index", "input_digest",
                                "request_id")} | {"rebind_of": None} for s in w.slots]
    out = LL.record_attempts({"muse_film": str(w.muse), "film_id": "f1", "wave_id": w.request["wave_id"],
                              "batch_id": w.request["batch_id"], "account_id": w.request["account_id"], "slots": slots})
    assert out["ok"], out


def _job_ledger(w, mark: str | None) -> None:
    """The Muse job-dir ledger the lane left: the slot outstanding (PENDING_SEND), with the design-change mark or not."""
    s = w.slot(0)
    entry = {"shot_id": s["shot_id"], "slot_id": s["slot_id"], "request_id": s["request_id"], "child_key": s["child_key"],
             "batch_id": w.request["batch_id"], "status": "PENDING_SEND", "result_eligible": False}
    if mark:
        entry["ineligible_reason"] = mark
    (w.job_dir / "unconfirmed_submissions.json").write_text(json.dumps({"entries": [entry]}), encoding="utf-8")


def _result_world(tmp_path: Path):
    w = make_world(tmp_path, n=1)
    _record_world(w)
    assert w.check(0)["go"]
    w.write_clip(0)
    w.write_receipt(0)
    return w


def _assert_held(w, reason: str) -> None:
    """Nothing registered or settled; the film-ledger attempt stays PENDING_SEND, i.e. blocking, so the account is held."""
    assert _state(w) == ("AMBIGUOUS", reason)
    (a,) = [a for e in w.read_ledger()["entries"] for a in e["attempts"]]
    assert (a["status"], a["fenced"]) == ("PENDING_SEND", False) and a["status"] in LL.BLOCKING_STATUSES
    assert not (w.film / "takes").exists() or not list((w.film / "takes").glob("*.mp4"))


def test_a_unmarked_result_is_registered(tmp_path: Path) -> None:
    """Control for the design-change tests: the same world without a mark registers the take (the mark is what blocks)."""
    w = _result_world(tmp_path)
    _job_ledger(w, None)
    w.write_lane_result([w.lane_child(0)])
    out = _intake(w)
    assert out["ok"] and _state(w) == ("REGISTERED", "RESULT_EXACT_EVIDENCE"), out


@pytest.mark.parametrize("reason", ["DESIGN_CHANGED", "SHOT_REMOVED"])
@pytest.mark.parametrize("where", ["lane_child", "job_ledger", "both"])
def test_a_design_change_outstanding(tmp_path: Path, where: str, reason: str) -> None:
    """A RESULT for a slot carrying the design-change mark (on the lane child, in the job-dir ledger, or both) is
    AMBIGUOUS: nothing registered or settled, the attempt stays PENDING_SEND."""
    w = _result_world(tmp_path)
    _job_ledger(w, reason if where in ("job_ledger", "both") else None)
    w.write_lane_result([w.lane_child(0, **({"ineligible_reason": reason} if where in ("lane_child", "both") else {}))])
    out = _intake(w)
    assert not out["ok"] or out["state"] == "AMBIGUOUS", out
    _assert_held(w, f"SLOT_INELIGIBLE_{reason}")


@pytest.mark.parametrize("reason", ["DESIGN_CHANGED", "SHOT_REMOVED"])
def test_a_design_change_outstanding_lane_result_lost(tmp_path: Path, reason: str) -> None:
    """The mark survives a lost lane_result.json: only the job-dir ledger carries it, and the slot is still held with the
    mark as the reason (not merely LANE_RESULT_MISSING)."""
    w = _result_world(tmp_path)
    _job_ledger(w, reason)
    assert not (w.job_dir / "lane_result.json").exists()
    _intake(w)
    _assert_held(w, f"SLOT_INELIGIBLE_{reason}")


def test_a_job_ledger_unreadable_holds_a_result(tmp_path: Path) -> None:
    """A job-dir ledger that exists but cannot be read cannot rule a mark out: a RESULT is held, never registered."""
    w = _result_world(tmp_path)
    (w.job_dir / "unconfirmed_submissions.json").write_text("{not json", encoding="utf-8")
    w.write_lane_result([w.lane_child(0)])
    _intake(w)
    _assert_held(w, "JOB_LEDGER_UNREADABLE")


@pytest.mark.parametrize("kind", ["directory", "symlink", "dangling_symlink"])
def test_a_job_ledger_not_a_regular_file_holds_a_result(tmp_path: Path, kind: str) -> None:
    """A directory or a symlink at the job-dir ledger path is NOT an absent ledger: it cannot rule a mark out, so a RESULT is
    held (A6 H2). Only true absence means no marks."""
    w = _result_world(tmp_path)
    p = w.job_dir / "unconfirmed_submissions.json"
    if kind == "directory":
        p.mkdir()
    else:
        target = tmp_path / "elsewhere.json"
        if kind == "symlink":
            target.write_text(json.dumps({"entries": []}), encoding="utf-8")
        try:
            p.symlink_to(target)
        except (OSError, NotImplementedError):
            pytest.skip("this OS cannot create a symlink here")
    w.write_lane_result([w.lane_child(0)])
    _intake(w)
    _assert_held(w, "JOB_LEDGER_UNREADABLE")


def test_a_read_job_marks_symlink_branch(tmp_path: Path, monkeypatch) -> None:
    """The symlink branch of read_job_marks without needing symlink privilege: a path that reports is_symlink() is a
    problem whether or not it resolves; a truly absent path is `no marks`."""
    from film_pipeline.agentic import lane_intake as LI
    assert LI.read_job_marks(tmp_path) == ({}, "")
    (tmp_path / "unconfirmed_submissions.json").write_text(json.dumps({"entries": []}), encoding="utf-8")
    assert LI.read_job_marks(tmp_path) == ({}, "")
    real = Path.is_symlink
    monkeypatch.setattr(Path, "is_symlink", lambda self: self.name == "unconfirmed_submissions.json" or real(self))
    marks, problem = LI.read_job_marks(tmp_path)
    assert marks == {} and "not a regular file" in problem


# ---- reconciliation without lane_result.json ------------------------------------------------------------------------------
def _intake(w, **kw):
    kw.setdefault("broker_db", w.broker.db_path)
    kw.setdefault("run_muse_steps", False)
    return LI.intake_job(w.job["job_key"], store=w.store, **kw)


def _state(w, i: int = 0) -> tuple[str, str]:
    c = w.store.children(w.job["job_key"])[i]
    return c["state"], c["reason"]


@pytest.mark.parametrize("ledger", ["deleted", "garbage", "wrong_shape"])
def test_a_reconcile_no_lane_result_ledger_lost(tmp_path: Path, ledger: str) -> None:
    """Film ledger deleted/unreadable + broker child SUBMITTING + no lane_result.json: AMBIGUOUS, never NOT_SENT."""
    w = make_world(tmp_path, n=1)
    assert w.check(0)["go"]                                              # the broker child is SUBMITTING
    assert not (w.job_dir / "lane_result.json").exists()
    if ledger == "deleted":
        (w.muse / "film_send_ledger.json").unlink(missing_ok=True)
    elif ledger == "garbage":
        w.write_ledger(None, raw="{nope")
    else:
        w.write_ledger(None, raw=json.dumps({"entries": "x"}))
    out = _intake(w)
    assert out["state"] == "AMBIGUOUS"
    assert _state(w) == ("AMBIGUOUS", "FILM_LEDGER_UNREADABLE_OR_INVALID")
    row = w.child_row(0)
    assert row["final"] == 0 and row["outcome"] != "NOT_SENT"            # the broker never committed a NOT_SENT either


def test_a_reconcile_no_lane_result_no_attempt_settles_only_on_commit(tmp_path: Path) -> None:
    """No attempt + a valid ledger read: NOT_SENT only after settle_not_sent commits (never on its own)."""
    # (1) intake that may not settle: the child stays held, nothing is fenced
    held = make_world(tmp_path / "held", n=1)
    held.write_ledger([])
    out = _intake(held, settle_unsent=False)
    assert _state(held) == ("AMBIGUOUS", "NO_ATTEMPT_NOT_SETTLED") and out["state"] == "AMBIGUOUS"
    assert held.child_row(0)["final"] == 0 and held.child_row(0)["outcome"] != "NOT_SENT"

    # (2) intake that settles: the broker commit happens inside intake, and only then is the child NOT_SENT
    w = make_world(tmp_path / "settled", n=1)
    w.write_ledger([])
    assert w.child_row(0)["final"] == 0
    out = _intake(w)
    assert _state(w) == ("NOT_SENT", "SETTLE_NOT_SENT_COMMITTED") and out["state"] == "NOT_SENT"
    row = w.child_row(0)
    assert row["final"] == 1 and row["outcome"] == "NOT_SENT"            # the broker's own commit

    # (3) a broker that refuses the settlement keeps the child AMBIGUOUS: NOT_SENT is never claimed without the commit
    refused = make_world(tmp_path / "refused", n=1)
    refused.write_ledger([])
    assert refused.check(0)["go"]                                        # the child passed the pre-Enter check: no settle
    out = _intake(refused)
    assert _state(refused)[0] == "AMBIGUOUS"
    assert refused.child_row(0)["outcome"] != "NOT_SENT"


def test_a_reconcile_no_lane_result_fenced_only_after_commit(tmp_path: Path) -> None:
    """The ledger shows ``fenced: true`` only after the broker's NOT_SENT commit, and intake then writes it."""
    # a lane died after recording PENDING_SEND, before the broker check: PREPARING + evidence -> held, never fenced
    w = make_world(tmp_path / "pending", n=1)
    w.write_ledger([w.attempt(0, "PENDING_SEND", result_eligible=False)])
    _intake(w)
    assert _state(w) == ("AMBIGUOUS", "CHILD_PREPARING_WITH_EVIDENCE")
    a = w.read_ledger()["entries"][0]["attempts"][0]
    assert a["fenced"] is False and a["status"] == "PENDING_SEND"
    assert w.child_row(0)["final"] == 0

    # the broker committed NOT_SENT first; only then does intake write fenced:true / RESOLVED / NOT_SENT
    w2 = make_world(tmp_path / "committed", n=1)
    w2.write_ledger([w2.attempt(0, "PENDING_SEND", result_eligible=False)])
    before = w2.read_ledger()["entries"][0]["attempts"][0]
    assert before["fenced"] is False                                     # not fenced before the commit
    assert w2.settle_not_sent(0)["ok"]
    assert w2.read_ledger()["entries"][0]["attempts"][0]["fenced"] is False   # the broker commit alone does not write it
    _intake(w2)
    assert _state(w2) == ("NOT_SENT", "BROKER_COMMITTED_NOT_SENT")
    a2 = w2.read_ledger()["entries"][0]["attempts"][0]
    assert (a2["status"], a2["reason"], a2["fenced"]) == ("RESOLVED", "NOT_SENT", True)
