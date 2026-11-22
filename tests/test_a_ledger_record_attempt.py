"""Round B (A2): ``afp-film lane record-attempt`` and ``lane_ledger.record_attempts`` (contract §5 steps 1-3).

Everything runs on a scratch film dir under ``tmp_path``: no broker, no Muse, no network. The CLI tests start the real
``python -m film_pipeline.cli lane record-attempt`` process.
"""
from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from film_pipeline.agentic import lane_ledger as LL

SRC = Path(__file__).resolve().parents[1] / "src"


# ---- fixtures and helpers -------------------------------------------------------------------------------------------
def slot(n: int = 1, *, shot: str = "S012", version: int = 3, take: int = 1, rebind: Any = None, request: str = "",
         batch: str = "b1") -> dict[str, Any]:
    return {"slot_id": f"{batch}_slot{n}", "child_key": f"{batch}:ck{n}", "shot_id": shot, "shot_version": version,
            "take_index": take, "input_digest": "d" * 64, "request_id": request or f"{batch}-req{n}", "rebind_of": rebind}


def payload(muse: Path, slots: list[dict[str, Any]] | None = None, *, batch: str = "b1", wave: str = "w1") -> dict[str, Any]:
    return {"muse_film": str(muse), "film_id": "f1", "wave_id": wave, "batch_id": batch, "account_id": "acc_00000001",
            "slots": slots if slots is not None else [slot(batch=batch)]}


def settled(a: dict[str, Any], *, fenced: bool = True, status: str = "RESOLVED", reason: str = "NOT_SENT") -> dict[str, Any]:
    out = copy.deepcopy(a)
    out.update(status=status, reason=reason, fenced=fenced)
    out["history"] = [{"at": "2026-11-21T10:00:00Z", "by": "test", "job": "j", "status": status, "reason": reason}]
    return out


def ledger_of(muse: Path) -> dict[str, Any]:
    return json.loads((muse / LL.LEDGER_NAME).read_text(encoding="utf-8"))


def attempts(muse: Path) -> list[dict[str, Any]]:
    return [a for e in ledger_of(muse)["entries"] for a in e["attempts"]]


def seed(muse: Path, *rows: dict[str, Any]) -> None:
    """Write a ledger whose rows are (attempt dicts); one entry per identity, in order."""
    entries: dict[tuple, dict] = {}
    for a in rows:
        ident = (a["shot_id"], a["shot_version"], a["take_index"])
        entries.setdefault(ident, {"take_identity": {"shot_id": a["shot_id"], "shot_version": a["shot_version"],
                                                     "take_index": a["take_index"]}, "attempts": []})["attempts"].append(a)
    (muse / LL.LEDGER_NAME).write_text(json.dumps({"entries": list(entries.values())}, indent=2), encoding="utf-8")


def recorded(muse: Path, **over: Any) -> dict[str, Any]:
    """An attempt that `record_attempts` itself would write for slot() of batch b0, then patched by ``over``."""
    (muse / LL.LEDGER_NAME).unlink(missing_ok=True)   # always a fresh ledger holding just this attempt
    out = LL.record_attempts(payload(muse, [slot(batch="b0")], batch="b0", wave="w0"))
    assert out["ok"], out
    a = attempts(muse)[-1]
    a.update(over)
    return a


def cli(args_payload: Any, *, raw: str | None = None, extra: list[str] | None = None) -> tuple[int, dict[str, Any]]:
    env = {**os.environ, "PYTHONPATH": str(SRC), "PYTHONIOENCODING": "utf-8"}
    text = raw if raw is not None else json.dumps(args_payload)
    r = subprocess.run([sys.executable, "-B", "-m", "film_pipeline.cli", "lane", "record-attempt", *(extra or [])],
                       input=text, capture_output=True, text=True, env=env, timeout=60, encoding="utf-8")
    return r.returncode, json.loads(r.stdout) if r.stdout.strip() else {}


@pytest.fixture()
def muse(tmp_path: Path) -> Path:
    d = tmp_path / "muse_film"
    d.mkdir()
    (d / LL.FILM_DIR_MARKER).write_text("{}", encoding="utf-8")   # what AFP writes into every Muse project
    return d


