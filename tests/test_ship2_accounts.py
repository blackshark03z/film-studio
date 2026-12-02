"""WP ship2-readiness W4 (D19, D33, D34): ``lane accounts onboard`` takes a Muse Studio account to ACTIVE in the lease
pool only after a cookie login, a finished onboarding and a fresh usage probe; a never-probed account counts as stale.
Fixtures only: both Muse child processes are faked."""
from __future__ import annotations

import json
import math
import sqlite3

import pytest

from film_pipeline.agentic import broker as B
from film_pipeline.agentic import lane_accounts as LA
from film_pipeline.agentic import lane_autopilot as AP


class Muse:
    """The two Muse child processes: the read-only usage probe and ``accounts-onboard``."""

    def __init__(self, *ids, status="READY", onboarding="answered", rc=0, weekly=80.0, fresh=True):
        self.accounts = {i: {"account_id": i, "status": "UNVERIFIED", "weekly_remaining_pct": None,
                             "bonus_remaining_pct": None, "probed_at": None} for i in ids}
        self.status, self.onboarding, self.rc, self.weekly, self.fresh = status, onboarding, rc, weekly, fresh
        self.logins: list[str] = []

    def __call__(self, argv):
        if "muse_studio.lane" in argv:
            return 0, json.dumps(list(self.accounts.values()), indent=2)
        assert argv[argv.index("-m") + 1:][:2] == ["muse_studio.cli", "accounts-onboard"]
        aid = argv[-1]
        self.logins.append(aid)
        if self.fresh:
            self.accounts[aid].update(weekly_remaining_pct=self.weekly, probed_at=f"t{len(self.logins)}")
        return self.rc, "[*] noise\n" + json.dumps({"account_id": aid, "status": self.status, "code": "",
                                                    "onboarding": self.onboarding})


def _rows(db):
    with sqlite3.connect(db) as conn:
        conn.row_factory = sqlite3.Row
        return {r["account_id"]: dict(r) for r in conn.execute("SELECT * FROM accounts")}


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "lease_pool.sqlite3"
    B.Broker(path)
    return path


def _go(db, muse, ids=(), **kw):
    return LA.onboard(list(ids), broker_db=db, run=muse, **kw)


def test_a_new_account_is_registered_probed_and_activated(db):
    muse = Muse("acc-1")
    out, code = _go(db, muse, ["acc-1"])
    assert code == 0 and out["accounts"][0]["result"] == "ONBOARDED", out
    row = _rows(db)["acc-1"]
    assert (row["status"], row["provider"], row["quota_mode"], row["weekly_remaining_pct"]) == \
        ("ACTIVE", "muse", "probed", 80.0)
    assert row["probed_at"] is not None and json.loads(row["slots"]) == {"stills": 4, "video": 6}


@pytest.mark.parametrize("muse", [
    Muse("acc-1", status="ERROR", onboarding="pending", rc=1),
    Muse("acc-1", status="READY", onboarding="pending"),
    Muse("acc-1", status="ERROR", onboarding="unknown", rc=1),
    Muse("acc-1", status="READY", onboarding="unknown"),
    Muse("acc-1", fresh=False),
], ids=["pending", "ready_but_pending", "login_failed", "state_unknown", "no_fresh_probe"])
def test_an_unproven_account_is_never_active(db, muse):
    out, code = _go(db, muse, ["acc-1"])
    assert code == 1 and out["accounts"][0]["result"] == "FAILED", out
    assert "acc-1" not in _rows(db)


def test_a_pending_onboarding_takes_an_active_row_out(db):
    B.Broker(db).register_account("acc-1", status="ACTIVE", **LA.NEW_ACCOUNT)
    out, _ = _go(db, Muse("acc-1", status="ERROR", onboarding="pending", rc=1), ["acc-1"])
    assert out["accounts"][0]["reason"].startswith("ONBOARDING_PENDING")
    assert _rows(db)["acc-1"]["status"] == "NEEDS_LOGIN"


def test_all_new_takes_only_unregistered_never_probed_and_needs_login_accounts(db):
    broker = B.Broker(db)
    for aid in ("acc-probed", "acc-never", "acc-login", "acc-halted"):
        broker.register_account(aid, status="ACTIVE", **LA.NEW_ACCOUNT)
    for aid in ("acc-probed", "acc-login"):
        broker.record_probe(aid, 50.0)
    broker.set_state("acc-login", "NEEDS_LOGIN", by="agent:test", reason="expired")
    broker.set_state("acc-halted", "HALTED", by="agent:test", reason="owner stop")
    muse = Muse("acc-probed", "acc-never", "acc-login", "acc-halted", "acc-new")
    out, code = _go(db, muse, all_new=True)
    assert code == 0, out
    assert muse.logins == ["acc-login", "acc-never", "acc-new"]
    rows = _rows(db)
    assert {a: rows[a]["status"] for a in muse.logins} == dict.fromkeys(muse.logins, "ACTIVE")
    assert rows["acc-halted"]["status"] == "HALTED"
    named, _ = _go(db, muse, ["acc-halted"])
    assert named["accounts"][0]["result"] == "SKIPPED" and "acc-halted" not in muse.logins


def test_a_blocked_login_stops_the_run_and_quarantines(db):
    B.Broker(db).register_account("acc-1", status="ACTIVE", **LA.NEW_ACCOUNT)
    muse = Muse("acc-1", "acc-2", status="BLOCKED", rc=LA.EXIT_HALTED, fresh=False)
    out, code = _go(db, muse, ["acc-1", "acc-2"])
    assert code == 3 and out["code"] == "PRODUCTION_HALT", out
    assert muse.logins == ["acc-1"] and _rows(db)["acc-1"]["status"] == "COOLDOWN_QUARANTINE"
    again, code = _go(db, muse, ["acc-2"])
    assert code == 3 and muse.logins == ["acc-1"], again


def test_unreadable_account_store_and_usage(db):
    out, code = _go(db, lambda argv: (1, ""), ["acc-1"])
    assert code == 3 and out["code"] == "ACCOUNTS_UNREADABLE"
    assert _go(db, Muse("acc-1"))[1] == 2                      # neither ids nor --all-new
    assert _go(db, Muse("acc-1"), ["acc-1"], all_new=True)[1] == 2


def test_a_never_probed_account_is_stale(db):
    broker = B.Broker(db)
    broker.register_account("acc-never", status="ACTIVE", **LA.NEW_ACCOUNT)
    broker.register_account("flow", 100.0)
    age = AP._default_probe_age(str(db))
    assert age("acc-never") == math.inf and age("flow") is None and age("missing") is None
    broker.record_probe("acc-never", 10.0)
    assert 0.0 <= age("acc-never") < 60.0


def test_the_autopilot_probes_a_never_probed_account_once_per_interval(tmp_path, monkeypatch):
    calls: list[tuple[str, str]] = []
    clock = [1000.0]
    ctx = AP.Ctx.__new__(AP.Ctx)
    ctx.base = {"accounts": ["acc-never"], "env": {"AFP_PACING_REPROBE_V1": "0"}, "reprobe_parallel": False}
    ctx.st, ctx.now, ctx.save = {}, lambda: clock[0], lambda: None
    ctx._probe_age = lambda a: math.inf
    ctx._reprobe = lambda a, why: calls.append((a, why)) or "retire:login failed"
    ctx._stale_probe()
    ctx._stale_probe()
    assert calls == [("acc-never", "the account was never probed")]
    clock[0] += AP.NEVER_PROBED_RETRY_S + 1
    ctx._stale_probe()
    assert len(calls) == 2
