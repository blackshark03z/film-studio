"""WP-S1 autopilot x WP-S3 take chaining (world_rules.take_chaining_v1). Tmp dirs and fakes only."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from film_pipeline.agentic import lane_autopilot as AP  # noqa: E402
from test_s1_autopilot import World  # noqa: E402


@pytest.fixture(autouse=True)
def _no_real_probe_db(monkeypatch):
    monkeypatch.setenv("AFP_AUTOPILOT_NO_PROBE_CHECK", "1")
    monkeypatch.setenv("AFP_MIN_FREE_GB", "1")


def _chain_world(tmp_path, flag=True, **over) -> World:
    """V2 chains on V1; V1 and V3 are unchained (real chain blocks, real chain_dependencies)."""
    w = World(tmp_path, stills=("S1", "S2", "S3"), video=("V1", "V2", "V3"), **over)
    doc = json.loads((w.muse / "shots_manifest.json").read_text(encoding="utf-8"))
    for i, shot in enumerate(doc["shots"]):
        prev = "V1" if shot["shot_id"] == "V2" else None
        shot["order"] = i
        shot["chain"] = {"version": 1, "prev_shot_id": prev, "decision": "CHAIN" if prev else "NONE",
                         "reason": "r", "depth": 2 if prev else 1, "applied": None, "waiting": None}
    (w.muse / "shots_manifest.json").write_text(json.dumps(doc), encoding="utf-8")
    if flag is not None:
        (w.muse / "story_bible.json").write_text(json.dumps({"world_rules": {"take_chaining_v1": flag}}),
                                                 encoding="utf-8")
    return w


class Refresh:
    """take_chaining.refresh stand-in: records the video statuses it saw, answers from a script."""

    def __init__(self, w: World, answers: List[Dict[str, Any]] | None = None) -> None:
        self.w, self.answers, self.calls = w, list(answers or []), []

    def __call__(self, project_dir, **kw):
        assert Path(project_dir) == self.w.muse
        st = json.loads((self.w.film / "_autopilot" / "r1" / "autopilot_state.json").read_text(encoding="utf-8"))
        self.calls.append({k: v["status"] for k, v in st["video"].items()})
        self.calls[-1]["passed_clips"] = sorted(self.w.report["passed_clips"])   # what the real refresh reads
        ans = self.answers.pop(0) if self.answers else {"applied": ["V2"], "waiting": []}
        if isinstance(ans, Exception):
            raise ans
        if ans.get("applied"):   # the real refresh writes the applied ref into the chain block
            mp = self.w.muse / "shots_manifest.json"
            doc = json.loads(mp.read_text(encoding="utf-8"))
            for shot in doc["shots"]:
                if shot["shot_id"] in ans["applied"]:
                    shot["chain"]["applied"] = {"ref": "assets/chain/V1_last.png"}
            mp.write_text(json.dumps(doc), encoding="utf-8")
        return ans


def _video_ids(w: World) -> List[List[str]]:
    return [x["wave"]["ids"] for x in w.sent if x["wave"]["kind"] == "video"]


def test_flag_off_never_waits_or_refreshes(tmp_path, monkeypatch):
    for flag in (None, False):
        w = _chain_world(tmp_path / str(flag), flag=flag)
        monkeypatch.setattr(AP.take_chaining, "refresh", lambda *a, **k: pytest.fail("refresh with the flag OFF"))
        out, code = w.go()
        assert (code, out["code"]) == (0, "DONE")
        assert _video_ids(w) == [["V1", "V2", "V3"]]   # today's behaviour: one video wave
        assert not (w.film / "_autopilot" / "r1" / "chain.jsonl").exists()


def test_chained_shot_waits_for_its_predecessor_and_refresh_runs_before_its_wave(tmp_path, monkeypatch):
    w = _chain_world(tmp_path)
    rf = Refresh(w)
    monkeypatch.setattr(AP.take_chaining, "refresh", rf)
    out, code = w.go()
    assert (code, out["code"]) == (0, "DONE"), out
    assert _video_ids(w) == [["V1", "V3"], ["V2"]]   # unchained shots stay parallel
    assert len(rf.calls) == 1 and rf.calls[0]["V1"] == "PASS" and rf.calls[0]["V2"] == "PENDING"
    log = (w.film / "_autopilot" / "r1" / "chain.jsonl").read_text(encoding="utf-8").splitlines()
    assert json.loads(log[0])["chained"] == ["V2"]


def test_a_flagged_predecessor_releases_the_chained_shot_unchained(tmp_path, monkeypatch):
    w = _chain_world(tmp_path)
    w.video_script["V1"] = [("QC_REJECT", ["DEFECT_CAMERA_DRIFT"])]
    rf = Refresh(w, [{"applied": [], "waiting": ["V2"]}])
    monkeypatch.setattr(AP.take_chaining, "refresh", rf)
    out, code = w.go()
    st = w.state()
    assert st["video"]["V1"]["status"] == "FLAGGED"
    assert st["video"]["V2"]["status"] == "PASS"
    assert _video_ids(w) == [["V1", "V3"], ["V2"]]
    assert code == 1


def test_a_capped_predecessor_releases_the_chained_shot(tmp_path, monkeypatch):
    w = _chain_world(tmp_path, max_attempts_per_shot=2)
    w.video_script["V1"] = ["MISSING", "MISSING"]   # retried once, then capped
    monkeypatch.setattr(AP.take_chaining, "refresh", Refresh(w, [{"applied": [], "waiting": ["V2"]}]))
    out, code = w.go()
    st = w.state()
    assert st["video"]["V1"]["status"] == "CAPPED" and st["video"]["V2"]["status"] == "PASS"
    assert ["V2"] in _video_ids(w)


def test_refresh_error_twice_stops_before_the_chained_send(tmp_path, monkeypatch):
    w = _chain_world(tmp_path)
    rf = Refresh(w, [{"error": "MANIFEST_CHANGED"}, RuntimeError("boom")])
    monkeypatch.setattr(AP.take_chaining, "refresh", rf)
    out, code = w.go()
    assert w.state()["stop"] == "STOP_CHAIN_REFRESH"
    assert len(rf.calls) == 2
    assert _video_ids(w) == [["V1", "V3"]]   # V2 never sent
    assert code != 0


def test_one_manifest_changed_is_retried_once(tmp_path, monkeypatch):
    w = _chain_world(tmp_path)
    rf = Refresh(w, [{"error": "MANIFEST_CHANGED"}, {"applied": ["V2"], "waiting": []}])
    monkeypatch.setattr(AP.take_chaining, "refresh", rf)
    out, code = w.go()
    assert (code, out["code"]) == (0, "DONE") and len(rf.calls) == 2
    assert _video_ids(w) == [["V1", "V3"], ["V2"]]


def test_no_ref_after_a_passed_predecessor_flags_instead_of_sending_unchained(tmp_path, monkeypatch):
    w = _chain_world(tmp_path)
    monkeypatch.setattr(AP.take_chaining, "refresh", Refresh(w, [{"applied": [], "waiting": ["V2"]}]))
    out, code = w.go()   # returns: the empty build re-picks, it does not spin or end early
    st = w.state()
    assert st["video"]["V2"]["status"] == "FLAGGED" and st["video"]["V2"]["reason"] == "CHAIN_REF_NOT_APPLIED: V1"
    assert _video_ids(w) == [["V1", "V3"]]
    assert st["video"]["V1"]["status"] == st["video"]["V3"]["status"] == "PASS"
    assert code == 1


def test_streaming_feeds_the_chained_shot_after_its_predecessor_row(tmp_path, monkeypatch):
    w = _chain_world(tmp_path, streaming=True)
    rf = Refresh(w)
    monkeypatch.setattr(AP.take_chaining, "refresh", rf)
    out, code = w.go()
    assert (code, out["code"]) == (0, "DONE"), out
    vids = _video_ids(w)
    assert vids[-1] == ["V2"] and ["V2"] not in vids[:-1] and "V1" in vids[0]
    assert len(rf.calls) == 1 and "V1" in rf.calls[0]["passed_clips"]


def test_a_skipped_chained_shot_without_a_ref_is_flagged_not_sent(tmp_path, monkeypatch):
    """Codex ap_chain F1: refresh skips a shot (skipped_take_sent) without listing it as waiting."""
    w = _chain_world(tmp_path)
    monkeypatch.setattr(AP.take_chaining, "refresh",
                        Refresh(w, [{"applied": [], "waiting": [], "skipped_take_sent": ["V2"]}]))
    out, code = w.go()
    st = w.state()
    assert st["video"]["V2"]["status"] == "FLAGGED" and st["video"]["V2"]["reason"] == "CHAIN_REF_NOT_APPLIED: V1"
    assert _video_ids(w) == [["V1", "V3"]]


def test_a_refresh_demotion_to_none_is_sent(tmp_path, monkeypatch):
    w = _chain_world(tmp_path)

    def demote(project_dir, **kw):
        mp = w.muse / "shots_manifest.json"
        doc = json.loads(mp.read_text(encoding="utf-8"))
        for shot in doc["shots"]:
            if shot["shot_id"] == "V2":
                shot["chain"].update(decision="NONE", depth=1)
        mp.write_text(json.dumps(doc), encoding="utf-8")
        return {"applied": [], "waiting": [], "none": ["V2"]}
    monkeypatch.setattr(AP.take_chaining, "refresh", demote)
    out, code = w.go()
    assert (code, out["code"]) == (0, "DONE") and _video_ids(w) == [["V1", "V3"], ["V2"]]
