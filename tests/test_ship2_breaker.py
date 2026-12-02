"""WP ship2-readiness W5 (D18, D20, D21): breaker re-arm / reset, only sends that reached Muse count as dead waves, and
a provider-outage send never counts toward ``max_attempts_per_shot``. Fixtures only (the S1 autopilot fake world)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from film_pipeline import cli as CLI  # noqa: E402
from film_pipeline.agentic import lane_autopilot as AP  # noqa: E402
from test_s1_autopilot import World, _no_real_probe_db  # noqa: E402,F401
from test_lane_stability_ship1 import _flag_on  # noqa: E402

UPSTREAM = "FAILED: upstream unavailable (HTTP 503), generation did not complete"
POLICY = "FAILED: the request was refused by the content policy"


def _dead(w, state="FAILED_TERMINAL", text="", kinds=("stills", "video")):
    """Every wave of ``kinds`` ends with ``state`` for every id, with a failed receipt saying ``text``. Returns the
    undo."""
    plain = w.exec_wave

    def exec_wave(wd, prefix="j-"):
        if wd["kind"] not in kinds:
            return plain(wd, prefix)
        w.sent.append({"wave": wd})
        jd = f"{prefix}{wd['wave_id']}"
        if text:
            d = w.muse / "jobs" / jd
            d.mkdir(parents=True, exist_ok=True)
            (d / "shot_receipt.json").write_text(json.dumps(
                {"failed_shots": [{"slot_id": i, "reason": text} for i in wd["ids"]]}), encoding="utf-8")
        return {"state": "DONE", "account": "A", "job_dir": jd, "children": [(i, state) for i in wd["ids"]]}
    w.exec_wave = exec_wave
    return lambda: setattr(w, "exec_wave", plain)


def _sends(w, sid):
    return sum(sid in s["wave"]["ids"] for s in w.sent)


def _stills(tmp_path, **over):
    args = dict(stills=("S1", "S2", "S3"), video=(), needs={}, wave_size=1, breaker_n=2, max_probes=2,
                max_attempts_per_shot=50, max_sends=100)
    return World(tmp_path, **{**args, **over})


# -- D21: a refusal is not a dead wave ----------------------------------------------------------------------------------
def test_not_sent_waves_never_open_the_breaker_and_their_give_backs_are_bounded(tmp_path):
    w = _stills(tmp_path, stills=("S1",), max_attempts_per_shot=2)
    _flag_on(w)
    _dead(w, "NOT_SENT")
    out, _ = w.go()
    st = w.state()
    assert out["code"] != "STOP_OUTAGE" and not st["breaker"]["open"] and st["breaker"]["dead"] == 0, out
    assert st["stills"]["S1"]["status"] == "CAPPED"
    assert _sends(w, "S1") == AP.OUTAGE_REFUND_MAX + 2   # never without end


def test_not_sent_waves_flag_off_still_open_the_breaker(tmp_path):
    w = _stills(tmp_path)
    _dead(w, "NOT_SENT")
    out, _ = w.go()
    assert out["code"] == "STOP_OUTAGE" and w.state()["breaker"]["open"]


# -- D18: a provider outage does not use up the attempts ----------------------------------------------------------------
@pytest.mark.parametrize("kind", ["stills", "video"])
@pytest.mark.parametrize("text, flag, extra", [
    (UPSTREAM, True, AP.OUTAGE_REFUND_MAX),
    (UPSTREAM, False, 0),
    (POLICY, True, 0),
    ("", True, 0),       # failed, no evidence of why: counts
], ids=["outage", "outage_flag_off", "policy", "no_evidence"])
def test_only_a_provider_outage_send_gives_its_attempt_back(tmp_path, kind, text, flag, extra):
    ids = dict(stills=("X1",), video=()) if kind == "stills" else dict(stills=(), video=("X1",))
    w = World(tmp_path, needs={}, max_attempts_per_shot=2, breaker_n=50, max_sends=100, **ids)
    if flag:
        _flag_on(w)
    _dead(w, text=text)
    w.go()
    it = w.state()[kind]["X1"]
    assert it["status"] == "CAPPED" and it["attempts"] == 2, it
    assert _sends(w, "X1") == 2 + extra


def test_outage_send_classification(tmp_path):
    ctx = AP.Ctx.__new__(AP.Ctx)
    ctx.muse = tmp_path
    d = tmp_path / "jobs" / "j1"
    d.mkdir(parents=True)
    (d / "a_receipt.json").write_text(json.dumps({"failed_shots": [
        {"slot_id": "UP", "reason": UPSTREAM}, {"slot_id": "REG", "reason": "403 video_not_available"},
        {"slot_id": "POL", "reason": POLICY}, {"slot_id": "OPEN", "reason": UPSTREAM},
        {"slot_id": "CAP", "reason": "upstream unavailable; captcha verification"}]}), encoding="utf-8")
    kids = [("UP", "FAILED_TERMINAL"), ("REG", "FAILED_TERMINAL"), ("POL", "FAILED_TERMINAL"), ("OPEN", "AMBIGUOUS"),
            ("CAP", "FAILED_TERMINAL"), ("NS", "NOT_SENT"), ("OK", "RESULT")]
    got = {sid: ctx._outage_send("j1", sid, kids) for sid, _ in kids}
    assert got == {"UP": True, "REG": True, "POL": False, "OPEN": False, "CAP": False, "NS": True, "OK": False}
    assert not ctx._outage_send("", "NS", kids) and not ctx._outage_send("j1", "ABSENT", kids)
    assert not ctx._outage_send("j1", "NS", kids + [("NS", "FAILED_TERMINAL")])   # one of its children did reach Muse


# -- D20: the breaker after a resume ------------------------------------------------------------------------------------
def _stopped_as_outage(tmp_path, flag):
    w = _stills(tmp_path)
    if flag:
        _flag_on(w)
    undo = _dead(w)
    assert w.go()[0]["code"] == "STOP_OUTAGE"
    assert w.state()["breaker"]["probes"] >= 2
    return w, undo


def test_a_resume_after_stop_outage_gets_one_probe_wave_at_a_time(tmp_path):
    w, _ = _stopped_as_outage(tmp_path, True)
    n = len(w.sent)
    assert w.go()[0]["code"] == "STOP_OUTAGE"   # still down: a new probe budget, spent one id at a time
    probes = w.sent[n:]
    assert len(probes) == 2 and all(len(s["wave"]["ids"]) == 1 for s in probes)


def test_a_resume_after_stop_outage_goes_on_when_muse_is_back(tmp_path):
    w, undo = _stopped_as_outage(tmp_path, True)
    undo()
    out, _ = w.go()
    st = w.state()
    assert out["code"] == "DONE" and not st["breaker"]["open"], out
    assert {i["status"] for i in st["stills"].values()} == {"PASS"}


def test_a_resume_after_stop_outage_flag_off_has_no_new_probe_budget(tmp_path):
    w, _ = _stopped_as_outage(tmp_path, False)
    n = len(w.sent)
    assert w.go()[0]["code"] == "STOP_OUTAGE" and len(w.sent) == n + 1   # one wave, then the old budget stops it


@pytest.mark.parametrize("flag", [True, False])
def test_the_stills_breaker_is_probed_by_a_still_not_a_video(tmp_path, flag):
    w = _stills(tmp_path, stills=("S1", "S2", "S3"), video=("V1",), needs={"V1": []}, max_probes=2)
    if flag:
        _flag_on(w)
    undo = _dead(w, kinds=("stills",))
    w.still_script["S1"] = []
    out, _ = w.go()
    video = [s for s in w.sent if s["wave"]["kind"] == "video"]
    if not flag:
        assert video   # old behaviour: the single probe prefers video
        return
    assert out["code"] == "STOP_OUTAGE" and not video, out
    undo()
    n = len(w.sent)
    out, _ = w.go()
    assert out["code"] == "DONE" and w.sent[n]["wave"]["kind"] == "stills", out


def test_a_breaker_with_no_still_left_does_not_slow_the_video(tmp_path):
    w = _stills(tmp_path, stills=("S1", "S2"), video=("V1",), needs={"V1": []}, max_probes=9, max_attempts_per_shot=1)
    _flag_on(w)
    _dead(w, kinds=("stills",))
    out, _ = w.go()
    st = w.state()
    assert st["video"]["V1"]["status"] == "PASS" and not st["breaker"]["open"], out


def test_reset_breaker_backs_the_state_up_and_closes_the_breaker(tmp_path, capsys):
    w, undo = _stopped_as_outage(tmp_path, False)
    undo()
    assert CLI.main(["lane", "autopilot", "--spec", str(w.spec_path), "--reset-breaker"]) == 2   # no run_id in spec
    capsys.readouterr()
    w.spec["run_id"] = "r1"
    w.spec_path.write_text(json.dumps(w.spec), encoding="utf-8")
    assert CLI.main(["lane", "autopilot", "--spec", str(w.spec_path), "--reset-breaker"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["code"] == "BREAKER_RESET" and out["was"]["breaker"]["open"], out
    backups = list((w.film / "_autopilot" / "r1").glob("autopilot_state.pre_reset_breaker_*.json"))
    assert len(backups) == 1 and json.loads(backups[0].read_text(encoding="utf-8"))["breaker"]["open"]
    st = w.state()
    assert st["breaker"] == AP._new_breaker() and st["stop"] == "" and "vbreaker" not in st
    assert w.go()[0]["code"] == "DONE"


def test_reset_breaker_is_refused_while_the_autopilot_runs(tmp_path, monkeypatch):
    w, _ = _stopped_as_outage(tmp_path, False)
    w.spec["run_id"] = "r1"
    w.spec_path.write_text(json.dumps(w.spec), encoding="utf-8")
    monkeypatch.setattr(AP, "_take_lock", lambda *a, **kw: (None, {"code": "AUTOPILOT_RUNNING"}))
    out, code = AP.reset_breaker(w.spec_path)
    assert code == 3 and out["code"] == "AUTOPILOT_RUNNING" and w.state()["breaker"]["open"]


def test_requeue_returns_the_give_back_budgets(tmp_path):
    w = _stills(tmp_path, stills=("S1",), max_attempts_per_shot=2)
    _flag_on(w)
    _dead(w, text=UPSTREAM)
    w.spec["run_id"] = "r1"
    w.go()
    p = w.film / "_autopilot" / "r1" / "autopilot_state.json"
    st = w.state()
    st["stills"]["S1"].update(attempts=1, undelivered=3)
    p.write_text(json.dumps(st), encoding="utf-8")
    out, code = AP.requeue(w.spec_path, ["S1"], "test")
    it = w.state()["stills"]["S1"]
    assert code == 0 and "outage_refunds" not in it and "undelivered" not in it, out