def tree(root: Path) -> set[str]:
    return {str(p.relative_to(root)) for p in root.rglob("*")}


# ---- the happy path ----------------------------------------------------------------------------------------------------
def test_a_record_creates_ledger_and_pending_send_attempts(muse: Path) -> None:
    out = LL.record_attempts(payload(muse, [slot(1), slot(2, take=2)]))
    assert out["ok"] and out["code"] == "OK" and [r["slot_id"] for r in out["recorded"]] == ["b1_slot1", "b1_slot2"]
    rows = attempts(muse)
    assert len(rows) == 2
    a = rows[0]
    assert (a["status"], a["fenced"], a["result_eligible"], a["history"]) == ("PENDING_SEND", False, True, [])
    assert {k: a[k] for k in ("film_id", "wave_id", "batch_id", "slot_id", "child_key", "request_id", "shot_id",
                              "shot_version", "take_index", "account_id", "input_digest")} == {
        "film_id": "f1", "wave_id": "w1", "batch_id": "b1", "slot_id": "b1_slot1", "child_key": "b1:ck1",
        "request_id": "b1-req1", "shot_id": "S012", "shot_version": 3, "take_index": 1, "account_id": "acc_00000001",
        "input_digest": "d" * 64}
    assert a["recorded_at"]
    # the result of the writer is the shape every reader of the file already accepts
    assert LL.read_ledger(muse)["entries"][0]["take_identity"] == {"shot_id": "S012", "shot_version": 3, "take_index": 1}


def test_a_record_next_wave_other_shot_is_not_blocked(muse: Path) -> None:
    assert LL.record_attempts(payload(muse, [slot(1)]))["ok"]
    out = LL.record_attempts(payload(muse, [slot(1, shot="S013", batch="b2")], batch="b2", wave="w2"))
    assert out["ok"], out
    assert len(attempts(muse)) == 2


# ---- unreadable ledger ---------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("raw", ["{not json", "[]", '{"entries": {}}', '{"entries": [{"attempts": "x"}]}',
                                 '{"entries": [{"take_identity": {}, "attempts": [1]}]}', ""])
def test_a_ledger_unreadable(muse: Path, raw: str) -> None:
    path = muse / LL.LEDGER_NAME
    path.write_text(raw, encoding="utf-8")
    out = LL.record_attempts(payload(muse))
    assert (out["ok"], out["code"]) == (False, "FILM_LEDGER_UNREADABLE")
    assert path.read_text(encoding="utf-8") == raw, "an unreadable ledger must never be rewritten or treated as empty"
    code, cli_out = cli(payload(muse))
    assert (code, cli_out["code"]) == (3, "FILM_LEDGER_UNREADABLE")
    assert path.read_text(encoding="utf-8") == raw


def test_a_ledger_unreadable_binary_and_directory(muse: Path) -> None:
    path = muse / LL.LEDGER_NAME
    path.write_bytes(b"\xff\xfe\x00bad")
    assert LL.record_attempts(payload(muse))["code"] == "FILM_LEDGER_UNREADABLE"
    path.unlink()
    path.mkdir()   # exists, cannot be read as a file
    assert LL.record_attempts(payload(muse))["code"] == "FILM_LEDGER_UNREADABLE"


# ---- A6-H3: identity fields of what is already in the ledger are validated, never coerced ---------------------------
def _held_row(**over: Any) -> dict[str, Any]:
    row = {"film_id": "f1", "wave_id": "w0", "batch_id": "b0", "slot_id": "b0_slot1", "child_key": "b0:ck1",
           "request_id": "b0-req1", "shot_id": "S012", "shot_version": 3, "take_index": 1, "account_id": "acc_00000001",
           "input_digest": "d" * 64, "recorded_at": "2026-11-21T10:00:00+0000", "status": "PENDING_SEND", "reason": "",
           "result_eligible": True, "fenced": False, "history": []}
    row.update(over)
    return row


