"""``afp-film lane accounts onboard`` (ship2-readiness W4): one step from "added in Muse Studio" to ACTIVE in the lease
pool. For each account: Muse's cookie-only login check and onboarding (``muse_studio.cli accounts-onboard``: no
password, no mail code), then Muse's usage probe, then the broker: register, record the probe, ACTIVE. An account is
never ACTIVE before a fresh usage probe, nor while its Muse onboarding is ``pending``. Quarantined, halted, leased and
non-Muse rows are left alone. A blocked login (CAPTCHA / verification) stops the whole run.

This package never imports ``muse_studio``: both Muse steps run as child processes. Output names account ids only."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Sequence

from film_pipeline.agentic import broker_api
from film_pipeline.agentic.broker import _HELD
from film_pipeline.agentic.lane_intake import _child_env

ONBOARD_TIMEOUT_S = 600.0
EXIT_HALTED = 4                      # muse_studio.core.send_halt.HALTED_EXIT_CODE
BY = "agent:lane-onboard"
# a new row of the lease pool (one Muse account added in Muse Studio)
NEW_ACCOUNT = {"provider": "muse", "credits": 0.0, "slots": {"stills": 4, "video": 6}, "quota_mode": "probed",
               "quota_unit": "muse_requests", "daily_video_cap": 100000.0, "probe_max_age_s": 21600.0,
               "reserve_pct": 10.0}
LEFT_ALONE = ("COOLDOWN_QUARANTINE", "HALTED")

Runner = Callable[[Sequence[str]], "tuple[int, str]"]


def _run(argv: Sequence[str]) -> "tuple[int, str]":
    """A Muse child process; ``(-1, "")`` when it cannot run. Its output is parsed, never stored (it is Muse's log)."""
    try:
        proc = subprocess.run(list(argv), stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=ONBOARD_TIMEOUT_S, check=False, env=_child_env())
    except (OSError, subprocess.SubprocessError):
        return -1, ""
    return proc.returncode, proc.stdout


def _halt_reason() -> str:
    try:
        from film_pipeline.production.halt import stop_signals
        code, reason = stop_signals()
    except Exception as exc:   # noqa: BLE001 - a halt that cannot be read stops logins
        return f"the halt state cannot be read ({type(exc).__name__})"
    return f"{code}: {reason}"[:300] if code else ""


def _probe_rows(run: Runner) -> "dict[str, dict[str, Any]] | None":
    rc, out = run([sys.executable, "-m", "muse_studio.lane", "accounts", "--json"])
    try:
        rows = json.loads(out) if rc == 0 else None
    except ValueError:
        return None
    if not isinstance(rows, list):
        return None
    return {r["account_id"]: r for r in rows if isinstance(r, dict) and isinstance(r.get("account_id"), str)}


def _last_object(out: str) -> dict[str, Any]:
    for line in reversed(out.splitlines()):
        if line.startswith("{"):
            try:
                doc = json.loads(line)
            except ValueError:
                return {}
            return doc if isinstance(doc, dict) else {}
    return {}


def _pool(db: "str | Path | None") -> "tuple[dict[str, dict[str, Any]], set[str]]":
    """``(rows by account id, account ids with a live lease)`` of the lease pool."""
    broker = broker_api._broker(db)
    with broker.transaction() as conn:
        rows = {r["account_id"]: dict(r) for r in conn.execute("SELECT * FROM accounts")}
        busy = {r["account_id"] for r in conn.execute(
            "SELECT DISTINCT account_id FROM leases WHERE state IN (?, ?)", _HELD)}
    return rows, busy


def _is_new(row: "dict[str, Any] | None") -> bool:
    return row is None or (row["provider"] == "muse"
                           and (row["probed_at"] is None or row["status"] == "NEEDS_LOGIN"))


def _number(value: Any) -> "float | None":
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _onboard_one(aid: str, before: "dict[str, Any]", db: "str | Path | None", run: Runner) -> dict[str, Any]:
    rows, busy = _pool(db)
    row = rows.get(aid)

    def done(result: str, why: str = "", **extra: Any) -> dict[str, Any]:
        return {"account_id": aid, "result": result, "reason": why, **extra}

    if row is not None and row["provider"] != "muse":
        return done("SKIPPED", "not a Muse account in the lease pool")
    if row is not None and row["status"] in LEFT_ALONE:
        return done("SKIPPED", f"the lease pool holds it {row['status']}: only an operator returns it")
    if aid in busy:
        return done("SKIPPED", "it holds a live lease")
    rc, out = run([sys.executable, "-m", "muse_studio.cli", "accounts-onboard", "--account-id", aid])
    seen = _last_object(out)
    if rc == EXIT_HALTED or seen.get("status") == "BLOCKED":
        if row is not None:
            broker_api._broker(db).account_warning(aid, "onboarding login was blocked", source=BY)
        return done("BLOCKED", "the login met a CAPTCHA or verification page: everything stops")
    if seen.get("status") == "SKIPPED":
        return done("SKIPPED", str(seen.get("code") or "Muse skipped it")[:80])
    onboarding = str(seen.get("onboarding") or "unknown")
    if onboarding == "pending":
        if row is not None and row["status"] == "ACTIVE":
            broker_api._broker(db).set_state(aid, "NEEDS_LOGIN", by=BY, reason="Muse onboarding is pending")
        return done("FAILED", "ONBOARDING_PENDING: a Muse onboarding question has no accepted answer")
    if rc != 0 or seen.get("status") not in ("READY", "COOLDOWN") or onboarding not in ("none", "answered"):
        return done("FAILED", f"login check: {str(seen.get('code') or seen.get('status') or f'exit {rc}')[:80]}")
    after = (_probe_rows(run) or {}).get(aid) or {}
    weekly, bonus = _number(after.get("weekly_remaining_pct")), _number(after.get("bonus_remaining_pct"))
    if weekly is None or not after.get("probed_at") or after.get("probed_at") == before.get("probed_at"):
        return done("FAILED", "no fresh usage probe: not activated")
    broker = broker_api._broker(db)
    if row is None:   # not admissible until the probe is recorded
        broker.register_account(aid, status="NEEDS_LOGIN", **NEW_ACCOUNT)
    broker.record_probe(aid, weekly, bonus_remaining_pct=bonus)
    if row is None or row["status"] != "ACTIVE":
        broker.set_state(aid, "ACTIVE", by=BY, reason="cookie login, onboarding and usage probe passed")
    return done("ONBOARDED", weekly_remaining_pct=weekly, bonus_remaining_pct=bonus)


def onboard(account_ids: Sequence[str] = (), *, all_new: bool = False, broker_db: "str | Path | None" = None,
            run: "Runner | None" = None) -> "tuple[dict[str, Any], int]":
    """Onboard the named accounts, or (``all_new``) every Muse Studio account that is not in the lease pool, was never
    probed or needs a login. Returns ``(summary, exit code)``: 0 all done, 1 some failed, 3 refused or halted."""
    run = run or _run
    if bool(account_ids) == all_new:
        return {"ok": False, "code": "USAGE", "reason": "name account ids, or --all-new (not both)"}, 2
    why = _halt_reason()
    if why:
        return {"ok": False, "code": "PRODUCTION_HALT", "reason": why, "accounts": []}, 3
    known = _probe_rows(run)
    if known is None:
        return {"ok": False, "code": "ACCOUNTS_UNREADABLE", "reason": "Muse's account probe cannot be read"}, 3
    targets = list(dict.fromkeys(account_ids))
    if all_new:
        rows, _busy = _pool(broker_db)
        targets = [aid for aid in sorted(known) if _is_new(rows.get(aid))]
    results: list[dict[str, Any]] = []
    for aid in targets:
        why = _halt_reason()
        if why:
            return {"ok": False, "code": "PRODUCTION_HALT", "reason": why, "accounts": results}, 3
        if aid not in known:
            results.append({"account_id": aid, "result": "FAILED", "reason": "not in Muse Studio's account store"})
            continue
        try:
            results.append(_onboard_one(aid, known[aid], broker_db, run))
        except Exception as exc:   # noqa: BLE001 - one account's fault never strands the others
            results.append({"account_id": aid, "result": "FAILED", "reason": type(exc).__name__})
        if results[-1]["result"] == "BLOCKED":
            return {"ok": False, "code": "PRODUCTION_HALT", "reason": results[-1]["reason"], "accounts": results}, 3
    failed = [r for r in results if r["result"] == "FAILED"]
    return {"ok": not failed, "code": "OK" if not failed else "SOME_FAILED", "reason": "", "accounts": results}, \
        (1 if failed else 0)
