"""I2 (b): the Muse session id of a sent batch, found through read-only page RPC and recorded as an informational pointer
in the dispatch receipt and the job-dir ledger (docs/muse/I2_NOTES.md s2.2). No browser, no network."""
from __future__ import annotations

import asyncio
import inspect
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from muse_studio.core import headless_muse_client as H
from muse_studio.core import lane_producer as lp
from muse_studio.core import muse_rpc
from muse_studio.tests.test_lane_broker_gate import entered, real
from muse_studio.tests.test_round_a_lane_muse import Env, env, result_of  # noqa: F401  (fixture)

BATCH = "4eec157c266a"
HANDOFF = f"{BATCH}_handoff.zip"
T0 = 1_764_000_000.0


def sess(sid: str, snippet: str, created_s: float = T0 + 5) -> Dict[str, Any]:
    return {"session_id": sid, "snippet": snippet, "created_at_ms": int(created_s * 1000), "status": "idle"}


def hist(*names: str, role: str = "user") -> Dict[str, Any]:
    return {"chat_events": [{"role": role, "payload": {"metadata": {"attachments": [{"filename": n} for n in names]}}}]}


class FakePage:
    """Answers the module's page script like the Muse gateway would; records each RPC method asked for."""

    def __init__(self, sessions: Any = None, histories: Optional[Dict[str, Any]] = None, *,
                 unavailable: bool = False, raises: Optional[BaseException] = None) -> None:
        self.sessions, self.histories = sessions if sessions is not None else [], histories or {}
        self.unavailable, self.raises = unavailable, raises
        self.calls: List[str] = []

    async def evaluate(self, script: str, arg: Any) -> Any:
        method, params, _ms = arg
        self.calls.append(method)
        if self.raises:
            raise self.raises
        if self.unavailable:
            return {"__muse_rpc_unavailable": True}
        if method == "sessions.list":
            return {"value": {"sessions": self.sessions}}
        if method == "chat.history":
            return {"value": self.histories.get(params["session_id"], {"chat_events": []})}
        raise AssertionError(f"unexpected method {method}")


def run(coro: Any) -> Any:
    return asyncio.run(coro)


def find(page: FakePage, **kw: Any) -> Optional[str]:
    kw.setdefault("batch_id", BATCH)
    kw.setdefault("handoff_zip", HANDOFF)
    kw.setdefault("submitted_epoch", T0)
    return run(muse_rpc.find_batch_session(page, **kw))


# ---- the allowlist -------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("method", ["fs.raw", "chat.send", "sessions.delete", "chat.cancel", ""])
def test_a_method_outside_the_allowlist_never_reaches_the_page(method: str) -> None:
    page = FakePage()
    with pytest.raises(muse_rpc.MuseRpcError):
        run(muse_rpc.rpc_read(page, method, {}))
    assert page.calls == []


def test_the_page_script_allowlist_is_the_python_one_and_names_no_write_method() -> None:
    js_allowed = re.search(r"const ALLOWED = \[([^\]]*)\]", muse_rpc._RPC_JS).group(1)
    assert set(re.findall(r"'([^']+)'", js_allowed)) == set(muse_rpc.READ_METHODS) == {"sessions.list", "chat.history"}
    src = inspect.getsource(muse_rpc)
    literals = set(re.findall(r"['\"]([a-z_]+\.[a-z_]+)['\"]", src))
    assert literals <= {"sessions.list", "chat.history", "fs.raw"}, literals   # fs.raw: the read primitive only


def test_no_runtime_and_a_page_error_are_rpc_errors() -> None:
    with pytest.raises(muse_rpc.MuseRpcError):
        run(muse_rpc.rpc_read(FakePage(unavailable=True), "sessions.list", {}))
    with pytest.raises(muse_rpc.MuseRpcError):
        run(muse_rpc.rpc_read(FakePage(raises=RuntimeError("boom")), "sessions.list", {}))


# ---- find_batch_session ----------------------------------------------------------------------------------------------------
RELAY = f"AFP MUSE BATCH REQUEST {BATCH} please render"


def test_exactly_one_confirmed_session_is_returned() -> None:
    page = FakePage([sess("s_a", RELAY), sess("s_other", "something else")], {"s_a": hist(HANDOFF)})
    assert find(page) == "s_a"
    assert page.calls == ["sessions.list", "chat.history"]     # only the candidate's history is read


def test_two_confirmed_sessions_are_refused() -> None:
    page = FakePage([sess("s_a", RELAY), sess("s_b", RELAY)], {"s_a": hist(HANDOFF), "s_b": hist(HANDOFF)})
    assert find(page) is None


def test_a_candidate_whose_upload_is_another_zip_is_not_confirmed() -> None:
    page = FakePage([sess("s_a", RELAY)], {"s_a": hist("aaaaaaaaaaaa_handoff.zip")})
    assert find(page) is None


def test_an_assistant_file_with_the_handoff_name_does_not_confirm() -> None:
    page = FakePage([sess("s_a", RELAY)], {"s_a": hist(HANDOFF, role="assistant")})
    assert find(page) is None


def test_a_session_created_before_the_send_is_not_a_candidate() -> None:
    page = FakePage([sess("s_old", RELAY, created_s=T0 - 3600)], {"s_old": hist(HANDOFF)})
    assert find(page) is None and page.calls == ["sessions.list"]


def test_a_batch_id_inside_a_longer_token_is_not_a_match() -> None:
    page = FakePage([sess("s_a", f"AFP MUSE BATCH REQUEST x{BATCH}9")], {"s_a": hist(HANDOFF)})
    assert find(page) is None and page.calls == ["sessions.list"]


