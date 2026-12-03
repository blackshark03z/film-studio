"""WP SO2 (world_rules.inrun_judge_v1): the in-run judge and the invariant checklist of docs/production/WP_SO2_INRUN_JUDGE.md.

Fakes only (no Muse, no account, no model): the Codex runner is replaced by a scripted function; the judge child and
``promote-take`` run in process; the lane autopilot runs on the World / HWorld fakes of the SO1 tests."""
from __future__ import annotations

import contextlib
import hashlib
import inspect
import io
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

from film_pipeline.agentic import lane_autopilot as AP  # noqa: E402
from muse_studio.core import inrun_judge as J  # noqa: E402
from muse_studio.core import take_chaining as tc  # noqa: E402
from so1_scenario import GOLDEN, GOLDEN_MODES, capture, golden_world  # noqa: E402
from test_so1_inrun_handoff import HWorld  # noqa: E402

ON = {"inrun_handoff_v1": True, "inrun_judge_v1": True}
INC = "DEFECT_IDENTITY_INCONCLUSIVE: identity not measurable for CHAR_A (1 quality samples)"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("AFP_AUTOPILOT_NO_PROBE_CHECK", "1")
    monkeypatch.setenv("AFP_MIN_FREE_GB", "1")


def _sha(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def answer(kind: str, verdict: str = "PASS", value: str = "ok", evidence: str = "same man, same coat") -> str:
    return json.dumps({"verdict": verdict, "checks": {c: value for c in J.CHECKS[kind]}, "evidence": evidence})


def _dummy_sheet(out: Path) -> Path:
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    from PIL import Image   # a real image: the judge never sends a sheet that does not decode
    h = hashlib.sha256(out.name.encode()).digest()
    Image.new("RGB", (32, 18), (h[0], h[1], h[2])).save(out, format="PNG")
    return out


@pytest.fixture
def sheets(monkeypatch):
    """The sheet builders draw from real images / clips; the fakes write a small stand-in sheet instead."""
    def still(still_path, anchors, out):
        return _dummy_sheet(out)

    def take(clip, trim, anchors, out, **kw):
        return _dummy_sheet(out)

    def row(cells, out):
        return _dummy_sheet(out)
    monkeypatch.setattr(J, "still_sheet", still)
    monkeypatch.setattr(J, "take_sheet", take)
    monkeypatch.setattr(J, "row_sheet", row)


# ---- 1. the judge call: a Codex error, timeout or garbage is never a PASS ----------------------------------------------
def _call(tmp_path, runner) -> Dict[str, Any]:
    sheet = _dummy_sheet(tmp_path / "s.jpg")
    return J.judge("still", "S1", sheet, {"card": "c"}, {"kind": "still", "item": "S1", "take_sha256": "a" * 64},
                   runner=runner)


def _raise_timeout(*a, **k):
    raise subprocess.TimeoutExpired("codex", 1)


def _raise_os(*a, **k):
    raise OSError("codex not found")


@pytest.mark.parametrize("runner", [
    lambda *a, **k: None,                                   # codex_text failure (rc != 0, no output)
    _raise_timeout, _raise_os,                              # a runner that raises
    lambda *a, **k: "",
    lambda *a, **k: "I think it is fine.",                  # prose, no JSON
    lambda *a, **k: '{"verdict": "PASS"}',                  # no checks / evidence
    lambda *a, **k: '{"verdict": "MAYBE", "checks": {}, "evidence": "x"}',
    lambda *a, **k: answer("still").replace('"ok"', '"great"', 1),   # a check word outside ok|fail|unclear
    lambda *a, **k: answer("still", evidence=""),
    lambda *a, **k: "Unable to judge. Example only: " + answer("still") + " Do not apply.",   # JSON inside prose
])
def test_codex_error_timeout_or_garbage_is_no_verdict(tmp_path, runner):
    p = _call(tmp_path, runner)
    assert p["status"] == "NO_VERDICT" and p["verdict"] is None
    assert J.bound_ok(p, kind="still", item="S1", take_sha256="a" * 64)[0] is False


def test_a_pass_with_any_check_not_ok_is_a_reject(tmp_path):
    for value in ("unclear", "fail"):
        p = _call(tmp_path, lambda *a, **k: answer("still", value=value))
        assert (p["status"], p["verdict"], p.get("forced_reject")) == ("OK", "REJECT", True)


# ---- 2. the binding re-check ---------------------------------------------------------------------------------------------
_SHEET: Dict[str, Path] = {}


def _prop(kind="identity", item="S1", sha="a" * 64, trim=(0.5, 4.5), verdict="PASS", **bound):
    sheet = _SHEET["path"]
    return {"flag": J.FLAG, "kind": kind, "item": item, "status": "OK", "verdict": verdict, "evidence": "e",
            "checks": {c: "ok" for c in J.CHECKS[kind]}, "judge": {"model": "m", "prompt_sha256": "p" * 64},
            "sheet": str(sheet),
            "bound": {"take_sha256": sha, "trim": list(trim), "sheet_sha256": J.sha256_file(sheet), **bound}}


@pytest.fixture(autouse=True)
def _a_sheet(tmp_path):
    _SHEET["path"] = tmp_path / "evidence_sheet.jpg"
    _SHEET["path"].write_bytes(b"sheet-bytes")
    yield


def test_bound_ok_refuses_every_mismatch():
    ok = dict(kind="identity", item="S1", take_sha256="a" * 64, trim=[0.5, 4.5])
    assert J.bound_ok(_prop(), **ok) == (True, "")
    # a proposal edited on disk: a check not "ok", a forced REJECT, no model, a changed or missing evidence sheet
    assert J.bound_ok({**_prop(), "checks": {"identity": "ok", "stable": "fail", "look": "ok"}}, **ok)[0] is False
    assert J.bound_ok({**_prop(), "checks": {}}, **ok)[0] is False
    assert J.bound_ok({**_prop(), "forced_reject": True}, **ok)[0] is False
    assert J.bound_ok({**_prop(), "judge": {"prompt_sha256": "p" * 64}}, **ok)[0] is False
    good = _prop()
    _SHEET["path"].write_bytes(b"another sheet")
    assert J.bound_ok(good, **ok) == (False, "JUDGE_SHEET_MISMATCH")
    _SHEET["path"].unlink()
    assert J.bound_ok(good, **ok) == (False, "JUDGE_SHEET_MISMATCH")
    _SHEET["path"].write_bytes(b"sheet-bytes")
    assert J.bound_ok(_prop(), **{**ok, "trim": [0.51, 4.49]})[0] is True             # within the trim tolerance
    assert J.bound_ok({**_prop(), "judge": {}}, **ok)[0] is False                    # unsigned: no prompt hash
    assert J.bound_ok(_prop(), **{**ok, "item": "S2"})[0] is False
    assert J.bound_ok(_prop(), **{**ok, "take_sha256": "b" * 64})[0] is False
    assert J.bound_ok(_prop(), **{**ok, "trim": [0.5, 3.0]})[0] is False                # a trim-only change
    assert J.bound_ok(_prop(verdict="REJECT"), **ok)[0] is False
    assert J.bound_ok({**_prop(), "status": "NO_VERDICT"}, **ok)[0] is False
    assert J.bound_ok({**_prop(), "flag": "other"}, **ok)[0] is False
    assert J.bound_ok(_prop(kind="dialogue"), **{**ok, "kind": "dialogue"}) == (False, "JUDGE_ADVISORY_ONLY")


def test_dialogue_is_advisory_only_and_never_releases_a_take():
    assert "dialogue" in J.ADVISORY_KINDS
    assert J.judge_kinds(["DEFECT_DIALOGUE_MISMATCH: WER 0.57"]) == []
    assert J.judge_kinds([INC]) == ["identity"]
    assert J.judge_kinds([INC, "DEFECT_HARD_CUT: x"]) == []          # a real defect next to it is never judged away


# ---- 3. flag OFF: nothing runs, nothing is written -------------------------------------------------------------------
@pytest.mark.parametrize("rules", [None, {}, {"inrun_judge_v1": True}, {"inrun_handoff_v1": True},
                                   {"inrun_judge_v1": "true", "inrun_handoff_v1": True},
                                   {"inrun_judge_v1": 1, "inrun_handoff_v1": True}])
def test_judge_cli_flag_off_creates_no_file(tmp_path, rules, capsys):
    proj = tmp_path / "proj"
    proj.mkdir()
    if rules is not None:
        (proj / "story_bible.json").write_text(json.dumps({"world_rules": rules}), encoding="utf-8")
    before = sorted(p.name for p in tmp_path.rglob("*"))
    still = tmp_path / "s.png"
    rc = J.main(["judge", str(proj), "--kind", "still", "--item", "S1", "--still", str(still),
                 "--out", str(tmp_path / "out" / "x.json")])
    assert rc == 1 and json.loads(capsys.readouterr().out)["code"] == "JUDGE_FLAG_OFF"
    assert sorted(p.name for p in tmp_path.rglob("*")) == before


@pytest.mark.parametrize("mode", GOLDEN_MODES)
@pytest.mark.parametrize("flags", [{"inrun_judge_v1": True}, {"inrun_judge_v1": True, "inrun_handoff_v1": "true"}])
def test_autopilot_judge_without_its_handoff_flag_is_byte_identical_to_the_golden(tmp_path, mode, flags):
    w = golden_world(tmp_path, mode, flags)
    got = capture(w, w.go())
    assert got == json.loads(GOLDEN.read_text(encoding="utf-8"))[mode]
    assert not (w.film / "_autopilot" / "r1" / "judge").exists()
    assert not (w.film / "_autopilot" / "r1" / "judge.jsonl").exists()


# ---- the autopilot world -------------------------------------------------------------------------------------------
class JWorld(HWorld):
    """HWorld + the judge child run in process (scripted Codex) + a fake ``promote-take --judge-proposal``."""

    def __init__(self, tmp: Path, monkeypatch, **kw: Any) -> None:
        super().__init__(tmp, monkeypatch, **kw)
        self.codex: Callable[..., Optional[str]] = lambda prompt, image=None, timeout=0: answer(self._kind(prompt))
        self.codex_calls: List[str] = []
        self.after_judge: Optional[Callable[[List[str]], None]] = None
        self.promote_takes: List[List[str]] = []
        self.promote_take_result: Optional[Dict[str, Any]] = None
        self.promote_sha: Dict[str, str] = {}
        self.takes: Dict[str, Path] = {}
        self.kill_promote: Optional[str] = None
        self.kill_promote_take = False
        monkeypatch.setattr(tc, "codex_text", self._codex)

    @staticmethod
    def _kind(prompt: str) -> str:
        for k in J.KINDS:
            if all(f'"{c}"' in prompt for c in J.CHECKS[k]):
                return k
        return "still"

    def _codex(self, prompt, image=None, timeout=0, **_kw):
        self.codex_calls.append(prompt)
        return self.codex(prompt, image=image, timeout=timeout)

    def take_record(self, sid: str, defects: List[str]) -> Path:
        """An audited take of ``sid`` on disk with its candidate entry (what qc-audit writes)."""
        clip = self.film / "takes" / f"{sid}_t1.mp4"
        clip.parent.mkdir(parents=True, exist_ok=True)
        clip.write_bytes(b"clip-" + sid.encode())
        self.takes[sid] = clip
        return clip

    def exec_wave(self, wd, prefix="j-"):
        row = super().exec_wave(wd, prefix)
        if wd["kind"] == "video":
            for sid in wd["ids"]:
                if sid in self.takes:
                    self._write_record(sid)
        return row

    def _write_record(self, sid: str) -> None:
        clip = self.takes[sid]
        bad = [r for r in self.report["failed_or_missing"] if r["shot_id"] == sid]
        defects = list(bad[-1]["defects"]) if bad else []
        cand = {"take": 1, "clip_path": str(clip), "sha256": _sha(clip), "verdict": "REJECT" if defects else "PASS",
                "defects": defects, "metrics": {"trim_window": {"trim_in_s": 0.5, "trim_out_s": 4.5}}}
        self.report["per_shot_qc"][sid] = {**cand, "source_clip_path": str(clip), "qc_defects": defects,
                                           "candidates": [cand]}
        (self.muse / "qc_audit_report.json").write_text(json.dumps(self.report), encoding="utf-8")

    def muse_cmd(self, argv):
        if len(argv) > 3 and argv[2] == "muse_studio.core.inrun_judge":
            self.muse_calls.append(list(argv))
            with self._io:
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = J.main(argv[3:])
            if self.after_judge:
                self.after_judge(argv)
            return rc, buf.getvalue()
        if len(argv) > 3 and argv[3] == "promote-take":
            self.muse_calls.append(list(argv))
            self.promote_takes.append(list(argv))
            rc, out = self._promote_take(argv)
            if rc == 0 and self.kill_promote_take:
                self.kill_promote_take = False
                from test_so1_inrun_handoff import Kill
                raise Kill()
            return rc, out
        if len(argv) > 5 and argv[3] == "lane-design" and argv[5] == "promote" and self.kill_promote:
            sid = argv[argv.index("--shot-id") + 1]
            if sid == self.kill_promote:
                self.kill_promote = None
                rc, out = super().muse_cmd(argv)
                from test_so1_inrun_handoff import Kill
                raise Kill()
        rc, out = super().muse_cmd(argv)
        if len(argv) > 5 and argv[3] == "lane-design" and argv[5] == "promote" and rc == 0:
            # the real promote reports the SHA-256 of the bytes it wrote (lane_plan.promote)
            sid = argv[argv.index("--shot-id") + 1]
            tgt = self.muse / "assets" / "setups" / f"{sid}.png"
            data = json.loads(out)
            data["sha256"] = self.promote_sha.pop(sid, None) or hashlib.sha256(tgt.read_bytes()).hexdigest()
            out = json.dumps(data)
        return rc, out

    def _promote_take(self, argv):
        """The checks ``promote-take --judge-proposal`` makes, on the fake report (the real CLI: test 9)."""
        if self.promote_take_result is not None:
            return 1, json.dumps(self.promote_take_result)
        sid, take = argv[5], Path(argv[6])
        prop = J.read_proposal(Path(argv[argv.index("--judge-proposal") + 1]))
        rec = self.report["per_shot_qc"][sid]
        if not J.enabled(json.loads((self.muse / "story_bible.json").read_text(encoding="utf-8"))):
            return 1, json.dumps({"success": False, "error": "JUDGE_FLAG_OFF"})
        ok, why = J.bound_ok(prop, kind="identity", item=sid, take_sha256=_sha(take), trim=J.trim_of(rec))
        if not ok:
            return 1, json.dumps({"success": False, "error": why})
        rec["pin"] = {"trim_in_s": 0.5, "trim_out_s": 4.5, "judge": [J.stamp(prop)]}
        self.report["passed_clips"][sid] = str(take)
        self.report["failed_or_missing"] = [r for r in self.report["failed_or_missing"] if r["shot_id"] != sid]
        (self.muse / "qc_audit_report.json").write_text(json.dumps(self.report), encoding="utf-8")
        return 0, json.dumps({"success": True})

    def judge_rows(self) -> List[Dict[str, Any]]:
        p = self.film / "_autopilot" / "r1" / "judge.jsonl"
        return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []

    def approvals(self) -> List[Dict[str, Any]]:
        p = self.film / "_autopilot" / "r1" / "approvals.jsonl"
        return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()] if p.exists() else []

    def video_sent(self, sid: str) -> int:
        return sum(1 for s in self.sent if s["wave"]["kind"] == "video" and sid in s["wave"]["ids"])