def _entry_of(row: dict[str, Any], **ti_over: Any) -> dict[str, Any]:
    ti = {"shot_id": row["shot_id"], "shot_version": row["shot_version"], "take_index": row["take_index"]}
    ti.update(ti_over)
    return {"take_identity": ti, "attempts": [row]}


@pytest.mark.parametrize("case", ["version_str", "version_bool", "take_str", "take_float", "shot_empty", "shot_int",
                                  "shot_none", "attempt_differs", "identity_missing", "identity_not_a_dict"])
def test_a_existing_malformed_identity_is_unreadable_and_nothing_is_appended(muse: Path, case: str) -> None:
    """An existing unresolved take whose identity is e.g. ``"shot_version": "1"`` would never equal the int 1 a new request
    carries, so the same take could be recorded twice. The ledger is refused as unreadable instead, bytes unchanged."""
    row = _held_row(shot_version=1)
    entry = _entry_of(row)
    if case == "version_str":
        row["shot_version"] = "1"; entry = _entry_of(row)
    elif case == "version_bool":
        row["shot_version"] = True; entry = _entry_of(row)
    elif case == "take_str":
        row["take_index"] = "1"; entry = _entry_of(row)
    elif case == "take_float":
        row["take_index"] = 1.0; entry = _entry_of(row)
    elif case == "shot_empty":
        row["shot_id"] = ""; entry = _entry_of(row)
    elif case == "shot_int":
        row["shot_id"] = 12; entry = _entry_of(row)
    elif case == "shot_none":
        row["shot_id"] = None; entry = _entry_of(row)
    elif case == "attempt_differs":
        row["shot_version"] = 2   # entry says 1, its attempt says 2
    elif case == "identity_missing":
        del entry["take_identity"]
    else:
        entry["take_identity"] = "S012/1/1"
    path = muse / LL.LEDGER_NAME
    path.write_text(json.dumps({"entries": [entry]}, indent=2), encoding="utf-8")
    before = path.read_bytes()
    out = LL.record_attempts(payload(muse, [slot(1, shot="S012", version=1, batch="b2")], batch="b2", wave="w2"))
    assert (out["ok"], out["code"]) == (False, "FILM_LEDGER_UNREADABLE"), out
    assert path.read_bytes() == before
    code, cli_out = cli(payload(muse, [slot(1, shot="S012", version=1, batch="b3")], batch="b3", wave="w3"))
    assert (code, cli_out["code"]) == (3, "FILM_LEDGER_UNREADABLE")
    assert path.read_bytes() == before


def test_a_well_formed_identity_still_records(muse: Path) -> None:
    row = _held_row(status="RESOLVED", reason="NOT_SENT", fenced=True)
    (muse / LL.LEDGER_NAME).write_text(json.dumps({"entries": [_entry_of(row)]}), encoding="utf-8")
    out = LL.record_attempts(payload(muse, [slot(1, shot="S012", version=3, take=2, batch="b2")], batch="b2", wave="w2"))
    assert out["ok"], out


# ---- duplicate identity, cross-wave block ---------------------------------------------------------------------------
def test_a_duplicate_identity_refused(muse: Path) -> None:
    assert LL.record_attempts(payload(muse))["ok"]
    before = (muse / LL.LEDGER_NAME).read_bytes()
    out = LL.record_attempts(payload(muse, [slot(1, batch="b2")], batch="b2"))   # same wave, same identity, no rebind_of
    assert (out["ok"], out["code"], out["slot_id"]) == (False, "TAKE_IDENTITY_EXISTS", "b2_slot1")
    assert (muse / LL.LEDGER_NAME).read_bytes() == before
    code, cli_out = cli(payload(muse, [slot(1, batch="b3")], batch="b3"))
    assert (code, cli_out["code"]) == (3, "TAKE_IDENTITY_EXISTS")
    assert (muse / LL.LEDGER_NAME).read_bytes() == before


def test_a_duplicate_identity_refused_even_when_the_old_attempt_is_settled(muse: Path) -> None:
    seed(muse, settled(recorded(muse)))
    before = (muse / LL.LEDGER_NAME).read_bytes()
    out = LL.record_attempts(payload(muse, [slot(1, batch="b2")], batch="b2", wave="w2"))
    assert out["code"] == "TAKE_IDENTITY_EXISTS"   # settled is not enough without rebind_of
    assert (muse / LL.LEDGER_NAME).read_bytes() == before


