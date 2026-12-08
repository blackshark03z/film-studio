"""WP-C still_continuity_v1 in the lane autopilot: no video of a scene before the continuity judge PASSed its keyframe
row; RESTAGE redraws the still (redo route, attempt / render cap); a judge error is no PASS and never stops the run.

Fakes only (no Muse, no account, no model): the World / SO1World fakes of the S1 / SO1 tests; the Muse
``still_continuity`` child runs in process on the fake film with a scripted Codex runner."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

from film_pipeline.agentic import lane_autopilot as AP  # noqa: E402
from muse_studio.core import still_continuity as SC  # noqa: E402
from so1_scenario import GOLDEN, GOLDEN_MODES, SO1World, capture, golden_world  # noqa: E402

ON = {"still_continuity_v1": True}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("AFP_AUTOPILOT_NO_PROBE_CHECK", "1")
    monkeypatch.setenv("AFP_MIN_FREE_GB", "1")


def tile(verdict: str = "PASS", reason: str = "", **checks: str) -> Dict[str, Any]:
    c = {k: "ok" for k in SC.CHECKS}
    c.update(checks)
    return {"verdict": verdict, "checks": c, "reason": reason}


class CWorld(SO1World):
    def __init__(self, tmp: Path, monkeypatch, verdicts: Optional[Dict[str, List[Dict[str, Any]]]] = None,
                 flags: Optional[Dict[str, Any]] = None, **kw: Any) -> None:
        kw.setdefault("stills", ("S1", "S2"))
        kw.setdefault("video", ("V1", "V2"))
        super().__init__(tmp, flags=ON if flags is None else flags, **kw)
        self.verdicts = verdicts or {}
        self.raw: Optional[Any] = None
        self.codex_calls: List[str] = []
        monkeypatch.setattr(SC, "codex_judge", self._codex)

    def exec_wave(self, wd: Dict[str, Any], prefix: str = "j-") -> Dict[str, Any]:
        out = super().exec_wave(wd, prefix)
        if wd["kind"] == "stills":   # real (tiny, distinct) PNG takes: an undecodable tile is never judged
            from PIL import Image
            kf = self.film / "takes" / "jobs" / str(out.get("job_dir") or "") / "kf_check.json"
            for r in (json.loads(kf.read_text(encoding="utf-8")).get("results") or []) if kf.is_file() else []:
                h = hashlib.sha256(Path(r["path"]).read_bytes()).digest()
                Image.new("RGB", (32, 18), (h[0], h[1], h[2])).save(r["path"], format="PNG")
        return out

    def _codex(self, prompt, image=None, timeout=0):
        self.codex_calls.append(prompt)
        if self.raw is not None:
            return self.raw(prompt)
        ids = re.search(r"exactly once: ([^.]+)\.", prompt).group(1).split(", ")
        return json.dumps({"tiles": {i: (self.verdicts.get(i) or [tile()]).pop(0) if self.verdicts.get(i) else tile()
                                     for i in ids}})

    def muse_cmd(self, argv):
        if len(argv) > 3 and argv[2] == "muse_studio.core.still_continuity":
            self.muse_calls.append(list(argv))
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = SC.main(argv[3:])
            return rc, buf.getvalue()
        return super().muse_cmd(argv)

    def waves(self) -> List[Dict[str, Any]]:
        return [s["wave"] for s in self.sent]

    def video_sent(self, sid: str) -> int:
        return sum(1 for w in self.waves() if w["kind"] == "video" and sid in w["ids"])

    def judge_calls(self) -> int:
        return sum(1 for a in self.muse_calls if len(a) > 4 and a[2] == "muse_studio.core.still_continuity"
                   and a[3] == "judge")


# ---- flag OFF: byte-identical -----------------------------------------------------------------------------------------
@pytest.mark.parametrize("mode", GOLDEN_MODES)
@pytest.mark.parametrize("value", [False, "true", 1])
def test_flag_off_or_not_json_true_is_byte_identical_to_the_golden(tmp_path, mode, value):
    w = golden_world(tmp_path, mode, {"still_continuity_v1": value})
    got = capture(w, w.go())
    assert got == json.loads(GOLDEN.read_text(encoding="utf-8"))[mode]
    assert not (w.muse / SC.VERDICT_FILE).exists() and "still_continuity" not in w.state()
    assert not any("still_continuity" in " ".join(a) for a in w.muse_calls)


# ---- flag ON ----------------------------------------------------------------------------------------------------------
def test_video_waits_for_one_judge_pass_of_the_row(tmp_path, monkeypatch):
    w = CWorld(tmp_path, monkeypatch)
    out, code = w.go()
    assert (code, out["code"]) == (0, "DONE")
    assert out["items"] == {"stills": {"S1": "PASS", "S2": "PASS"}, "video": {"V1": "PASS", "V2": "PASS"}}
    assert len(w.codex_calls) == 1 and w.judge_calls() == 1
    kinds = [x["kind"] for x in w.waves()]
    assert "video" in kinds and all(k == "stills" for k in kinds[:kinds.index("video")])
    rec = json.loads((w.muse / SC.VERDICT_FILE).read_text(encoding="utf-8"))["shots"]
    assert {k: v["verdict"] for k, v in rec.items()} == {"V1": "PASS", "V2": "PASS"}


def test_restage_redraws_the_still_with_the_reason_and_holds_the_row_until_the_rejudge(tmp_path, monkeypatch):
    why = "Andre stays crouching while the truck leaves; he must be at the wheel"
    w = CWorld(tmp_path, monkeypatch, verdicts={"V2": [tile("RESTAGE", why, action="fail")]})
    out, code = w.go()
    assert out["items"]["video"] == {"V1": "PASS", "V2": "PASS"} and out["items"]["stills"]["S2"] == "PASS"
    stills_s2 = [i for i, x in enumerate(w.waves()) if x["kind"] == "stills" and "S2" in x["ids"]]
    first_video = next(i for i, x in enumerate(w.waves()) if x["kind"] == "video")
    assert len(stills_s2) == 2 and first_video > stills_s2[1]   # the whole row waits for the redraw + re-judge
    assert w.video_sent("V1") == 1 and w.video_sent("V2") == 1
    assert len(w.codex_calls) == 2
    corr = [json.loads(p.read_text(encoding="utf-8")) for p in (w.film / "_autopilot" / "r1").rglob("corrections_*.json")]
    assert any(why in str(c.get("S2")) for c in corr)
    st = w.state()
    assert st["stills"]["S2"]["take_index"] == 2 and st["video"]["V2"]["reason"] != "FIRST_FRAME_NOT_BOUND"
    rows = [json.loads(x) for x in (w.film / "_autopilot" / "r1" / "still_continuity.jsonl").read_text(
        encoding="utf-8").splitlines()]
    assert rows[0]["shots"]["V2"]["status"] == "RESTAGE" and rows[1]["shots"]["V2"]["status"] == "PASS"


def test_restage_at_the_attempt_cap_is_flagged_with_the_reason_and_never_sent(tmp_path, monkeypatch):
    why = "golden-hour light after the blue night of the shot before"
    w = CWorld(tmp_path, monkeypatch, verdicts={"V2": [tile("RESTAGE", why, time="fail")]}, max_attempts_per_shot=1)
    out, code = w.go()
    st = w.state()
    assert st["stills"]["S2"]["status"] == "FLAGGED"
    assert st["stills"]["S2"]["reason"].startswith("STILL_CONTINUITY_AT_CAP: V2: golden-hour")
    assert out["items"]["video"]["V2"] == "FLAGGED" and w.video_sent("V2") == 0
    assert out["items"]["video"]["V1"] == "PASS"           # the rest of the row goes once the flagged still settles
    assert not st["stop"] and "STILL_CONTINUITY_AT_CAP" in w.attention()


@pytest.mark.parametrize("raw", [lambda p: None, lambda p: "I cannot judge this.", lambda p: 1 / 0])
def test_a_judge_error_is_no_pass_flags_the_stills_after_one_more_ask_and_never_stops(tmp_path, monkeypatch, raw):
    w = CWorld(tmp_path, monkeypatch)
    w.raw = raw
    out, code = w.go()
    st = w.state()
    assert len(w.codex_calls) == 2   # asked once more, then flagged (bounded)
    assert {st["stills"][s]["status"] for s in ("S1", "S2")} == {"FLAGGED"}
    assert all(st["stills"][s]["reason"].startswith("STILL_CONTINUITY_NO_VERDICT") for s in ("S1", "S2"))
    assert w.video_sent("V1") == 0 and w.video_sent("V2") == 0
    assert not st["stop"] and not str(out["code"]).startswith("STOP")
    assert st["still_continuity"]["errors"] == {}   # settled: a later still of the scene gets its own two asks


def test_unclear_flags_the_still_without_a_redraw(tmp_path, monkeypatch):
    w = CWorld(tmp_path, monkeypatch, verdicts={"V1": [tile("PASS", "", props="unclear")]})
    out, code = w.go()
    st = w.state()
    assert st["stills"]["S1"]["status"] == "FLAGGED" and st["stills"]["S1"]["reason"].startswith(
        "STILL_CONTINUITY_UNCLEAR: V1")
    assert sum(1 for x in w.waves() if x["kind"] == "stills" and "S1" in x["ids"]) == 1
    assert w.video_sent("V1") == 0 and out["items"]["video"]["V2"] == "PASS"


def test_resume_reuses_the_recorded_verdicts_without_a_second_codex_call(tmp_path, monkeypatch):
    w = CWorld(tmp_path, monkeypatch)
    w.go()
    m, b = SC._load(w.muse)
    assert {v["status"] for v in SC.check(w.muse, m, b)["shots"].values()} == {"PASS"}
    w.codex_calls.clear()
    res = SC.judge_scene(w.muse, SC.rows(w.muse, m, b)[0]["scene"])
    assert res["code"] == "NOTHING_TO_JUDGE" and not w.codex_calls


# ---- _sc_restage on its own: the render cap and a take already made ------------------------------------------------
def _ctx(**over: Any) -> SimpleNamespace:
    flagged: List[Any] = []
    c = SimpleNamespace(
        stills={"S1": {"status": "PASS", "attempts": 1, "take_index": 1, "redo": False, "correction": "", "reason": ""}},
        video={"V1": {"status": "PENDING", "pending": []}}, cfg={"needs": {"V1": ["S1"]}}, max_attempts=2,
        ls_on=True, st={"stop": ""}, flagged=flagged, sc_adv=False, _held_ids=lambda: set())

    def set_status(kind, ident, status, reason=""):
        c.stills[ident].update(status=status, reason=reason)
        flagged.append((ident, status, reason))
    c.set_status = set_status
    c.__dict__.update(over)
    return c


def test_restage_inside_the_cap_is_a_redo_with_the_reason_on_the_prompt():
    c = _ctx(_render_cap=lambda s, v: (list(s), list(v)))
    AP.Ctx._sc_restage(c, "S1", "V1", "side flip")
    it = c.stills["S1"]
    assert (it["status"], it["redo"], it["take_index"]) == ("PENDING", True, 2)
    assert it["correction"] == "Continuity fix: side flip" and it["reason"] == "STILL_CONTINUITY_RESTAGE: V1: side flip"


def test_restage_refused_by_the_render_cap_is_flagged_with_the_reason():
    def cap(s, v):
        c.stills[s[0]].update(status="CAPPED", reason="RENDER_CAP_REACHED: 2 paid renders, cap 2")
        return [], []
    c = _ctx()
    c._render_cap = cap
    AP.Ctx._sc_restage(c, "S1", "V1", "side flip")
    assert c.stills["S1"]["status"] == "FLAGGED"
    assert c.stills["S1"]["reason"].startswith("STILL_CONTINUITY_AT_CAP: V1: side flip")
    assert "RENDER_CAP_REACHED" in c.stills["S1"]["reason"]


def test_restage_after_a_take_of_its_shot_exists_is_flagged_not_redrawn():
    c = _ctx(_render_cap=lambda s, v: (list(s), list(v)))
    c.video["V1"]["status"] = "PASS"
    AP.Ctx._sc_restage(c, "S1", "V1", "side flip")
    assert c.stills["S1"]["status"] == "FLAGGED" and c.stills["S1"]["take_index"] == 1
    assert c.stills["S1"]["reason"].startswith("STILL_CONTINUITY_RESTAGE_AFTER_VIDEO")


def test_a_failing_check_is_asked_once_more_then_the_ready_video_is_flagged_never_held_forever(tmp_path, monkeypatch):
    w = CWorld(tmp_path, monkeypatch)

    def broken(*a, **k):
        raise OSError("verdict file locked")
    monkeypatch.setattr(SC, "check", broken)
    out, code = w.go()
    st = w.state()
    checks = [a for a in w.muse_calls if len(a) > 3 and a[2] == "muse_studio.core.still_continuity" and a[3] == "check"]
    assert 2 <= len(checks) <= 3 and not w.codex_calls   # bounded: the error count spans picks
    assert {st["video"][v]["status"] for v in ("V1", "V2")} == {"FLAGGED"}
    assert st["video"]["V1"]["reason"].startswith("STILL_CONTINUITY_CHECK_FAILED: STILL_CONTINUITY_ERROR")
    assert w.video_sent("V1") == 0 and not st["stop"] and not str(out["code"]).startswith("STOP")


def test_a_still_redrawn_on_disk_changes_the_memo_key(tmp_path, monkeypatch):
    w = CWorld(tmp_path, monkeypatch)
    w.go()
    ctx = SimpleNamespace(muse=w.muse, stills={"S1": {"status": "PASS", "take_index": 1, "pending": []}},
                          _held_ids=lambda: set())
    before = AP.Ctx._sc_sig(ctx, ["V1"])
    tgt = w.muse / "assets" / "setups" / "S1.png"
    tgt.write_bytes(tgt.read_bytes() + b"x")
    assert AP.Ctx._sc_sig(ctx, ["V1"]) != before


# ---- advisory mode (still_continuity_advisory_v1): kept, recorded, sent ------------------------------------------------
ADV = {"still_continuity_v1": True, "still_continuity_advisory_v1": True}


def test_advisory_restage_redraws_then_at_the_cap_keeps_the_keyframe_and_sends_the_video(tmp_path, monkeypatch):
    why = "golden-hour light after the blue night of the shot before"
    w = CWorld(tmp_path, monkeypatch, flags=ADV, max_attempts_per_shot=2,
               verdicts={"V2": [tile("RESTAGE", why, time="fail"), tile("RESTAGE", why, time="fail")]})
    out, code = w.go()
    st = w.state()
    assert sum(1 for x in w.waves() if x["kind"] == "stills" and "S2" in x["ids"]) == 2   # one redraw, inside the cap
    assert st["stills"]["S2"]["status"] == "PASS" and out["items"]["video"] == {"V1": "PASS", "V2": "PASS"}
    assert w.video_sent("V2") == 1
    kept = st["still_continuity"]["advisory_kept"]
    assert list(kept) == ["V2"] and kept["V2"]["cause"] == "AT_CAP" and why in kept["V2"]["reason"]
    assert out["still_continuity_advisory"]["count"] == 1 and out["still_continuity_advisory"]["ids"] == ["V2"]
    assert "SC_ADVISORY_KEPT" in w.attention() and "SC_ADVISORY_SUMMARY" in w.attention()
    m, b = SC._load(w.muse)
    assert SC.check(w.muse, m, b)["shots"]["V2"]["status"] == SC.KEPT
    assert SC.video_block(w.muse, m, b, ["V1", "V2"]) == {}   # the spec gate lets a kept keyframe through


def test_advisory_judge_error_twice_keeps_and_sends(tmp_path, monkeypatch):
    w = CWorld(tmp_path, monkeypatch, flags=ADV)
    w.raw = lambda p: None
    out, code = w.go()
    st = w.state()
    assert len(w.codex_calls) == 2
    assert {st["stills"][s]["status"] for s in ("S1", "S2")} == {"PASS"}
    assert w.video_sent("V1") == 1 and w.video_sent("V2") == 1
    assert {v["cause"] for v in st["still_continuity"]["advisory_kept"].values()} == {"NO_VERDICT"}
    assert out["still_continuity_advisory"]["ids"] == ["V1", "V2"] and not st["stop"]


def test_advisory_flag_alone_or_not_json_true_changes_nothing(tmp_path, monkeypatch):
    w = CWorld(tmp_path, monkeypatch, flags={"still_continuity_v1": True, "still_continuity_advisory_v1": "true"},
               verdicts={"V2": [tile("RESTAGE", "side flip", opening="fail")]}, max_attempts_per_shot=1)
    out, code = w.go()
    assert w.state()["stills"]["S2"]["status"] == "FLAGGED" and w.video_sent("V2") == 0   # strict
    assert "still_continuity_advisory" not in out
    m, b = SC._load(w.muse)
    assert SC.keep(w.muse, ["V2"], "x", "AT_CAP")["code"] == "ADVISORY_OFF"


def test_a_kept_keyframe_redrawn_later_is_no_longer_kept(tmp_path, monkeypatch):
    w = CWorld(tmp_path, monkeypatch, flags=ADV, max_attempts_per_shot=1,
               verdicts={"V2": [tile("RESTAGE", "side flip", opening="fail")]})
    w.go()
    m, b = SC._load(w.muse)
    assert SC.check(w.muse, m, b)["shots"]["V2"]["status"] == SC.KEPT
    tgt = w.muse / "assets" / "setups" / "S2.png"
    tgt.write_bytes(tgt.read_bytes() + b"x")
    assert SC.check(w.muse, m, b)["shots"]["V2"]["status"] == "STALE"


def test_advisory_restage_refused_by_the_render_cap_keeps_the_current_keyframe():
    def cap(s, v):
        c.stills[s[0]].update(status="CAPPED", reason="RENDER_CAP_REACHED: 2 paid renders, cap 2")
        return [], []
    c = _ctx(sc_adv=True)
    c._render_cap = cap
    assert AP.Ctx._sc_restage(c, "S1", "V1", "side flip").startswith("AT_CAP (RENDER_CAP_REACHED")
    assert (c.stills["S1"]["status"], c.stills["S1"]["take_index"], c.stills["S1"]["redo"]) == ("PASS", 1, False)


def test_restage_waits_while_a_take_using_the_still_is_in_custody():
    c = _ctx(_render_cap=lambda s, v: (list(s), list(v)), _held_ids=lambda: {"V1"})
    assert AP.Ctx._sc_restage(c, "S1", "V1", "side flip") is None
    assert (c.stills["S1"]["status"], c.stills["S1"]["take_index"]) == ("PASS", 1)   # not moved aside


def test_the_render_cap_applies_to_a_continuity_redraw_without_lane_stability():
    calls = []

    def cap(s, v):
        calls.append(list(s))
        c.stills[s[0]].update(status="CAPPED", reason="RENDER_CAP_REACHED: 2 paid renders, cap 2")
        return [], []
    c = _ctx(ls_on=False)
    c._render_cap = cap
    AP.Ctx._sc_restage(c, "S1", "V1", "side flip")
    assert calls == [["S1"]] and c.stills["S1"]["status"] == "FLAGGED"


def test_a_kept_keyframe_found_in_muse_on_resume_is_reported(tmp_path, monkeypatch):
    """Codex r2 #6: Muse recorded the keep, the process died before its state was saved: the resumed run reports it."""
    w = CWorld(tmp_path, monkeypatch, flags=ADV, max_attempts_per_shot=1,
               verdicts={"V2": [tile("RESTAGE", "side flip", opening="fail")]})
    real = AP.Ctx._sc_note_kept
    monkeypatch.setattr(AP.Ctx, "_sc_note_kept", lambda self, *a: None)   # the state write is lost
    w.go()
    assert "advisory_kept" not in w.state()["still_continuity"]
    monkeypatch.setattr(AP.Ctx, "_sc_note_kept", real)
    st = w.state()
    st["video"]["V2"].update(status="PENDING", pending=[])   # V2 not sent yet when the process died
    (w.film / "_autopilot" / "r1" / "autopilot_state.json").write_text(json.dumps(st), encoding="utf-8")
    out, code = w.go()
    kept = w.state()["still_continuity"]["advisory_kept"]
    assert kept["V2"]["cause"] == "AT_CAP" and kept["V2"]["sha"] and out["still_continuity_advisory"]["ids"] == ["V2"]