def _still_world(tmp_path, monkeypatch, flags=None, **kw):
    w = JWorld(tmp_path, monkeypatch, stills=("S1", "S2"), video=("V1", "V2"), flags=flags if flags is not None else ON,
               **kw)
    w.still_script["S1"] = ["NOT_RUN"]
    return w


# ---- 4. flag ON vs hand-off alone: judge OFF changes nothing ------------------------------------------------------------
@pytest.mark.parametrize("judge", [False, "true", 1])
def test_judge_off_next_to_the_handoff_is_byte_identical_to_the_handoff_alone(tmp_path, monkeypatch, sheets, judge):
    base = _still_world(tmp_path / "a", monkeypatch, flags={"inrun_handoff_v1": True})
    other = _still_world(tmp_path / "b", monkeypatch, flags={"inrun_handoff_v1": True, "inrun_judge_v1": judge})
    a, b = capture(base, base.go()), capture(other, other.go())
    assert a == b
    assert not other.codex_calls and not (other.film / "_autopilot" / "r1" / "judge").exists()
    assert not other.judge_rows()


# ---- 5. a FLAGGED still: one judge call, applied by the lock holder, signed --------------------------------------------
def test_flagged_still_judged_pass_is_promoted_signed_and_its_shot_is_sent(tmp_path, monkeypatch, sheets):
    w = _still_world(tmp_path, monkeypatch)
    out, code = w.go()
    st = w.state()
    assert st["stills"]["S1"]["status"] == "PASS" and st["video"]["V1"]["status"] == "PASS"
    assert len(w.codex_calls) == 1 and w.video_sent("V1") == 1
    row = [r for r in w.approvals() if r["id"] == "S1"]
    assert len(row) == 1 and row[0]["signed"] == AP.JUDGE_SIGNED == J.SIGNED
    assert row[0]["judge"]["take_sha256"] == row[0]["sha256"] and row[0]["judge"]["sheet_sha256"]
    assert row[0]["judge"]["prompt_sha256"]
    assert all("judge" not in r and r["signed"] == AP.SIGNED for r in w.approvals() if r["id"] != "S1")
    j = w.judge_rows()
    assert [(r["id"], r["verdict"], r["applied"]) for r in j] == [("S1", "PASS", True)]
    assert not any(c[3] in ("approve", "requeue") for c in w.muse_calls if len(c) > 3)