def test_a_batch_is_all_or_nothing(muse: Path) -> None:
    assert LL.record_attempts(payload(muse, [slot(1, take=1)]))["ok"]
    before = (muse / LL.LEDGER_NAME).read_bytes()
    # slot 1 is new, slot 2 collides with the recorded identity: the whole batch is refused and slot 1 is NOT written
    out = LL.record_attempts(payload(muse, [slot(1, shot="S099", batch="b2"), slot(2, take=1, batch="b2")], batch="b2"))
    assert out["code"] == "TAKE_IDENTITY_EXISTS" and out["slot_id"] == "b2_slot2"
    assert (muse / LL.LEDGER_NAME).read_bytes() == before


def test_a_other_wave_unresolved_attempt_blocks_the_shot_version(muse: Path) -> None:
    for status in ("PENDING_SEND", "UNCONFIRMED", "EXPIRED_NEEDS_RECONCILE", "RESULT_CORRUPT", "AMBIGUOUS",
                   "SOMETHING_NEW"):   # a status the contract does not name fails closed
        seed(muse, recorded(muse, status=status))
        before = (muse / LL.LEDGER_NAME).read_bytes()
        out = LL.record_attempts(payload(muse, [slot(1, take=2, batch="b2")], batch="b2", wave="w2"))   # other take, other wave
        assert (out["ok"], out["code"]) == (False, "BLOCKED_BY_FILM_LEDGER"), status
        assert (muse / LL.LEDGER_NAME).read_bytes() == before


def test_a_other_wave_resolved_attempt_does_not_block_another_take(muse: Path) -> None:
    seed(muse, recorded(muse, status="RESOLVED", reason="RESULT_RECEIVED", fenced=True))
    out = LL.record_attempts(payload(muse, [slot(1, take=2, batch="b2")], batch="b2", wave="w2"))
    assert out["ok"], out


def test_a_same_wave_other_take_is_not_blocked(muse: Path) -> None:
    assert LL.record_attempts(payload(muse, [slot(1, take=1)]))["ok"]
    out = LL.record_attempts(payload(muse, [slot(1, take=2, batch="b2")], batch="b2", wave="w1"))
    assert out["ok"], out


# ---- rebind ---------------------------------------------------------------------------------------------------------
def test_a_rebind_accepted(muse: Path) -> None:
    old = settled(recorded(muse))
    seed(muse, old)
    rebind = {"batch_id": old["batch_id"], "request_id": old["request_id"]}
    out = LL.record_attempts(payload(muse, [slot(1, batch="b2", rebind=rebind)], batch="b2", wave="w2"))
    assert out["ok"], out
    ledger = ledger_of(muse)
    assert len(ledger["entries"]) == 1, "no second identity is created"
    got = ledger["entries"][0]["attempts"]
    assert [a["batch_id"] for a in got] == ["b0", "b2"], "the old attempt stays, the new one is appended"
    assert got[0] == old and got[0]["history"], "the old attempt and its history are untouched"
    assert (got[1]["status"], got[1]["fenced"]) == ("PENDING_SEND", False)


def test_a_rebind_accepted_twice_in_a_row(muse: Path) -> None:
    """A second rebind needs the FIRST rebind's attempt to be settled + fenced as well (all earlier ones too)."""
    old = settled(recorded(muse))
    seed(muse, old)
    assert LL.record_attempts(payload(muse, [slot(1, batch="b2", rebind={"batch_id": "b0", "request_id": old["request_id"]})],
                                      batch="b2", wave="w2"))["ok"]
    led = ledger_of(muse)
    led["entries"][0]["attempts"][1] = settled(led["entries"][0]["attempts"][1])
    (muse / LL.LEDGER_NAME).write_text(json.dumps(led), encoding="utf-8")
    out = LL.record_attempts(payload(muse, [slot(1, batch="b3", rebind={"batch_id": "b2", "request_id": "b2-req1"})],
                                     batch="b3", wave="w3"))
    assert out["ok"], out
    assert [a["batch_id"] for a in attempts(muse)] == ["b0", "b2", "b3"]


