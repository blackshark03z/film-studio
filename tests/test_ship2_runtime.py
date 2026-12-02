"""WP ship2-readiness W6 (D23): a fault of the run itself (runtime tree, interpreter, browsers) stops the run once with
STOP_RUNTIME; nothing is flagged and an unsent item is not charged. Fixtures only (fake runner and fake autopilot
world)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from film_pipeline.agentic import lane_autopilot as AP  # noqa: E402
from film_pipeline.agentic import lane_runner as LR  # noqa: E402
from test_lane_runner import Fake, make_plan, run, wave  # noqa: E402
from test_s1_autopilot import World, _no_real_probe_db  # noqa: E402,F401
from test_so2_inrun_judge import _env, _still_world, sheets  # noqa: E402,F401

REFUSAL = "RUNTIME_MANIFEST_MISMATCH: source_sha256 differs from the manifest of studio-rt-x"


@pytest.mark.parametrize("rc, texts, found", [
    (7, ("", REFUSAL + "\n"), True),
    (7, ("EXIT\nRUNTIME_DATA_NOT_MIGRATED: no marker",), True),
    (1, ("Traceback (most recent call last):\nModuleNotFoundError: No module named 'playwright'",), True),
    (1, ("playwright._impl._errors.Error: BrowserType.launch: Executable doesn't exist at C:\\b\\chrome.exe",), True),
    (3, (json.dumps({"ok": False, "code": "RUNTIME_UNAVAILABLE", "reason": "manifest unreadable"}),), True),
    (0, (REFUSAL,), False),
    (1, (json.dumps({"ok": False, "code": "SPEC", "reason": "KF_LEAD_FACE_WEAK: S516"}),), False),
    (1, ("the shot text mentions RUNTIME_MANIFEST_MISMATCH in a sentence",), False),
    (7, ("",), False),
])
def test_runtime_fault_text(rc, texts, found):
    assert bool(LR.runtime_fault(rc, *texts)) is found


class Refusing(Fake):
    """``muse_studio.cli`` (spec) exits 7 with the refusal on stderr only, as the runtime bootstrap does."""

    def __call__(self, argv, cwd, env, stdin_text, err_path):
        if list(argv)[2] == "muse_studio.cli":
            self.calls.append({"mod": "muse_studio.cli", "verb": "", "sub": "", "argv": list(argv)})
            Path(err_path).write_bytes((REFUSAL + "\r\n").encode())
            return 7, ""
        return super().__call__(argv, cwd, env, stdin_text, err_path)


@pytest.mark.parametrize("prune", [False, True])
def test_the_runner_stops_once_at_a_refused_spec_and_takes_no_lease(tmp_path, prune):
    fake = Refusing()
    out = run(make_plan(tmp_path, [wave("w1"), wave("w2"), wave("w3")], accounts=("A",), spec_prune=prune), fake)
    assert out["stop_reason"].startswith("RUNTIME_FAULT: spec") and "MANIFEST_MISMATCH" in out["stop_reason"], out
    assert {w["state"] for w in out["waves"].values()} == {"NOT_RUN"}, out["waves"]
    assert not fake.of("acquire") and len(fake.calls) == 1


class Unavailable(Fake):
    def __call__(self, argv, cwd, env, stdin_text, err_path):
        if list(argv)[3:5] == ["lane", "prepare"]:
            return 3, json.dumps({"ok": False, "code": "RUNTIME_UNAVAILABLE", "reason": "manifest unreadable"})
        return super().__call__(argv, cwd, env, stdin_text, err_path)


def test_the_runner_releases_the_lease_and_charges_nothing_at_a_refused_prepare(tmp_path):
    fake = Unavailable()
    out = run(make_plan(tmp_path, [wave("w1"), wave("w2")], accounts=("A",)), fake)
    assert out["stop_reason"].startswith("RUNTIME_FAULT: prepare"), out
    assert {w["state"] for w in out["waves"].values()} == {"NOT_RUN"} and len(fake.of("release")) == 1
    assert not fake.of("pool_runner")


def _items(w):
    st = w.state()
    return {**st["stills"], **st["video"]}


def _nothing_flagged(w):
    assert {i["status"] for i in _items(w).values()} <= {"PENDING", "PASS"}, _items(w)


def test_a_runner_runtime_stop_is_one_stop_with_every_item_refunded(tmp_path):
    w = World(tmp_path, stills=("S1", "S2"), video=("V1",), needs={"V1": []})
    w.stop_reason = f"RUNTIME_FAULT: spec: {REFUSAL}"
    out, code = w.go()
    assert out["code"] == "STOP_RUNTIME" and code != 0, out
    _nothing_flagged(w)
    assert {i["attempts"] for i in _items(w).values()} == {0} and len(w.rounds) == 1


def _refuse(w, verb):
    plain = w.muse_cmd

    def muse_cmd(argv):
        if verb in argv:
            return 7, REFUSAL
        return plain(argv)
    w.muse_cmd = muse_cmd
    return lambda: setattr(w, "muse_cmd", plain)


def test_a_refused_promote_is_owed_not_flagged_and_never_resent(tmp_path):
    w = World(tmp_path, stills=("S1", "S2"), video=("V1",), needs={"V1": ["S1"]})
    undo = _refuse(w, "promote")
    out, _ = w.go()
    assert out["code"] == "STOP_RUNTIME", out
    _nothing_flagged(w)
    st = w.state()
    assert st["stills"]["S1"]["promote_owed"]["verdict"] == "PASS"
    sends = len(w.sent)
    out, _ = w.go()                       # still broken: stops again without a send
    assert out["code"] == "STOP_RUNTIME" and len(w.sent) == sends, out
    _nothing_flagged(w)
    undo()
    out, _ = w.go()
    assert out["code"] == "DONE", out
    assert sum("S1" in s["wave"]["ids"] for s in w.sent) == 1   # promoted from the take it already had
    assert "promote_owed" not in w.state()["stills"]["S1"]


def test_a_refused_final_audit_flags_nothing(tmp_path):
    w = World(tmp_path, stills=("S1",), video=("V1",))
    _refuse(w, "qc-audit")
    out, _ = w.go()
    assert out["code"] == "STOP_RUNTIME", out
    assert {i["status"] for i in _items(w).values()} == {"PASS"}


def test_a_judged_still_whose_promote_is_refused_is_not_booked_and_is_applied_next_run(tmp_path, monkeypatch, sheets):
    w = _still_world(tmp_path, monkeypatch)
    undo = _refuse(w, "promote")
    out, _ = w.go()
    assert out["code"] == "STOP_RUNTIME", out
    assert w.state()["stills"]["S1"]["status"] == "FLAGGED" and not w.state().get("judge"), w.state()["stills"]["S1"]
    assert w.state()["video"]["V1"]["status"] == "PENDING", w.state()["video"]["V1"]   # nothing flagged behind it
    undo()
    w.go()
    assert w.state()["stills"]["S1"]["status"] == "PASS", w.state()["stills"]["S1"]


def test_a_take_judge_that_cannot_run_ends_the_run_as_a_runtime_stop(tmp_path, monkeypatch, sheets):
    w = _still_world(tmp_path, monkeypatch)
    monkeypatch.setattr(AP.Ctx, "_judge_takes", lambda self: setattr(self, "run_fault", "RUNTIME_FAULT: judge: x"))
    out, _ = w.go()
    assert out["code"] == "STOP_RUNTIME", out


@pytest.mark.parametrize("over, env, why", [
    ({"python": "Z:/no/such/python.exe"}, {}, "spec python"),
    ({}, {"PLAYWRIGHT_BROWSERS_PATH": "Z:/no/such/browsers"}, "PLAYWRIGHT_BROWSERS_PATH"),
])
def test_a_missing_interpreter_or_browser_directory_stops_before_any_send(tmp_path, monkeypatch, over, env, why):
    monkeypatch.delenv("STUDIO_RUNTIME_MANIFEST", raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    w = World(tmp_path, **over)
    out, _ = w.go()
    assert out["code"] == "STOP_RUNTIME" and why in out.get("reason", w.state()["stop_reason"]), out
    assert not w.sent and not w.muse_calls
    _nothing_flagged(w)