@pytest.mark.parametrize("codex", [
    lambda *a, **k: None,
    _raise_timeout,
    lambda *a, **k: "garbage",
    lambda *a, **k: answer("still", value="unclear"),
    lambda *a, **k: answer("still", verdict="REJECT", value="fail"),
])
def test_a_still_without_a_judge_pass_stays_flagged_and_its_shot_is_never_sent(tmp_path, monkeypatch, sheets, codex):
    w = _still_world(tmp_path, monkeypatch)
    w.codex = codex
    w.go()
    st = w.state()
    assert st["stills"]["S1"]["status"] == "FLAGGED" and st["video"]["V1"]["status"] == "FLAGGED"
    assert w.video_sent("V1") == 0 and len(w.codex_calls) == 1
    assert not [r for r in w.approvals() if r["id"] == "S1"]
    assert [r["applied"] for r in w.judge_rows()] == [False]


def test_a_judge_child_that_crashes_or_prints_nothing_leaves_the_still_flagged(tmp_path, monkeypatch, sheets):
    w = _still_world(tmp_path, monkeypatch)
    real = w.muse_cmd

    def broken(argv):
        if len(argv) > 3 and argv[2] == "muse_studio.core.inrun_judge":
            w.muse_calls.append(list(argv))
            return 1, "Traceback (most recent call last): boom"
        return real(argv)
    w.muse_cmd = broken
    w.go()
    st = w.state()
    assert st["stills"]["S1"]["status"] == "FLAGGED" and w.video_sent("V1") == 0
    assert [(r["code"], r["applied"]) for r in w.judge_rows()] == [("JUDGE_RC_1", False)]


def test_a_still_replaced_after_the_verdict_is_never_promoted_on_that_verdict(tmp_path, monkeypatch, sheets):
    """The bytes change between the verdict and the apply: that verdict is dropped; the new bytes get their own call."""
    w = _still_world(tmp_path, monkeypatch)

    def swap(argv):
        Path(argv[argv.index("--still") + 1]).write_bytes(b"another take")
    w.after_judge = swap
    w.go()
    rows = w.judge_rows()
    assert [r["applied"] for r in rows] == [False, True] and rows[0]["sha256"] != rows[1]["sha256"]
    new = hashlib.sha256(b"another take").hexdigest()
    s1 = [r for r in w.approvals() if r["id"] == "S1"]
    assert [(r["sha256"], r["judge"]["take_sha256"]) for r in s1] == [(new, new)]
    assert len(w.codex_calls) == 2


def test_a_proposal_for_another_item_or_bytes_is_not_applied(tmp_path, monkeypatch, sheets):
    w = _still_world(tmp_path, monkeypatch)

    def forge(argv):
        out = Path(argv[argv.index("--out") + 1])
        p = json.loads(out.read_text(encoding="utf-8"))
        p["item"] = "S2"
        out.write_text(json.dumps(p), encoding="utf-8")
    w.after_judge = forge
    w.go()
    assert w.state()["stills"]["S1"]["status"] == "FLAGGED"


# ---- 6. resume is idempotent ---------------------------------------------------------------------------------------
def test_kill_between_verdict_and_apply_resumes_without_a_second_codex_call(tmp_path, monkeypatch, sheets):
    from test_so1_inrun_handoff import Kill
    w = _still_world(tmp_path, monkeypatch)
    w.kill_promote = "S1"
    with pytest.raises(Kill):
        w.go()
    assert len(w.codex_calls) == 1
    w.go()
    st = w.state()
    assert st["stills"]["S1"]["status"] == "PASS" and st["video"]["V1"]["status"] == "PASS"
    assert len(w.codex_calls) == 1                                   # the proposal on disk is reused
    assert len([r for r in w.approvals() if r["id"] == "S1"]) == 1
    assert w.video_sent("V1") == 1


# ---- 7. an INCONCLUSIVE take: judged once after the full audit, applied by promote-take, never resent ------------------
def _take_world(tmp_path, monkeypatch, defects=(INC,)):
    w = JWorld(tmp_path, monkeypatch, stills=("S1",), video=("V1",), flags=ON)
    w.take_record("V1", list(defects))
    w.video_script["V1"] = [("IDENTITY_INCONCLUSIVE", list(defects))]
    return w


def test_inconclusive_take_judged_pass_is_released_through_promote_take(tmp_path, monkeypatch, sheets):
    w = _take_world(tmp_path, monkeypatch)
    w.go()
    st = w.state()
    assert st["video"]["V1"]["status"] == "PASS" and w.video_sent("V1") == 1
    assert len(w.promote_takes) == 1 and "--judge-proposal" in w.promote_takes[0]
    assert not any(a in w.promote_takes[0] for a in ("--allow-qc-reject", "--why", "--cut"))
    row = [r for r in w.approvals() if r["kind"] == "take"]
    assert len(row) == 1 and row[0]["signed"] == AP.JUDGE_SIGNED and row[0]["judge"]["trim"] == [0.5, 4.5]
    assert w.report["per_shot_qc"]["V1"]["pin"]["judge"][0]["signed"] == J.SIGNED


@pytest.mark.parametrize("codex", [lambda *a, **k: None, lambda *a, **k: answer("identity", "REJECT", "fail")])
def test_inconclusive_take_without_a_pass_stays_flagged_and_is_never_resent(tmp_path, monkeypatch, sheets, codex):
    w = _take_world(tmp_path, monkeypatch)
    w.codex = codex
    w.go()
    st = w.state()
    assert st["video"]["V1"]["status"] == "FLAGGED" and w.video_sent("V1") == 1 and not w.promote_takes
    assert not [r for r in w.approvals() if r["kind"] == "take"]
    assert "V1" not in w.report["passed_clips"]


def test_a_refused_promote_take_leaves_the_take_flagged_with_no_signature(tmp_path, monkeypatch, sheets):
    w = _take_world(tmp_path, monkeypatch)
    w.promote_take_result = {"success": False, "error": "JUDGE_STALE_SHA"}
    w.go()
    st = w.state()
    assert st["video"]["V1"]["status"] == "FLAGGED"
    assert [(r["code"], r["applied"]) for r in w.judge_rows()] == [("JUDGE_STALE_SHA", False)]
    assert not [r for r in w.approvals() if r["kind"] == "take"]


def test_a_take_with_a_real_defect_is_not_judged(tmp_path, monkeypatch, sheets):
    w = _take_world(tmp_path, monkeypatch, defects=(INC, "DEFECT_HARD_CUT: x"))
    w.go()
    assert w.state()["video"]["V1"]["status"] == "FLAGGED" and not w.codex_calls and not w.promote_takes


# ---- 7b. astra r1: resume, stale bytes, measured failures, approvals write failure -----------------------------------
def test_kill_after_promote_take_resumes_already_applied_without_a_second_promote(tmp_path, monkeypatch, sheets):
    from test_so1_inrun_handoff import Kill
    w = _take_world(tmp_path, monkeypatch)
    w.kill_promote_take = True
    with pytest.raises(Kill):
        w.go()
    w.go()
    assert w.state()["video"]["V1"]["status"] == "PASS"
    assert len(w.promote_takes) == 1 and len(w.codex_calls) == 1
    assert len([r for r in w.approvals() if r["kind"] == "take"]) == 1
    assert [r["code"] for r in w.judge_rows()] == ["ALREADY_APPLIED"]