@pytest.mark.parametrize("case", ["unfenced", "ambiguous", "resolved_result", "pending", "reason_missing", "fenced_string"])
def test_a_rebind_refused_old_attempt_not_settled(muse: Path, case: str) -> None:
    base = recorded(muse)
    old = {"unfenced": settled(base, fenced=False),
           "ambiguous": settled(base, status="AMBIGUOUS", reason="NOT_SENT"),
           "resolved_result": settled(base, reason="RESULT_RECEIVED"),
           "pending": base,
           "reason_missing": settled(base, reason=""),
           "fenced_string": {**settled(base), "fenced": "true"}}[case]
    seed(muse, old)
    before = (muse / LL.LEDGER_NAME).read_bytes()
    rebind = {"batch_id": "b0", "request_id": old["request_id"]}
    # same wave as the old attempt, so the §5 step-2 cross-wave block does not decide: the rebind rule does
    out = LL.record_attempts(payload(muse, [slot(1, batch="b2", rebind=rebind)], batch="b2", wave="w0"))
    assert (out["ok"], out["code"]) == (False, "REBIND_REFUSED"), out
    assert (muse / LL.LEDGER_NAME).read_bytes() == before
    # from another wave an unresolved old attempt is refused too (blocked by step 2 first, or the rebind rule)
    other = LL.record_attempts(payload(muse, [slot(1, batch="b3", rebind=rebind)], batch="b3", wave="w2"))
    assert other["code"] in {"REBIND_REFUSED", "BLOCKED_BY_FILM_LEDGER"}, other
    assert (muse / LL.LEDGER_NAME).read_bytes() == before


def test_a_rebind_refused_when_rebind_of_does_not_match(muse: Path) -> None:
    old = settled(recorded(muse))
    seed(muse, old)
    before = (muse / LL.LEDGER_NAME).read_bytes()
    for bad in ({"batch_id": "b0", "request_id": "other"}, {"batch_id": "other", "request_id": old["request_id"]}):
        out = LL.record_attempts(payload(muse, [slot(1, batch="b2", rebind=bad)], batch="b2", wave="w2"))
        assert out["code"] == "REBIND_REFUSED", out
    assert (muse / LL.LEDGER_NAME).read_bytes() == before


def test_a_rebind_refused_with_an_earlier_unsettled_attempt(muse: Path) -> None:
    first = recorded(muse)                                   # earlier attempt: PENDING_SEND (not settled)
    second = settled({**first, "batch_id": "b1", "slot_id": "b1_slot1", "request_id": "b1-req1"})
    seed(muse, first, second)                                # same identity, one entry, the current attempt is settled
    before = (muse / LL.LEDGER_NAME).read_bytes()
    out = LL.record_attempts(payload(muse, [slot(1, batch="b2", rebind={"batch_id": "b1", "request_id": "b1-req1"})],
                                     batch="b2", wave="w0"))
    assert out["code"] == "REBIND_REFUSED", out
    assert (muse / LL.LEDGER_NAME).read_bytes() == before


def test_a_rebind_refused_when_the_identity_does_not_exist(muse: Path) -> None:
    out = LL.record_attempts(payload(muse, [slot(1, rebind={"batch_id": "b0", "request_id": "x"})]))
    assert out["code"] == "REBIND_REFUSED", out
    assert not (muse / LL.LEDGER_NAME).exists(), "a refusal writes nothing, not even an empty ledger"


def test_a_rebind_refused_when_ids_are_not_fresh(muse: Path) -> None:
    old = settled(recorded(muse))
    seed(muse, old)
    rb = {"batch_id": "b0", "request_id": old["request_id"]}
    # same request_id under a new batch, then the same batch_id (the address (batch, slot) is already recorded)
    assert LL.record_attempts(payload(muse, [slot(1, batch="b2", rebind=rb, request=old["request_id"])], batch="b2",
                                      wave="w2"))["code"] == "REBIND_REFUSED"
    assert LL.record_attempts(payload(muse, [slot(1, batch="b0", rebind=rb, request="fresh")], batch="b0",
                                      wave="w2"))["code"] in {"REBIND_REFUSED", "TAKE_IDENTITY_EXISTS"}


