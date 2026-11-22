"""Round B (A1 follow-up): the Muse bridge must know every code the broker verbs `check`, `mark` and `halt` can emit.

An unknown code is never unsafe (the bridge answers UNCERTAIN and the caller reconciles), but it turns a deterministic
refusal into a needless reconcile. This test reads the real AFP sources with `ast` and fails when a verb can say a code
that `muse_studio.core.broker_bridge._BROKER_CODES` lacks. It does not claim the verbs emit codes that belong to other
verbs (acquire, login-check, allocator-release, lane intake): those are NOT expected here.
"""
from __future__ import annotations

import ast
from pathlib import Path

import film_pipeline
from muse_studio.core import broker_bridge as bb

_PKG = Path(film_pipeline.__file__).resolve().parent


def _tree(rel: str) -> ast.Module:
    path = _PKG / rel
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _func(tree: ast.Module, name: str) -> ast.AST:
    found = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name]
    assert len(found) == 1, f"{name}: expected one definition, found {len(found)}"
    return found[0]


def _str(node: ast.AST | None) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _callee(call: ast.Call) -> str:
    f = call.func
    return f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")


def _codes_in(fn: ast.AST) -> set[str]:
    """String literals a function uses AS A CODE: the first argument of `_no(...)` / `answer(...)` (the second one for
    `answer(go, code, ...)`), a `"code": "X"` dict entry, a `code, reason = "X", ...` assignment and the first element
    of a returned `("X", ...)` tuple."""
    out: set[str] = set()
    for n in ast.walk(fn):
        if isinstance(n, ast.Call):
            name = _callee(n)
            if name == "_no" and n.args and _str(n.args[0]):
                out.add(_str(n.args[0]))
            elif name == "answer" and len(n.args) > 1 and _str(n.args[1]):
                out.add(_str(n.args[1]))
        elif isinstance(n, ast.Dict):
            for k, v in zip(n.keys, n.values):
                if _str(k) == "code" and _str(v):
                    out.add(_str(v))
        elif isinstance(n, ast.Assign) and isinstance(n.value, ast.IfExp) \
                and getattr(n.targets[0], "id", "") == "code":   # `code = "A" if cond else "B"` (see `_guard`)
            out.update(s for s in (_str(n.value.body), _str(n.value.orelse)) if s)
        elif isinstance(n, ast.Assign) and isinstance(n.value, ast.Tuple) and n.value.elts and _str(n.value.elts[0]):
            if isinstance(n.targets[0], ast.Tuple) and getattr(n.targets[0].elts[0], "id", "") == "code":
                out.add(_str(n.value.elts[0]))
        elif isinstance(n, ast.Return) and isinstance(n.value, ast.Tuple) and n.value.elts and _str(n.value.elts[0]):
            out.add(_str(n.value.elts[0]))
    out.discard("")
    return out


def _emittable() -> set[str]:
    api, broker, halt = _tree("agentic/broker_api.py"), _tree("agentic/broker.py"), _tree("production/halt.py")
    codes: set[str] = {"OK"}   # `_ok()`
    for fn in ("check_before_enter", "mark", "halt", "_guard"):   # the verbs and the wrapper that maps exceptions
        codes |= _codes_in(_func(api, fn))
    for fn in ("before_enter", "enter_not_issued", "_owner_refusal"):   # what check/mark delegate to
        codes |= _codes_in(_func(broker, fn))
    codes |= _codes_in(_func(halt, "stop_signals"))
    return codes


def test_scan_is_not_vacuous():
    """If the AFP sources are refactored so the scan finds fewer codes, fail here instead of passing silently."""
    expected = {
        "OK", "NOT_SENT_PROVEN", "USAGE", "ERROR", "NOT_FOUND", "TOKEN_MISMATCH", "ALREADY_SUBMITTING",
        "CHILD_NOT_PREPARING", "CHILD_PAST_ENTER", "LEASE_LOST", "ENTER_NOT_ISSUED_REFUSED", "PRODUCTION_HALT",
        "HALT_PENDING", "STALE_EPOCH", "ACCOUNT_NOT_ACTIVE", "ALLOCATOR_NOT_OWNED", "ALLOCATOR_UNKNOWN",
        "ALREADY_NOT_SENT",
    }
    assert expected <= _emittable(), sorted(expected - _emittable())


def test_bridge_knows_every_code_check_mark_halt_can_emit():
    missing = _emittable() - bb._BROKER_CODES
    assert not missing, f"broker_bridge._BROKER_CODES lacks codes the broker can emit: {sorted(missing)}"


def test_codes_of_other_verbs_are_not_claimed_for_check_mark_halt():
    """The Tech Lead's list (BATCH_INVALID, OWNER_BUSY, ...) belongs to acquire / allocator-release / login-check /
    lane intake. Documented here so nobody adds them to the bridge's broker set 'to be safe'."""
    other = {"BATCH_INVALID", "OWNER_BUSY", "LEDGER_LOCK_BUSY", "FILM_BUSY", "JOB_NOT_ADMITTED", "PROFILE_CLAIMED",
             "LOGIN_REFUSED", "REQUEST_MODIFIED_OR_MISSING", "STAGING_FAILED", "BUDGET_NOT_SET",
             "FILM_BUDGET_UNAVAILABLE"}
    assert not (other & _emittable()), sorted(other & _emittable())