def test_resume_with_the_pin_on_another_window_is_not_already_applied(tmp_path, monkeypatch, sheets):
    """r1 #3: a judge stamp with the same SHA but a pin on another kept window never counts as applied."""
    from test_so1_inrun_handoff import Kill
    w = _take_world(tmp_path, monkeypatch)
    w.kill_promote_take = True
    with pytest.raises(Kill):
        w.go()
    rep = json.loads((w.muse / "qc_audit_report.json").read_text(encoding="utf-8"))
    rep["per_shot_qc"]["V1"]["pin"].update(trim_in_s=5.0, trim_out_s=8.0)
    w.report = rep
    (w.muse / "qc_audit_report.json").write_text(json.dumps(rep), encoding="utf-8")
    w.go()
    assert "ALREADY_APPLIED" not in [r["code"] for r in w.judge_rows()]
    assert len(w.promote_takes) == 2                     # the window is re-checked by promote-take, not assumed
    assert len(w.codex_calls) == 1


def test_a_still_promoted_with_other_bytes_than_judged_stays_flagged(tmp_path, monkeypatch, sheets):
    """r1 #6: the promote child reports the SHA it copied; a mismatch with the judged SHA is never signed."""
    w = _still_world(tmp_path, monkeypatch)
    w.promote_sha["S1"] = "0" * 64
    w.go()
    st = w.state()
    assert st["stills"]["S1"]["status"] == "FLAGGED" and st["stills"]["S1"]["reason"] == "JUDGE_STALE_SHA"
    assert not [r for r in w.approvals() if r["id"] == "S1"] and w.video_sent("V1") == 0


@pytest.mark.parametrize("verdicts,picked", [(["NOT_RUN"], True), (["NOT_RUN", "FAIL"], False),
                                             (["FAIL", "NOT_RUN"], False), (["REJECT"], False)])
def test_a_measured_still_failure_is_never_a_judge_candidate(tmp_path, verdicts, picked):
    """r1 #7: one NOT_RUN row next to a FAIL row of the same still never makes it judgeable."""
    from types import SimpleNamespace
    rows = []
    for n, v in enumerate(verdicts):
        f = tmp_path / f"s{n}.png"
        f.write_bytes(b"x%d" % n)
        rows.append({"path": str(f), "verdict": v})
    ctx = SimpleNamespace(judge_on=True, stills={"S1": {}})
    AP.Ctx._judge_candidate(ctx, "S1", rows)
    assert ("judge_candidate" in ctx.stills["S1"]) is picked


def test_an_approvals_write_failure_is_not_booked_and_is_fixed_on_resume(tmp_path, monkeypatch, sheets):
    """r1 #10: promote-take done, approvals row not written: FLAGGED, not booked; the next pass writes the row."""
    w = _take_world(tmp_path, monkeypatch)
    real = AP.Ctx._jsonl
    fails = {"n": 1}

    def flaky(self, name, row):
        if name == "approvals.jsonl" and row.get("kind") == "take" and fails["n"]:
            fails["n"] -= 1
            return False
        return real(self, name, row)
    monkeypatch.setattr(AP.Ctx, "_jsonl", flaky)
    w.go()
    if w.state()["video"]["V1"]["status"] != "PASS":
        assert w.state()["video"]["V1"]["reason"] == "APPROVAL_NOT_RECORDED"
        assert not any(k.startswith("V1.") for k in (w.state().get("judge") or {}))
        w.go()
    assert w.state()["video"]["V1"]["status"] == "PASS"
    assert len([r for r in w.approvals() if r["kind"] == "take"]) == 1
    assert len(w.promote_takes) == 1 and len(w.codex_calls) == 1
    assert [r["code"] for r in w.judge_rows()] == ["APPROVAL_NOT_RECORDED", "ALREADY_APPLIED"]


# ---- 7c. astra r2: check completeness, sheet hashed before the call, stale candidates, resume bytes, torn rows ----------
def _readable(path: Path) -> List[Dict[str, Any]]:
    rows = []
    for ln in (path.read_text(encoding="utf-8").splitlines() if path.exists() else []):
        try:
            rows.append(json.loads(ln))
        except ValueError:
            continue
    return rows


def test_r2_1_the_autopilot_check_list_is_the_judge_check_list():
    assert set(AP.JUDGE_CHECKS) == {"still", "identity"}
    assert all(AP.JUDGE_CHECKS[k] == J.CHECKS[k] for k in AP.JUDGE_CHECKS)


@pytest.mark.parametrize("edit", [
    lambda p: p["checks"].pop("stable"),
    lambda p: p.update(checks={"identity": "ok"}),
    lambda p: p.update(checks={}),
    lambda p: p.update(evidence=""),
    lambda p: p.update(evidence="   "),
    lambda p: p.pop("evidence"),
])
def test_r2_1_a_pass_with_a_missing_check_or_no_evidence_never_binds_or_applies(edit):
    ok = dict(kind="identity", item="S1", take_sha256="a" * 64, trim=[0.5, 4.5])
    p = _prop()
    assert J.bound_ok(p, **ok) == (True, "") and AP.Ctx._judge_pass(p, "identity", "S1", "a" * 64)
    edit(p)
    assert J.bound_ok(p, **ok) == (False, "JUDGE_NOT_PASS")
    assert not AP.Ctx._judge_pass(p, "identity", "S1", "a" * 64)


def test_r2_1_a_proposal_edited_to_drop_a_check_is_not_applied(tmp_path, monkeypatch, sheets):
    w = _still_world(tmp_path, monkeypatch)

    def drop(argv):
        out = Path(argv[argv.index("--out") + 1])
        p = json.loads(out.read_text(encoding="utf-8"))
        p["checks"].pop("artifacts")
        out.write_text(json.dumps(p), encoding="utf-8")
    w.after_judge = drop
    w.go()
    assert w.state()["stills"]["S1"]["status"] == "FLAGGED" and w.video_sent("V1") == 0
    assert not [r for r in w.approvals() if r["id"] == "S1"]


def test_r2_2_a_sheet_rewritten_during_the_codex_call_is_no_verdict(tmp_path):
    def run(prompt, image=None, timeout=0):
        Path(image).write_bytes(b"another sheet")
        return answer("still")
    before = _sha(_dummy_sheet(tmp_path / "s.jpg"))
    p = _call(tmp_path, run)
    assert (p["status"], p["verdict"], p["reason"]) == ("NO_VERDICT", None, "SHEET_CHANGED")
    assert p["bound"]["sheet_sha256"] == before   # the bytes before the call
    assert J.bound_ok(p, kind="still", item="S1", take_sha256="a" * 64)[0] is False
    ok = _call(tmp_path, lambda *a, **k: answer("still"))
    assert ok["status"] == "OK" and ok["bound"]["sheet_sha256"] == _sha(tmp_path / "s.jpg")


@pytest.mark.parametrize("cand,judged", [
    (lambda path: {"path": path, "kf": {"path": path, "verdict": "NOT_RUN"}}, False),        # stored before v2
    (lambda path: {"path": path, "kf": {"path": path, "verdict": "FAIL"}, "v": AP.JUDGE_CAND_V}, False),
    (lambda path: {"path": path, "kf": {"path": path, "verdict": "NOT_RUN"}, "v": AP.JUDGE_CAND_V}, True),
])
def test_r2_3_a_stale_or_failed_candidate_in_the_state_is_never_judged(tmp_path, monkeypatch, sheets, cand, judged):
    """The stored candidate is re-checked when it is used, not only when it was picked."""
    def stored(self, ident, rows):
        row = next((r for r in reversed(list(rows)) if r.get("path") and Path(str(r["path"])).is_file()), None)
        if self.judge_on and row is not None:
            self.stills[ident]["judge_candidate"] = cand(str(row["path"]))
    monkeypatch.setattr(AP.Ctx, "_judge_candidate", stored)
    w = _still_world(tmp_path, monkeypatch)
    w.go()
    s1 = w.state()["stills"]["S1"]
    if judged:   # the control: the same seeding with a current candidate is judged and promoted
        assert s1["status"] == "PASS" and len(w.codex_calls) == 1
    else:
        assert s1["status"] == "FLAGGED" and not w.codex_calls and w.video_sent("V1") == 0
        assert not [r for r in w.approvals() if r["id"] == "S1"]