# ---- usage ------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("mutate", [
    lambda p: p.pop("film_id"), lambda p: p.update(extra=1), lambda p: p.update(slots=[]),
    lambda p: p["slots"][0].update(shot_version="3"), lambda p: p["slots"][0].update(take_index=True),
    lambda p: p["slots"][0].update(rebind_of={"batch_id": "x"}), lambda p: p["slots"][0].pop("request_id"),
    lambda p: p["slots"][0].update(token="no"), lambda p: p["slots"].append(dict(p["slots"][0])),
    lambda p: p.update(muse_film=""),
])
def test_a_usage_is_exit_2_and_writes_nothing(muse: Path, mutate) -> None:
    p = payload(muse)
    mutate(p)
    code, out = cli(p)
    assert (code, out["ok"], out["code"]) == (2, False, "USAGE"), out
    assert not (muse / LL.LEDGER_NAME).exists()


# ---- a wrong film dir is never a fresh film ---------------------------------------------------------------------------
def test_a_wrong_film_dir_is_usage_and_creates_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Relative path, missing directory, directory without the marker, a file: USAGE, and nothing is created."""
    missing = tmp_path / "typo" / "muse_film"
    bare = tmp_path / "bare"
    bare.mkdir()
    afile = tmp_path / "afile"
    afile.write_text("x", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    (tmp_path / "rel").mkdir()
    (tmp_path / "rel" / LL.FILM_DIR_MARKER).write_text("{}", encoding="utf-8")   # a real film dir, but named relatively
    before = tree(tmp_path)
    cases = {"relative": "rel", "relative dot": "./rel", "missing": str(missing), "no marker": str(bare),
             "a file": str(afile), "drive-relative": "C:rel", "empty": ""}
    for name, path in cases.items():
        p = payload(Path("x"))
        p["muse_film"] = path
        out = LL.record_attempts(p)
        assert (out["ok"], out["code"]) == (False, "USAGE"), (name, out)
        code, cli_out = cli(p)
        assert (code, cli_out["code"]) == (2, "USAGE"), (name, cli_out)
        assert tree(tmp_path) == before, f"{name}: a directory, lock file or ledger was created"
    assert not missing.exists() and not missing.parent.exists()


def test_a_film_id_mismatch_is_refused(muse: Path) -> None:
    assert LL.record_attempts(payload(muse))["ok"]   # records film_id f1
    before = (muse / LL.LEDGER_NAME).read_text(encoding="utf-8")
    p = payload(muse, [slot(1, shot="S099", batch="b2")], batch="b2", wave="w2")
    p["film_id"] = "f2"
    out = LL.record_attempts(p)
    assert (out["ok"], out["code"], out["reason"]) == (False, "USAGE", "film_id does not match the film dir")
    code, cli_out = cli(p)
    assert (code, cli_out["code"]) == (2, "USAGE")
    assert (muse / LL.LEDGER_NAME).read_text(encoding="utf-8") == before
    p["film_id"] = "f1"
    assert LL.record_attempts(p)["ok"]


def test_a_film_id_recorded_in_story_bible_must_match(muse: Path) -> None:
    (muse / LL.FILM_DIR_MARKER).write_text(json.dumps({"film_id": "other"}), encoding="utf-8")
    out = LL.record_attempts(payload(muse))
    assert (out["code"], out["reason"]) == ("USAGE", "film_id does not match the film dir")
    assert not (muse / LL.LEDGER_NAME).exists()
    (muse / LL.FILM_DIR_MARKER).write_text(json.dumps({"film_id": "f1"}), encoding="utf-8")
    assert LL.record_attempts(payload(muse))["ok"]


def test_a_lock_never_creates_the_film_dir_when_told_not_to(tmp_path: Path) -> None:
    gone = tmp_path / "gone"
    with pytest.raises(OSError):
        with LL.film_ledger_lock(gone, 0.1, create_dir=False):
            pass
    assert not gone.exists()


def test_a_usage_stdin_not_json_and_extra_options(muse: Path) -> None:
    code, out = cli(None, raw="not json at all")
    assert (code, out["code"]) == (2, "USAGE")
    assert "not json" not in json.dumps(out), "the input is never echoed"
    code, out = cli(None, raw="[1]")
    assert (code, out["code"]) == (2, "USAGE")
    code, out = cli(payload(muse), extra=["--job", "x"])
    assert (code, out["code"]) == (2, "USAGE")
    assert not (muse / LL.LEDGER_NAME).exists()


def test_a_exit_codes_match_the_muse_bridge_contract(muse: Path) -> None:
    from muse_studio.core import broker_bridge as bb
    code, out = cli(payload(muse))
    assert (code, out["code"]) == (0, "OK") == (bb._expected_exit("lane", True, "OK"), "OK")
    code, out = cli(payload(muse, [slot(1, batch="b2")], batch="b2"))
    assert (code, out["code"]) == (3, "TAKE_IDENTITY_EXISTS")
    assert out["code"] in bb._RECORD_ATTEMPT_CODES and bb._expected_exit("lane", False, out["code"]) == 3
    assert bb._expected_exit("lane", False, "USAGE") == 2
    for c in ("FILM_LEDGER_UNREADABLE", "BLOCKED_BY_FILM_LEDGER", "TAKE_IDENTITY_EXISTS", "REBIND_REFUSED", "ERROR"):
        assert c in bb._RECORD_ATTEMPT_CODES and bb._expected_exit("lane", False, c) == 3


# ---- concurrency: real processes ------------------------------------------------------------------------------------
def _spawn(p: dict[str, Any]) -> subprocess.Popen:
    env = {**os.environ, "PYTHONPATH": str(SRC), "PYTHONIOENCODING": "utf-8"}
    proc = subprocess.Popen([sys.executable, "-B", "-m", "film_pipeline.cli", "lane", "record-attempt"], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, text=True, encoding="utf-8")
    proc.stdin.write(json.dumps(p))
    proc.stdin.close()
    return proc


def _finish(procs: list[subprocess.Popen]) -> list[tuple[int, dict[str, Any]]]:
    out = []
    for proc in procs:
        stdout = proc.stdout.read()
        proc.wait(timeout=120)
        out.append((proc.returncode, json.loads(stdout)))
    return out


def test_a_ledger_concurrent_record(muse: Path) -> None:
    """6 real processes: 3 race for ONE take identity (exactly one wins) and 3 record 3 different identities (none lost)."""
    race = [_spawn(payload(muse, [slot(1, batch=f"r{i}")], batch=f"r{i}", wave="w1")) for i in range(3)]
    distinct = [_spawn(payload(muse, [slot(1, shot=f"S9{i}", batch=f"d{i}")], batch=f"d{i}", wave="w1")) for i in range(3)]
    raced, others = _finish(race), _finish(distinct)
    assert sorted(code for code, _ in raced) == [0, 3, 3], raced
    assert [o["code"] for _, o in raced if not o["ok"]] == ["TAKE_IDENTITY_EXISTS"] * 2
    assert all(code == 0 and o["ok"] for code, o in others), others
    rows = attempts(muse)
    assert len(rows) == 4, [(a["batch_id"], a["shot_id"]) for a in rows]
    identities = [(a["shot_id"], a["shot_version"], a["take_index"]) for a in rows]
    assert len(set(identities)) == len(identities), "exactly one attempt per take identity"
    assert sum(1 for a in rows if a["shot_id"] == "S012") == 1
    assert {a["shot_id"] for a in rows} == {"S012", "S90", "S91", "S92"}
    LL.read_ledger(muse)   # still a valid file


def test_a_ledger_concurrent_cross_wave_one_wins(muse: Path) -> None:
    """Two waves race for the same shot version with different takes: the second sees the first's PENDING_SEND."""
    procs = [_spawn(payload(muse, [slot(1, take=i + 1, batch=f"w{i}")], batch=f"w{i}", wave=f"wave{i}")) for i in range(4)]
    results = _finish(procs)
    assert sorted(code for code, _ in results) == [0, 3, 3, 3], results
    assert {o["code"] for _, o in results if not o["ok"]} == {"BLOCKED_BY_FILM_LEDGER"}
    assert len(attempts(muse)) == 1


