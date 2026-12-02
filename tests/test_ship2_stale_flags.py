"""WP ship2-readiness W7 (D31, D30): a HANDOFF_FIRST_FRAME_MISSING flag is re-checked at every pick and cleared once the
first frame exists and is a promoted still of the shot's needs; a STOP_HELD message names the chain-blocked shots and
their held predecessor. Fixtures only."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from film_pipeline.agentic import lane_autopilot as AP  # noqa: E402
from test_s1_chaining import Refresh, _chain_world  # noqa: E402
from test_so1_inrun_handoff import ON, HWorld, _env, _flag_on, _sha  # noqa: E402,F401


def _lost_frame(tmp_path, monkeypatch, stability):
    """The state ship1e was left in (D31): V1 flagged for a missing first frame with 0 attempts, its still passed and
    promoted. The frame file is away; the test puts it back."""
    flags = {**ON, "lane_stability_v1": True} if stability else ON
    w = HWorld(tmp_path, monkeypatch, stills=("S1",), video=("V1",), flags=flags, max_rounds=1)
    w.go()                                   # one round: the still only
    st = w.state()
    assert st["stills"]["S1"]["status"] == "PASS" and not w.video_sends, st["video"]
    st["video"]["V1"].update(status="FLAGGED", reason="HANDOFF_FIRST_FRAME_MISSING")
    st["video"]["V1"].pop("handoff", None)
    (w.film / "_autopilot" / "r1" / "autopilot_state.json").write_text(json.dumps(st), encoding="utf-8")
    frame = w.muse / "assets" / "setups" / "S1.png"
    frame.unlink()
    return w, frame, Path(st["stills"]["S1"]["promoted"])


def test_the_flag_clears_once_the_frame_is_the_promoted_still(tmp_path, monkeypatch):
    w, frame, take = _lost_frame(tmp_path, monkeypatch, True)
    w.go()                                   # still missing: stays flagged
    assert w.state()["video"]["V1"]["status"] == "FLAGGED" and not w.video_sends
    frame.write_bytes(take.read_bytes())
    out, _ = w.go()
    it = w.state()["video"]["V1"]
    assert it["status"] == "PASS" and it["frame_unflagged"] == _sha(take), out
    assert len(w.video_sends) == 1 and "FLAG_CLEARED" in w.attention()


@pytest.mark.parametrize("case", ["flag_off", "other_bytes", "same_bytes_cleared_before"])
def test_the_flag_stays(tmp_path, monkeypatch, case):
    w, frame, take = _lost_frame(tmp_path, monkeypatch, case != "flag_off")
    frame.write_bytes(b"another image" if case == "other_bytes" else take.read_bytes())
    if case == "same_bytes_cleared_before":
        p = w.film / "_autopilot" / "r1" / "autopilot_state.json"
        st = w.state()
        st["video"]["V1"]["frame_unflagged"] = _sha(take)
        p.write_text(json.dumps(st), encoding="utf-8")
    w.go()
    assert w.state()["video"]["V1"]["status"] == "FLAGGED" and not w.video_sends


def test_stop_held_names_the_chain_blocked_shot_and_its_held_predecessor(tmp_path, monkeypatch):
    w = _chain_world(tmp_path, held_max_wait_s=30)
    monkeypatch.setattr(AP.take_chaining, "refresh", Refresh(w))
    w.video_script["V1"] = ["LANE_CUSTODY_AMBIGUOUS"]
    w.custody = lambda jd, info: (False, "still held")
    out, _ = w.go()
    reason = w.state()["stop_reason"]
    assert out["code"] == "STOP_HELD" and "V2 behind held V1" in reason, reason


def test_chain_blocked_note_follows_the_chain_and_is_empty_without_one(monkeypatch):
    ctx = AP.Ctx.__new__(AP.Ctx)
    ctx.st = {"stills": {}, "video": {s: {"status": "PENDING"} for s in ("A", "B", "C", "D")}}
    ctx.st["video"]["D"]["status"] = "PASS"
    monkeypatch.setattr(AP.Ctx, "_chain_on", lambda self: True)
    monkeypatch.setattr(AP.Ctx, "_chain_deps", lambda self: {"A": None, "B": "A", "C": "B", "D": "A"})
    assert ctx._chain_blocked_note({"A"}) == " (chain-blocked: B behind held A, C behind held A)"
    assert ctx._chain_blocked_note(set()) == ""
    monkeypatch.setattr(AP.Ctx, "_chain_on", lambda self: False)
    assert ctx._chain_blocked_note({"A"}) == ""