def test_r2_4_resume_with_the_take_bytes_replaced_is_not_already_applied(tmp_path, monkeypatch, sheets):
    from test_so1_inrun_handoff import Kill
    w = _take_world(tmp_path, monkeypatch)
    w.kill_promote_take = True
    with pytest.raises(Kill):
        w.go()
    w.takes["V1"].write_bytes(b"other bytes written after the kill")
    w.go()
    assert "ALREADY_APPLIED" not in [r["code"] for r in w.judge_rows()]
    assert w.state()["video"]["V1"]["status"] != "PASS"
    assert not [r for r in w.approvals() if r["kind"] == "take"]


def test_r2_4_resume_without_the_canonical_copy_is_re_promoted(tmp_path, monkeypatch, sheets):
    from test_so1_inrun_handoff import Kill
    w = _take_world(tmp_path, monkeypatch)
    w.kill_promote_take = True
    with pytest.raises(Kill):
        w.go()
    rep = json.loads((w.muse / "qc_audit_report.json").read_text(encoding="utf-8"))
    rep["passed_clips"].pop("V1")
    w.report = rep
    (w.muse / "qc_audit_report.json").write_text(json.dumps(rep), encoding="utf-8")
    w.go()
    assert "ALREADY_APPLIED" not in [r["code"] for r in w.judge_rows()]
    assert len(w.promote_takes) == 2 and len(w.codex_calls) == 1
    assert w.state()["video"]["V1"]["status"] == "PASS"


def test_r2_4_the_real_canonical_copy_carries_the_judged_sha(tmp_path, monkeypatch, capsys, sheets):
    """ALREADY_APPLIED compares the canonical copy with the judged SHA: the real promote-take copies those bytes."""
    proj, sid, audit = _real_project(tmp_path, monkeypatch, capsys)
    out = tmp_path / "judge" / f"{sid}.json"
    J.judge_project(proj, "identity", sid, out, runner=lambda *a, **k: answer("identity"))
    rc, got = _promote(proj, sid, out, capsys)
    rep = audit()
    judged = J.read_proposal(out)["bound"]["take_sha256"]
    assert rc == 0 and _sha(rep["passed_clips"][sid]) == rep["per_shot_qc"][sid]["sha256"] == judged


def test_r2_5_a_resume_after_a_bad_line_never_duplicates_a_readable_signed_row(tmp_path, monkeypatch, sheets):
    """The judge paths dedupe line by line: a bad line elsewhere does not make the signed row look missing."""
    from test_so1_inrun_handoff import Kill
    w = _take_world(tmp_path, monkeypatch)
    real = AP.Ctx._judge_book
    left = {"n": 1}

    def book(self, key, entry):
        if left["n"] and entry.get("kind") == "take":
            left["n"] -= 1
            raise Kill()   # killed after the signed row, before the book entry is saved
        return real(self, key, entry)
    monkeypatch.setattr(AP.Ctx, "_judge_book", book)
    with pytest.raises(Kill):
        w.go()
    ap = w.film / "_autopilot" / "r1" / "approvals.jsonl"
    with open(ap, "a", encoding="utf-8", newline="") as fh:
        fh.write('{"kind": "take", "id": "Z9"' + chr(10))   # a bad (but terminated) line
    w.go()
    assert w.state()["video"]["V1"]["status"] == "PASS"
    assert len([r for r in _readable(ap) if r.get("id") == "V1"]) == 1


def _tear_before(monkeypatch, match):
    """The first matching approvals row is appended right after a torn line (a crash mid-write, no newline)."""
    real = AP.Ctx._jsonl
    left = {"n": 1}

    def tear(self, name, row):
        if name == "approvals.jsonl" and match(row) and left["n"]:
            left["n"] -= 1
            with open(self._approvals(), "a", encoding="utf-8", newline="") as fh:
                fh.write('{"kind": "take", "id": "Z9"')
        return real(self, name, row)
    monkeypatch.setattr(AP.Ctx, "_jsonl", tear)


def test_r2_5_a_judged_take_row_swallowed_by_a_torn_line_is_not_a_pass(tmp_path, monkeypatch, sheets):
    w = _take_world(tmp_path, monkeypatch)
    _tear_before(monkeypatch, lambda row: row.get("kind") == "take")
    w.go()
    v1 = w.state()["video"]["V1"]
    assert (v1["status"], v1["reason"]) == ("FLAGGED", "APPROVAL_NOT_RECORDED")
    assert not any(k.startswith("V1.") for k in (w.state().get("judge") or {}))
    w.go()   # resume: the row is written again on a line of its own
    assert w.state()["video"]["V1"]["status"] == "PASS"
    rows = [r for r in _readable(w.film / "_autopilot" / "r1" / "approvals.jsonl") if r.get("id") == "V1"]
    assert len(rows) == 1 and rows[0]["signed"] == AP.JUDGE_SIGNED
    assert len(w.promote_takes) == 1 and len(w.codex_calls) == 1


def test_r2_5_a_judged_still_row_swallowed_by_a_torn_line_is_not_a_pass(tmp_path, monkeypatch, sheets):
    w = _still_world(tmp_path, monkeypatch)
    _tear_before(monkeypatch, lambda row: row.get("id") == "S1" and "judge" in row)
    w.go()
    # the swallowed row is never a PASS: not booked, the next pass re-promotes (same bytes) and writes a readable row
    assert [(r["code"], r["applied"]) for r in w.judge_rows()] == [("APPROVAL_NOT_RECORDED", False), ("JUDGED", True)]
    rows = [r for r in _readable(w.film / "_autopilot" / "r1" / "approvals.jsonl") if r.get("id") == "S1"]
    assert len(rows) == 1 and rows[0]["signed"] == AP.JUDGE_SIGNED
    assert w.state()["stills"]["S1"]["status"] == "PASS" and len(w.codex_calls) == 1 and w.video_sent("V1") == 1


def test_r2_6_the_promote_child_gets_the_judged_sha_only_for_a_judged_still(tmp_path, monkeypatch, sheets):
    w = _still_world(tmp_path, monkeypatch)
    w.go()
    prom = [c for c in w.muse_calls if len(c) > 5 and c[3] == "lane-design" and c[5] == "promote"]
    by = {c[c.index("--shot-id") + 1]: c for c in prom}
    s1 = [r for r in w.approvals() if r["id"] == "S1"]
    assert "S1" in by and s1 and by["S1"][by["S1"].index("--expect-sha256") + 1] == s1[0]["judge"]["take_sha256"]
    others = [c for k, c in by.items() if k != "S1"]
    assert others and not any("--expect-sha256" in c for c in others)


def test_r2_6_lane_promote_refuses_bytes_that_are_not_the_expected_sha(tmp_path, monkeypatch):
    from muse_studio.core import lane_plan as LP
    monkeypatch.setattr(LP, "load_design_items", lambda project: {"S1": {"design_target": "assets/setups/S1.png"}})
    monkeypatch.setattr(LP.KeyframeComposer, "verify_keyframe_image", staticmethod(lambda p: (True, [], {})))
    take = tmp_path / "take.png"
    take.write_bytes(b"png bytes")
    got = LP.main_json("promote", tmp_path, shot_id="S1", take=take, expect_sha256="0" * 64)
    assert got["ok"] is False and got["code"] == "TAKE_SHA_MISMATCH"
    assert not (tmp_path / "assets").exists()


def test_r2_8_the_sheet_next_to_out_never_overwrites_an_input_or_a_foreign_file(tmp_path, monkeypatch, capsys,
                                                                                sheets):
    proj, sid, audit = _real_project(tmp_path, monkeypatch, capsys)
    calls = []

    def run(*a, **k):
        calls.append(1)
        return answer("identity")
    jd = tmp_path / "judge"
    jd.mkdir(parents=True, exist_ok=True)
    still = jd / "S1.jpg"
    still.write_bytes(b"the still")
    assert J.judge_project(proj, "still", "S1", jd / "S1.json", still=still, runner=run)["code"] == "JUDGE_BAD_OUT"
    assert still.read_bytes() == b"the still" and not (jd / "S1.json").exists()
    foreign = jd / "X.jpg"
    foreign.write_bytes(b"keep")
    assert J.judge_project(proj, "identity", sid, jd / "X.json", runner=run)["code"] == "JUDGE_BAD_OUT"
    assert foreign.read_bytes() == b"keep" and not calls
    out = jd / f"{sid}.json"
    assert J.judge_project(proj, "identity", sid, out, runner=run)["code"] == "JUDGED"
    assert J.judge_project(proj, "identity", sid, out, runner=run)["code"] == "JUDGED"   # its own sheet: a rerun is fine