@pytest.mark.parametrize("flags,sent", [(ON, 0), (ADV, 1)])
def test_a_keyframe_with_no_still_item_of_the_run_is_judged_not_skipped(tmp_path, monkeypatch, flags, sent):
    """Codex r2 #7: V2's keyframe is on disk but no still item of this run makes it (needs = [])."""
    from PIL import Image
    w = CWorld(tmp_path, monkeypatch, flags=flags, stills=("S1",), video=("V1", "V2"), needs={"V1": ["S1"], "V2": []},
               verdicts={"V2": [tile("RESTAGE", "side flip", opening="fail")]})
    Image.new("RGB", (32, 18), (9, 99, 199)).save(w.muse / "assets" / "setups" / "EXT.png", format="PNG")
    doc = json.loads((w.muse / "shots_manifest.json").read_text(encoding="utf-8"))
    doc["shots"][1]["first_frame_path"] = "assets/setups/EXT.png"
    (w.muse / "shots_manifest.json").write_text(json.dumps(doc), encoding="utf-8")
    out, code = w.go()
    st = w.state()
    assert w.judge_calls() >= 1 and w.video_sent("V2") == sent
    if not sent:
        assert st["video"]["V2"]["status"] == "FLAGGED"
        assert st["video"]["V2"]["reason"].startswith("STILL_CONTINUITY_NO_REDRAW_ROUTE: V2: side flip")
    else:
        assert st["still_continuity"]["advisory_kept"]["V2"]["cause"] == "NO_REDRAW_ROUTE"