def test_too_many_look_alikes_are_refused_without_reading_them() -> None:
    page = FakePage([sess(f"s_{i}", RELAY) for i in range(5)], {f"s_{i}": hist(HANDOFF) for i in range(5)})
    assert find(page) is None and page.calls == ["sessions.list"]


def test_an_unsafe_session_id_is_ignored() -> None:
    page = FakePage([sess("../etc/x y", RELAY)], {"../etc/x y": hist(HANDOFF)})
    assert find(page) is None


def test_no_handoff_name_means_no_lookup_at_all() -> None:
    page = FakePage([sess("s_a", RELAY)], {"s_a": hist(HANDOFF)})
    assert find(page, handoff_zip="") is None and page.calls == []


def test_an_unexpected_listing_shape_is_an_rpc_error() -> None:
    page = FakePage(sessions="nope")
    page.sessions = "nope"
    with pytest.raises(muse_rpc.MuseRpcError):
        find(page)


# ---- the client: capture into the dispatch receipt ---------------------------------------------------------------------
def receipt_for(tmp: Path) -> Dict[str, Any]:
    rec = {"schema": "muse_dispatch_receipt/v1", "account_id": "acc_x", "handoff_zip": HANDOFF,
           "expected_result_zip": f"{BATCH}_result.zip", "submitted_at": "", "submitted_epoch": T0, "chat_url": ""}
    assert H.write_dispatch_receipt(tmp, rec)
    return dict(rec)


def test_capture_writes_the_session_into_the_receipt(tmp_path: Path) -> None:
    rec = receipt_for(tmp_path)
    page = FakePage([sess("s_a", RELAY)], {"s_a": hist(HANDOFF)})
    assert run(H.HeadlessMuseClient._capture_session_id(page, rec, tmp_path / f"{BATCH}_result.zip")) is True
    on_disk = H.read_dispatch_receipt(tmp_path)
    assert on_disk["muse_session_id"] == "s_a" and on_disk["muse_session_source"] == "sessions.list"
    assert on_disk["handoff_zip"] == HANDOFF and on_disk["submitted_epoch"] == T0


@pytest.mark.parametrize("page", [FakePage([sess("s_a", RELAY)], {}),                   # not confirmed
                                  FakePage(unavailable=True),                            # no runtime
                                  FakePage(raises=RuntimeError("page crashed"))])        # a page error
def test_capture_miss_or_failure_writes_nothing_and_never_raises(tmp_path: Path, page: FakePage) -> None:
    rec = receipt_for(tmp_path)
    before = (tmp_path / H.DISPATCH_RECEIPT_NAME).read_bytes()
    assert run(H.HeadlessMuseClient._capture_session_id(page, rec, tmp_path / f"{BATCH}_result.zip")) is False
    assert (tmp_path / H.DISPATCH_RECEIPT_NAME).read_bytes() == before and "muse_session_id" not in rec


@pytest.mark.parametrize("name,batch", [(f"{BATCH}_result.zip", BATCH), (f"{BATCH}_kf_result.zip", BATCH),
                                        ("ab_cd_result.zip", "ab_cd"), ("result.zip", ""), ("x.mp4", "")])
def test_batch_id_of_result_zip(name: str, batch: str) -> None:
    assert H.batch_id_of_result_zip(name) == batch


# ---- the engine: the job-dir ledger carries the pointer ------------------------------------------------------------------
def ledger(env: Env, req: dict) -> List[dict]:
    return json.loads((env.job_dir(req) / lp.LEDGER_NAME).read_text(encoding="utf-8"))["entries"]


def test_a_result_run_stamps_every_ledger_entry(env: Env, monkeypatch: Any) -> None:
    monkeypatch.setenv("LANE_TEST_SESSION", "s_live_01")
    req, run_ = real(env, monkeypatch)
    assert run_.code == 0, run_.out + run_.err
    entries = ledger(env, req)
    assert [e["status"] for e in entries] == ["RESOLVED", "RESOLVED"]
    assert [e.get("muse_session_id") for e in entries] == ["s_live_01", "s_live_01"]
    assert not any(e.get("muse_session_id_conflict") for e in entries)
    assert all(c["custody"] == "RESULT" for c in result_of(env, req)["children"])


def test_an_ambiguous_send_keeps_the_pointer_and_the_custody(env: Env, monkeypatch: Any) -> None:
    monkeypatch.setenv("LANE_TEST_SESSION", "s_live_02")
    req, run_ = real(env, monkeypatch, stub="crash_after_enter")
    assert entered(env), run_.out + run_.err
    entries = ledger(env, req)
    assert [e["status"] for e in entries] == ["UNCONFIRMED", "UNCONFIRMED"]
    assert [e.get("muse_session_id") for e in entries] == ["s_live_02", "s_live_02"]
    res = result_of(env, req)
    assert all(c["custody"] == "AMBIGUOUS" and c["reason"] == "SUBMITTED_NO_RESULT" for c in res["children"])
    assert [e.get("muse_session_id") for e in res["unconfirmed_submissions"]] == ["s_live_02", "s_live_02"]


@pytest.mark.parametrize("sid", ["", "bad id/with slash"])
def test_no_or_an_unsafe_session_id_leaves_the_ledger_as_before(env: Env, monkeypatch: Any, sid: str) -> None:
    if sid:
        monkeypatch.setenv("LANE_TEST_SESSION", sid)
    else:
        monkeypatch.delenv("LANE_TEST_SESSION", raising=False)
    req, run_ = real(env, monkeypatch)
    assert run_.code == 0, run_.out + run_.err
    entries = ledger(env, req)
    assert [e["status"] for e in entries] == ["RESOLVED", "RESOLVED"]
    assert not any("muse_session_id" in e or "muse_session_id_conflict" in e for e in entries)