# ---- 8. thresholds unchanged / Codex only, read-only ---------------------------------------------------------------
def test_identity_thresholds_unchanged():
    from film_pipeline.agentic import kf_check
    from studio_face import face_identity as fi
    assert kf_check.LEAD_ID_MIN == 0.50 and kf_check.ID_MIN == 0.35
    assert fi.FACE_ID_MIN == 0.45


def test_judge_is_codex_only_and_read_only():
    src = (ROOT / "src" / "muse_studio" / "core" / "inrun_judge.py").read_text(encoding="utf-8")
    ap = inspect.getsource(AP.Ctx._judge_call) + inspect.getsource(AP.Ctx._judge_stills) + \
        inspect.getsource(AP.Ctx._judge_takes)
    for text in (src, ap):
        # an import, a call or a quoted command/path of Gemini / agy (the docstring may name them as forbidden)
        assert not re.search(r"(import|from)\s+\S*(gemini|agy)|(gemini|agy|antigravity)\w*\(|['\"/](gemini|agy)",
                             text, re.I)
    assert "from .take_chaining import codex_text" in src and "require_rc0=True" in src
    assert '"-s", "read-only"' in inspect.getsource(tc.codex_text)
    assert AP.JUDGE_SIGNED == "agent:tech-lead (delegated by owner-khoikk03, OWNER_POLICY.md)"
    assert not re.search(r"\.approve\(|\.requeue\(", ap)


# ---- 9. end to end on a real project: judge_project -> promote-take --judge-proposal -> qc-audit --------------------
def _real_project(tmp_path, monkeypatch, capsys, flags=ON):
    sys.path.insert(0, str(ROOT / "tests"))
    from test_so3_identity_verdict import _audit, _eval
    from muse_studio.tests.test_qc_auto_review import _two_takes
    proj, sid, c1, c2 = _two_takes(tmp_path)
    bp = proj / "story_bible.json"
    bible = json.loads(bp.read_text(encoding="utf-8")) if bp.exists() else {}
    bible.setdefault("world_rules", {}).update(flags)
    bp.write_text(json.dumps(bible), encoding="utf-8")
    _eval(monkeypatch, {"A1": [INC], "A2": [INC]})
    rep = _audit(proj, capsys)
    assert sid not in rep["passed_clips"]
    return proj, sid, lambda: _audit(proj, capsys)


def _promote(proj, sid, out, capsys, take=None):
    from muse_studio import cli
    prop = json.loads(Path(out).read_text(encoding="utf-8"))
    rc = cli.main(["promote-take", str(proj), sid, str(take or prop["bound"]["take"]), "--judge-proposal", str(out)])
    return rc, json.loads(capsys.readouterr().out)


def test_e2e_judged_inconclusive_take_enters_passed_clips_with_its_window_and_stamp(tmp_path, monkeypatch, capsys,
                                                                                     sheets):
    proj, sid, audit = _real_project(tmp_path, monkeypatch, capsys)
    out = tmp_path / "judge" / f"{sid}.json"
    res = J.judge_project(proj, "identity", sid, out, runner=lambda *a, **k: answer("identity"))
    assert res["code"] == "JUDGED" and res["verdict"] == "PASS"
    rc, got = _promote(proj, sid, out, capsys)
    assert rc == 0 and got.get("success") is True, got
    rep = audit()
    rec = rep["per_shot_qc"][sid]
    assert sid in rep["passed_clips"]
    assert [rec["pin"]["trim_in_s"], rec["pin"]["trim_out_s"]] == json.loads(out.read_text())["bound"]["trim"]
    assert rec["pin"]["judge"][0]["signed"] == J.SIGNED and rec["pin"]["judge"][0]["verdict"] == "PASS"
    assert AP.shot_verdict(rep, sid)[0] == "PASS"


@pytest.mark.parametrize("tamper,code", [
    (lambda p: p.update(verdict="REJECT"), None),
    (lambda p: p["bound"].update(take_sha256="0" * 64), None),
    (lambda p: p["bound"].update(trim=[0.5, 3.0]), None),          # a trim-only change
    (lambda p: p.update(item="OTHER"), None),
    (lambda p: p.update(status="NO_VERDICT", verdict=None), None),
])
def test_e2e_promote_take_refuses_a_proposal_that_does_not_bind(tmp_path, monkeypatch, capsys, sheets, tamper, code):
    proj, sid, audit = _real_project(tmp_path, monkeypatch, capsys)
    out = tmp_path / "judge" / f"{sid}.json"
    J.judge_project(proj, "identity", sid, out, runner=lambda *a, **k: answer("identity"))
    p = json.loads(out.read_text(encoding="utf-8"))
    take = p["bound"]["take"]
    tamper(p)
    out.write_text(json.dumps(p), encoding="utf-8")
    rc, got = _promote(proj, sid, out, capsys, take=take)
    assert rc != 0 and got.get("success") is not True
    assert sid not in audit()["passed_clips"]


def test_e2e_promote_take_judge_proposal_is_refused_with_the_flag_off(tmp_path, monkeypatch, capsys, sheets):
    proj, sid, audit = _real_project(tmp_path, monkeypatch, capsys)
    out = tmp_path / "judge" / f"{sid}.json"
    J.judge_project(proj, "identity", sid, out, runner=lambda *a, **k: answer("identity"))
    bp = proj / "story_bible.json"
    bible = json.loads(bp.read_text(encoding="utf-8"))
    bible["world_rules"]["inrun_judge_v1"] = False
    bp.write_text(json.dumps(bible), encoding="utf-8")
    rc, got = _promote(proj, sid, out, capsys)
    assert rc != 0 and got["error"] == "JUDGE_FLAG_OFF"
    assert sid not in audit()["passed_clips"]


def _tree(root: Path) -> Dict[str, int]:
    return {str(p.relative_to(root)): p.stat().st_mtime_ns for p in root.rglob("*") if p.is_file()}


def test_e2e_flag_off_promote_take_writes_nothing_not_even_a_lock(tmp_path, monkeypatch, capsys, sheets):
    """r1 #12: the flag-OFF refusal comes before the session lock."""
    proj, sid, audit = _real_project(tmp_path, monkeypatch, capsys)
    out = tmp_path / "judge" / f"{sid}.json"
    J.judge_project(proj, "identity", sid, out, runner=lambda *a, **k: answer("identity"))
    bp = proj / "story_bible.json"
    bible = json.loads(bp.read_text(encoding="utf-8"))
    bible["world_rules"]["inrun_judge_v1"] = False
    bp.write_text(json.dumps(bible), encoding="utf-8")
    lock = proj / ".autoprod.lock"
    if lock.exists():
        lock.unlink()
    before = _tree(proj)
    rc, got = _promote(proj, sid, out, capsys)
    assert rc != 0 and got["error"] == "JUDGE_FLAG_OFF"
    assert _tree(proj) == before and not lock.exists()


def test_e2e_a_judge_pin_never_passes_a_later_audit_with_another_defect(tmp_path, monkeypatch, capsys, sheets):
    """r1 #1: the identity PASS the take was promoted on does not release a hard cut found by a later audit."""
    from test_so3_identity_verdict import _eval
    proj, sid, audit = _real_project(tmp_path, monkeypatch, capsys)
    out = tmp_path / "judge" / f"{sid}.json"
    J.judge_project(proj, "identity", sid, out, runner=lambda *a, **k: answer("identity"))
    rc, got = _promote(proj, sid, out, capsys)
    assert rc == 0 and sid in audit()["passed_clips"]
    _eval(monkeypatch, {"A1": [INC, "DEFECT_HARD_CUT: x"], "A2": [INC, "DEFECT_HARD_CUT: x"]})
    (proj / "qc_audit_cache.json").unlink()                 # a re-evaluation (e.g. a new QC engine version)
    rep = audit()
    assert sid not in rep["passed_clips"]
    assert AP.shot_verdict(rep, sid)[0] != "PASS"