def test_a_busy_lock_answers_error_and_writes_nothing(muse: Path) -> None:
    with LL.film_ledger_lock(muse):
        out = LL.record_attempts(payload(muse), lock_timeout_s=0.2)
    assert (out["ok"], out["code"]) == (False, "ERROR")
    assert not (muse / LL.LEDGER_NAME).exists()


# ---- end to end through the Muse bridge --------------------------------------------------------------------------------
def test_a_e2e_through_the_muse_bridge(muse: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from muse_studio.core import broker_bridge as bb
    monkeypatch.setenv("PYTHONPATH", str(SRC))
    monkeypatch.setenv("PYTHONIOENCODING", "utf-8")
    first = bb.record_attempt(payload(muse, [slot(1), slot(2, take=2)]), timeout_s=60)
    assert first.outcome is bb.Outcome.OK and first.code == "OK", first
    assert [r["slot_id"] for r in first.data["recorded"]] == ["b1_slot1", "b1_slot2"]
    assert len(attempts(muse)) == 2

    again = bb.record_attempt(payload(muse, [slot(1, batch="b2")], batch="b2"), timeout_s=60)
    assert again.outcome is bb.Outcome.REFUSED and again.code == "TAKE_IDENTITY_EXISTS", again
    blocked = bb.record_attempt(payload(muse, [slot(1, take=9, batch="b3")], batch="b3", wave="w9"), timeout_s=60)
    assert blocked.outcome is bb.Outcome.REFUSED and blocked.code == "BLOCKED_BY_FILM_LEDGER", blocked
    bad = bb.record_attempt({"muse_film": str(muse)}, timeout_s=60)
    assert bad.outcome is bb.Outcome.REFUSED and bad.code == "USAGE", bad
    assert len(attempts(muse)) == 2

    (muse / LL.LEDGER_NAME).write_text("{broken", encoding="utf-8")
    unreadable = bb.record_attempt(payload(muse, [slot(1, shot="S77", batch="b4")], batch="b4"), timeout_s=60)
    assert unreadable.outcome is bb.Outcome.REFUSED and unreadable.code == "FILM_LEDGER_UNREADABLE", unreadable


def test_a_e2e_bridge_rebind(muse: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from muse_studio.core import broker_bridge as bb
    monkeypatch.setenv("PYTHONPATH", str(SRC))
    old = settled(recorded(muse))
    seed(muse, old)
    ok = bb.record_attempt(payload(muse, [slot(1, batch="b2", rebind={"batch_id": "b0", "request_id": old["request_id"]})],
                                   batch="b2", wave="w2"), timeout_s=60)
    assert ok.outcome is bb.Outcome.OK, ok
    refused = bb.record_attempt(payload(muse, [slot(1, batch="b3", rebind={"batch_id": "b0", "request_id": old["request_id"]})],
                                        batch="b3", wave="w2"), timeout_s=60)
    assert refused.outcome is bb.Outcome.REFUSED and refused.code == "REBIND_REFUSED", refused   # b2 is PENDING_SEND now


def test_a_e2e_bridge_timeout_is_uncertain_not_ok(muse: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The ledger lock is held by someone else: the call times out. The bridge says UNCERTAIN (never OK), so the lane
    presses no Enter and treats the attempt as possibly recorded."""
    from muse_studio.core import broker_bridge as bb
    monkeypatch.setenv("PYTHONPATH", str(SRC))
    with LL.film_ledger_lock(muse):
        res = bb.record_attempt(payload(muse), timeout_s=3)
    assert res.outcome is bb.Outcome.UNCERTAIN and not res.ok, res
    assert not (muse / LL.LEDGER_NAME).exists()