def test_sequence_continuity_still_deps_orders_scene_master_before_child_bank_stills(tmp_path):
    muse = tmp_path / "muse_seq"
    muse.mkdir()
    (muse / "story_bible.json").write_text(
        json.dumps({"world_rules": {"sequence_continuity_v1": True, "cinema_staging_v2": True}}),
        encoding="utf-8",
    )
    (muse / "design_stills.json").write_text(
        json.dumps(
            {
                "version": 1,
                "items": [
                    {
                        "shot_id": sid,
                        "design_kind": "plate",
                        "kf_id": f"key_{sid}",
                        "compiled_prompt": f"prompt {sid}",
                        "aspect_ratio": "16:9",
                        "extra_refs": [],
                        "design_target": f"assets/setups/{sid}.png",
                    }
                    for sid in ("KF_SHOT_001", "KF_SHOT_002", "KF_SHOT_003")
                ],
            }
        ),
        encoding="utf-8",
    )
    (muse / "shots_manifest.json").write_text(
        json.dumps(
            {
                "shots": [
                    {
                        "shot_id": "SHOT_001",
                        "scene_id": "S01",
                        "keyframe_key": "key_KF_SHOT_001",
                        "continuity_role": "scene_establish",
                        "blocking": {
                            "tier": "wide",
                            "plate": "master",
                            "in_frame": ["CHAR_A", "CHAR_B", "CHAR_C"],
                            "marks": {
                                "CHAR_A": {"side": "left"},
                                "CHAR_B": {"side": "left"},
                                "CHAR_C": {"side": "right"},
                            },
                        },
                    },
                    {
                        "shot_id": "SHOT_002",
                        "scene_id": "S01",
                        "keyframe_key": "key_KF_SHOT_002",
                        "continuity_role": "same_bank_cluster",
                        "blocking": {
                            "tier": "two",
                            "plate": "side_left",
                            "bank_side": "left",
                            "in_frame": ["CHAR_A", "CHAR_B"],
                            "marks": {"CHAR_A": {"side": "left"}, "CHAR_B": {"side": "left"}},
                        },
                    },
                    {
                        "shot_id": "SHOT_003",
                        "scene_id": "S01",
                        "keyframe_key": "key_KF_SHOT_003",
                        "continuity_role": "bank_single",
                        "blocking": {
                            "tier": "medium",
                            "plate": "side_left",
                            "bank_side": "left",
                            "in_frame": ["CHAR_A"],
                            "marks": {"CHAR_A": {"side": "left"}},
                        },
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    deps = AP.Ctx._still_deps(muse, ["KF_SHOT_001", "KF_SHOT_002", "KF_SHOT_003"])
    assert deps.get("KF_SHOT_002") == ["KF_SHOT_001"]
    assert "KF_SHOT_003" not in deps  # CHAR_B departed: post-departure still does not wait on 2-person master crop