def test_pin_accepts_reject_only_for_the_judged_defects():
    from muse_studio import cli
    judge = {"allow_qc_reject": True, "judge": [{"kind": "identity", "verdict": "PASS"}]}
    rej = {"verdict": "REJECT", "defects": [INC]}
    assert cli._apply_pin_to_result(rej, judge)["verdict"] == "PASS"
    assert cli._apply_pin_to_result({**rej, "defects": [INC, "DEFECT_HARD_CUT: x"]}, judge)["verdict"] == "REJECT"
    assert cli._apply_pin_to_result(rej, {"allow_qc_reject": True, "judge": []})["verdict"] == "REJECT"
    bad = {"allow_qc_reject": True, "judge": [{"kind": "identity", "verdict": "REJECT"}]}
    assert cli._apply_pin_to_result(rej, bad)["verdict"] == "REJECT"
    # a reviewer pin (no judge stamps) keeps today's behaviour: any accepted reject is PASS
    hard = {**rej, "defects": ["DEFECT_HARD_CUT: x"]}
    assert cli._apply_pin_to_result(hard, {"allow_qc_reject": True})["verdict"] == "PASS"


@pytest.mark.parametrize("edit", [
    lambda rec: rec.update(pin={"cut": True, "why": "reviewer cut"}, verdict="CUT"),
    lambda rec: rec.update(pin={"trim_in_s": 1.0, "trim_out_s": 3.0, "allow_qc_reject": True, "why": "reviewer"}),
])
def test_e2e_a_reviewer_pin_or_cut_is_never_overridden_by_a_judge_proposal(tmp_path, monkeypatch, capsys, sheets,
                                                                          edit):
    """r1 #2: a valid proposal from before a reviewer's CUT / trim decision is refused, nothing is copied."""
    proj, sid, audit = _real_project(tmp_path, monkeypatch, capsys)
    out = tmp_path / "judge" / f"{sid}.json"
    J.judge_project(proj, "identity", sid, out, runner=lambda *a, **k: answer("identity"))
    rp = proj / "qc_audit_report.json"
    rep = json.loads(rp.read_text(encoding="utf-8"))
    edit(rep["per_shot_qc"][sid])
    rp.write_text(json.dumps(rep), encoding="utf-8")
    rc, got = _promote(proj, sid, out, capsys)
    assert rc != 0 and got.get("error") == "JUDGE_REVIEWER_PIN", got
    assert sid not in json.loads(rp.read_text(encoding="utf-8")).get("passed_clips", {})


def test_judge_out_inside_the_project_or_over_another_file_is_refused(tmp_path, monkeypatch, capsys, sheets):
    """r1 #11: the judge child writes only judge proposals, never project files."""
    proj, sid, audit = _real_project(tmp_path, monkeypatch, capsys)
    calls = []

    def run(*a, **k):
        calls.append(1)
        return answer("identity")
    bad = proj / "shots_manifest.json"
    before = bad.read_bytes() if bad.exists() else None
    assert J.judge_project(proj, "identity", sid, bad, runner=run)["code"] == "JUDGE_BAD_OUT"
    assert (bad.read_bytes() if bad.exists() else None) == before and not bad.with_suffix(".jpg").exists()
    other = tmp_path / "judge" / "notes.json"
    other.parent.mkdir(parents=True, exist_ok=True)
    other.write_text('{"keep": 1}', encoding="utf-8")
    assert J.judge_project(proj, "identity", sid, other, runner=run)["code"] == "JUDGE_BAD_OUT"
    assert json.loads(other.read_text(encoding="utf-8")) == {"keep": 1}
    assert J.judge_project(proj, "identity", sid, tmp_path / "judge" / "x.txt", runner=run)["code"] == "JUDGE_BAD_OUT"
    assert not calls


# ---- 10. scene rows: the verdict binds shots, SHAs and kept windows; a trim-only change makes it STALE ----------------
def _row_world(tmp_path, flags):
    from muse_studio.core import scene_row_review as SR
    from muse_studio.tests.test_scene_row_review_v1 import TWO_SCENES, _world
    proj, manifest = _world(tmp_path, TWO_SCENES)
    (proj / "shots_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    audit = json.loads((proj / "qc_audit_report.json").read_text(encoding="utf-8"))
    audit["per_shot_qc"] = {s["shot_id"]: {"metrics": {"trim_window": {"trim_in_s": 0.2, "trim_out_s": 0.9}}}
                            for s in TWO_SCENES}
    (proj / "qc_audit_report.json").write_text(json.dumps(audit), encoding="utf-8")
    bible = {"world_rules": {"scene_row_review_v1": True, **flags}}
    (proj / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    return SR, proj, manifest, bible


def _retrim(proj, sid, out_s):
    audit = json.loads((proj / "qc_audit_report.json").read_text(encoding="utf-8"))
    audit["per_shot_qc"][sid]["metrics"]["trim_window"]["trim_out_s"] = out_s
    (proj / "qc_audit_report.json").write_text(json.dumps(audit), encoding="utf-8")


def test_row_judge_pass_is_recorded_bound_and_goes_stale_on_a_trim_only_change(tmp_path, sheets):
    SR, proj, manifest, bible = _row_world(tmp_path, ON)
    out = tmp_path / "judge" / "porch.json"
    res = J.judge_project(proj, "row", "porch", out, runner=lambda *a, **k: answer("row"))
    assert res["verdict"] == "PASS", res
    SR.record(proj, manifest, "porch", "", "", "", bible=bible, proposal=J.read_proposal(out))
    assert SR.check(proj, manifest, bible=bible)["porch"]["status"] == "PASS"
    rec = json.loads((proj / SR.VERDICT_FILE).read_text(encoding="utf-8"))["scenes"]["porch"]
    assert rec["reviewer"] == J.REVIEWER and rec["judge"]["signed"] == J.SIGNED and rec["trims"]["S1"] == [0.2, 0.9]
    _retrim(proj, "S2", 0.8)                                                  # same clip bytes, new kept window
    assert SR.check(proj, manifest, bible=bible)["porch"]["status"] == "STALE"
    SR.build(proj, manifest, sheets=False, bible=bible)
    assert SR.check(proj, manifest, bible=bible)["porch"]["status"] == "STALE"
    with pytest.raises(ValueError):                                           # the old proposal no longer binds
        SR.record(proj, manifest, "porch", "", "", "", bible=bible, proposal=J.read_proposal(out))


def test_row_judge_reject_or_wrong_scene_is_never_recorded(tmp_path, sheets):
    SR, proj, manifest, bible = _row_world(tmp_path, ON)
    out = tmp_path / "judge" / "porch.json"
    J.judge_project(proj, "row", "porch", out, runner=lambda *a, **k: answer("row", "REJECT", "fail"))
    with pytest.raises(ValueError):
        SR.record(proj, manifest, "porch", "", "", "", bible=bible, proposal=J.read_proposal(out))
    J.judge_project(proj, "row", "porch", out, runner=lambda *a, **k: answer("row"))
    with pytest.raises(ValueError):
        SR.record(proj, manifest, "barn", "", "", "", bible=bible, proposal=J.read_proposal(out))
    assert SR.check(proj, manifest, bible=bible)["porch"]["status"] == "PENDING"


def test_row_review_flag_off_ignores_trims_and_refuses_proposals(tmp_path, sheets):
    SR, proj, manifest, bible = _row_world(tmp_path, {"inrun_handoff_v1": True})
    SR.record(proj, manifest, "porch", "PASS", "porch.jpg cells 1-2 fine", "agent:claude", bible=bible)
    _retrim(proj, "S2", 0.8)
    assert SR.check(proj, manifest, bible=bible)["porch"]["status"] == "PASS"     # OFF: trims are not bound
    rec = json.loads((proj / SR.VERDICT_FILE).read_text(encoding="utf-8"))["scenes"]["porch"]
    assert "trims" not in rec and "judge" not in rec
    with pytest.raises(ValueError, match="JUDGE_FLAG_OFF"):
        SR.record(proj, manifest, "porch", "", "", "", bible=bible, proposal=_prop(kind="row", item="porch"))


# ---- WP slice2 fixes, defect 3: first-frame rubric for stills and INCONCLUSIVE for an unreadable face -----------------------
def _answer_checks(kind: str, verdict: str, **over) -> str:
    checks = {c: "ok" for c in J.CHECKS[kind]}
    checks.update(over)
    return json.dumps({"verdict": verdict, "checks": checks, "evidence": "face small and turned, coat matches"})


@pytest.mark.parametrize("kind", ["still", "identity"])
@pytest.mark.parametrize("said", ["REJECT", "PASS", "INCONCLUSIVE"])
def test_s2_only_identity_unclear_with_everything_else_ok_is_inconclusive_never_pass(kind, said):
    got = J.parse(_answer_checks(kind, said, identity="unclear"), kind)
    assert got["verdict"] == "INCONCLUSIVE" and "forced_reject" not in got
    assert got["checks"]["identity"] == "unclear"


@pytest.mark.parametrize("kind,over", [
    ("still", {"identity": "unclear", "content": "fail"}),       # a measured content failure keeps the REJECT
    ("still", {"identity": "unclear", "look": "unclear"}),       # wardrobe not confirmed either
    ("still", {"identity": "fail"}),                              # a visible face that differs
    ("identity", {"identity": "unclear", "stable": "fail"}),     # morphing inside the window
    ("identity", {"identity": "unclear", "look": "fail"}),
    ("identity", {"identity": "fail"}),
])
def test_s2_any_other_failure_stays_a_reject(kind, over):
    got = J.parse(_answer_checks(kind, "REJECT", **over), kind)
    assert got["verdict"] == "REJECT"


@pytest.mark.parametrize("kind", ["dialogue", "row"])
def test_s2_dialogue_and_row_keep_the_old_rule(kind):
    got = J.parse(_answer_checks(kind, "REJECT", identity="unclear") if kind == "row"
                  else _answer_checks(kind, "REJECT", words="unclear"), kind)
    assert got["verdict"] == "REJECT"


def test_s2_inconclusive_with_every_check_ok_is_a_forced_reject():
    got = J.parse(_answer_checks("still", "INCONCLUSIVE"), "still")
    assert (got["verdict"], got.get("forced_reject")) == ("REJECT", True)


def test_s2_an_inconclusive_proposal_never_binds_or_applies(tmp_path):
    p = _call(tmp_path, lambda *a, **k: _answer_checks("still", "REJECT", identity="unclear"))
    assert (p["status"], p["verdict"]) == ("OK", "INCONCLUSIVE")
    assert J.bound_ok(p, kind="still", item="S1", take_sha256="a" * 64)[0] is False
    edited = {**_prop(kind="identity"), "verdict": "INCONCLUSIVE"}
    assert J.bound_ok(edited, kind="identity", item="S1", take_sha256="a" * 64, trim=[0.5, 4.5])[0] is False
    assert AP.Ctx._judge_pass(edited, "identity", "S1", "a" * 64) is False


def test_s2_the_still_prompt_judges_the_opening_state_not_the_action_peak():
    text = J.build_prompt("still", "KF_S1", {"card": "Moore drives a fist into the heavy bag"})
    assert "FIRST FRAME" in text and "OPENING" in text
    assert "action peak" in text and "not" in text.split("OPENING", 1)[1][:400].lower()
    # the identity rule: a face that cannot be read is "unclear" and routes to INCONCLUSIVE, a visible different face is "fail"
    assert "INCONCLUSIVE" in text and "too small" in text


def test_s2_the_take_prompt_routes_an_unreadable_face_to_inconclusive_and_keeps_kf_continuity():
    text = J.build_prompt("identity", "S1", {"card": "c", "trim": "0.00-4.00", "why": "w"})
    assert "INCONCLUSIVE" in text and "KF" in text and "wardrobe" in text and "fail" in text
    for kind in ("dialogue", "row"):
        assert "INCONCLUSIVE" not in J.build_prompt(kind, "x", {"card": "c"}).split("checks:")[1]


def test_s2_prompt_version_changed_so_old_proposals_are_recognisable():
    assert J.PROMPT_VERSION == "so2.2"


def test_s2_duplicate_json_keys_give_no_verdict():
    ok = {c: "ok" for c in J.CHECKS["still"]}
    dup_verdict = ('{"verdict": "INCONCLUSIVE", "verdict": "PASS", "checks": ' + json.dumps(ok)
                   + ', "evidence": "x"}')
    assert J.parse(dup_verdict, "still") is None
    unclear = dict(ok, identity="unclear")
    dup_check = ('{"verdict": "PASS", "checks": ' + json.dumps(unclear).replace('"identity": "unclear"',
                 '"identity": "unclear", "identity": "ok"') + ', "evidence": "x"}')
    assert J.parse(dup_check, "still") is None


@pytest.mark.parametrize("kind", ["still", "identity", "clip"])
def test_s2_an_extra_check_that_is_not_ok_blocks_a_pass(kind):
    if kind not in J.CHECKS:
        pytest.skip("kind not present")
    got = J.parse(_answer_checks(kind, "PASS", artifacts="fail"), kind)
    assert got["verdict"] == "REJECT" and got.get("forced_reject") is True
    inc = J.parse(_answer_checks(kind, "INCONCLUSIVE", identity="unclear", artifacts="fail"), kind) if kind != "clip" else got
    assert inc["verdict"] == "REJECT"          # an unreadable face plus another problem is still a reject


def test_s2_shot_card_carries_the_opening_state_only_when_the_shot_has_one():
    base = {"framing": "MS", "characters_present": ["A"], "action_summary": "walks in"}
    assert "opening" not in J.shot_card(base).lower()
    card = J.shot_card({**base, "opening_state": "A stands at the left of frame, hat in hand"})
    assert "opening: A stands at the left of frame, hat in hand" in card


# ---- ship2 WP-C follow-up: a blind judge is no verdict -----------------------------------------------------------------
def test_the_sheet_goes_to_the_runner_by_absolute_path(tmp_path, monkeypatch):
    seen = []
    _dummy_sheet(tmp_path / "rel" / "s.jpg")
    monkeypatch.chdir(tmp_path)
    p = J.judge("still", "S1", Path("rel/s.jpg"), {"card": "c"}, {"kind": "still", "item": "S1"},
                runner=lambda prompt, image=None, timeout=0: seen.append(image) or answer("still"))
    assert p["status"] == "OK" and Path(seen[0]).is_absolute() and Path(seen[0]) == tmp_path / "rel" / "s.jpg"


@pytest.mark.parametrize("make,code", [(lambda p: None, "SHEET_MISSING"),
                                        (lambda p: p.write_bytes(b"not an image"), "SHEET_UNREADABLE")])
def test_a_missing_or_undecodable_sheet_is_no_verdict_without_a_call(tmp_path, make, code):
    calls = []
    sheet = tmp_path / "s.jpg"
    make(sheet)
    p = J.judge("still", "S1", sheet, {"card": "c"}, {"kind": "still", "item": "S1"},
                runner=lambda *a, **k: calls.append(1) or answer("still"))
    assert (p["status"], p["verdict"], p["reason"]) == ("NO_VERDICT", None, code) and not calls


@pytest.mark.parametrize("rc,status", [(1, "NO_VERDICT"), (0, "OK")])
def test_the_default_runner_needs_codex_exit_code_zero(tmp_path, monkeypatch, rc, status):
    monkeypatch.setattr(tc, "_codex_exe", lambda: "codex.exe")
    sent = {}

    def run(cmd, **kw):
        sent["i"] = cmd[cmd.index("-i") + 1]
        Path(kw["cwd"], "out.txt").write_text(answer("still"), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, rc, "", "")
    monkeypatch.setattr(subprocess, "run", run)
    sheet = _dummy_sheet(tmp_path / "s.jpg")
    p = J.judge("still", "S1", sheet, {"card": "c"}, {"kind": "still", "item": "S1"})
    assert p["status"] == status and Path(sent["i"]).is_absolute()


def test_a_still_sheet_with_an_unreadable_still_is_refused(tmp_path):
    """Codex r2 #3: compose draws an "unreadable" tile and saves a valid JPEG: the still itself must decode."""
    bad = tmp_path / "still.png"
    bad.write_bytes(b"not an image")
    with pytest.raises(ValueError, match="SHEET_TILE_UNREADABLE: STILL"):
        J.still_sheet(bad, {}, tmp_path / "sheet.jpg")
    assert not (tmp_path / "sheet.jpg").exists()
