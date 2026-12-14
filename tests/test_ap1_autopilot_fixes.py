"""AP1 (first real autopilot run) fixes: wave chunks respect the per-kind batch limit; a spec refusal is not a send."""
from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, Dict

import pytest

from test_s1_autopilot import World, _no_real_probe_db  # noqa: F401  (autouse fixture re-exported)


class SpecFailWorld(World):
    """Fails the spec step of every stills wave whose ids include one in ``spec_fail`` (no job dir, nothing sent)."""

    def __init__(self, tmp, spec_fail=(), **kw: Any) -> None:
        super().__init__(tmp, **kw)
        self.spec_fail = set(spec_fail)

    def exec_wave(self, wd: Dict[str, Any], prefix: str = "j-") -> Dict[str, Any]:
        if wd["kind"] == "stills" and self.spec_fail & set(wd["ids"]):
            self.sent.append({"wave": wd, "spec_failed": True})
            return {"state": "FAILED", "account": "A", "reason": "SPEC_FAILED USAGE: a stills batch holds at most 4 slots"}
        return super().exec_wave(wd, prefix)

    def run_round(self, plan_path, feed=None):
        plan = json.loads(plan_path.read_text(encoding="utf-8")) if hasattr(plan_path, "read_text") else \
            json.loads(open(plan_path, encoding="utf-8").read())
        queue = list(plan["waves"])
        self.rounds.append([w["wave_id"] for w in queue])
        rows: Dict[str, Any] = {}
        while queue:
            wd = queue.pop(0)
            row = self.exec_wave(wd)
            rows[wd["wave_id"]] = row
            if feed is not None:
                new, _ = feed(SimpleNamespace(wave_id=wd["wave_id"], account="A"), row["state"],
                              {k: v for k, v in row.items() if k != "state"})
                queue.extend({"wave_id": w.wave_id, "kind": w.kind, "ids": w.ids, "spec_args": w.spec_args} for w in new)
        return {"stop_reason": "", "waves": rows,
                "accounts": {"A": {"retired": "", "retired_kind": "", "quota_out": False}}}, 0


def _plan(w, rnd):
    return json.loads((w.film / "_autopilot" / "r1" / f"round_{rnd}" / "plan.json").read_text(encoding="utf-8"))


def test_stills_waves_hold_at_most_four_and_video_waves_at_most_six(tmp_path):
    stills = tuple(f"S{i}" for i in range(9))
    video = tuple(f"V{i}" for i in range(9))
    w = World(tmp_path, stills=stills, video=video, wave_size=8)
    out, code = w.go()
    assert code == 0, out
    kinds = [x["wave"] for x in w.sent]
    st_sizes = [len(x["ids"]) for x in kinds if x["kind"] == "stills"]
    v_sizes = [len(x["ids"]) for x in kinds if x["kind"] == "video"]
    assert st_sizes and max(st_sizes) <= 4 and sum(st_sizes) == 9
    assert v_sizes and max(v_sizes) <= 6 and sum(v_sizes) == 9


def test_a_spec_refusal_flags_the_still_once_refunds_the_attempt_and_costs_no_send(tmp_path):
    w = SpecFailWorld(tmp_path, spec_fail={"S1"}, stills=("S1", "S2"), video=("V1", "V2"), wave_size=1,
                      max_attempts_per_shot=3)
    out, code = w.go()
    st = w.state()
    s1 = st["stills"]["S1"]
    assert s1["status"] == "FLAGGED" and s1["reason"].startswith("SPEC_FAILED") and s1["attempts"] == 0
    assert sum(1 for x in w.sent if x.get("spec_failed")) == 1          # never re-sent with the identical spec
    assert out["items"]["stills"]["S2"] == "PASS" and out["items"]["video"]["V2"] == "PASS"
    assert out["items"]["video"]["V1"] == "FLAGGED"
    assert "FLAGGED S1" in w.attention()
    assert code == 1 and out["sends"] == 2   # S2 and V2: the refused spec is not a send


def _set_first_frame(w: World, sid: str, ff: str) -> None:
    doc = json.loads((w.muse / "shots_manifest.json").read_text(encoding="utf-8"))
    for s in doc["shots"]:
        if s["shot_id"] == sid:
            s["first_frame_path"] = ff
    (w.muse / "shots_manifest.json").write_text(json.dumps(doc), encoding="utf-8")


def test_a_manifest_first_frame_that_is_not_the_needed_still_stops_the_run_before_any_send(tmp_path):
    # AP1 r2: compile ran before the keyframes existed, so first_frame_path was "" or the character anchor; every
    # still was paid for and then each shot was FLAGGED FIRST_FRAME_NOT_BOUND. Now the run stops before any send.
    w = World(tmp_path, stills=("S1", "S2"), video=("V1", "V2"))
    _set_first_frame(w, "V1", "")
    _set_first_frame(w, "V2", str(w.muse / "assets" / "anchors" / "CHAR_X.png"))
    out, code = w.go()
    st = w.state()
    assert code == 1 and out["code"] == "STOP_FIRST_FRAME_UNBOUND"
    assert w.sent == [] and st["sends"] == 0
    assert st["video"]["V1"]["status"] == "PENDING" and st["video"]["V2"]["status"] == "PENDING"
    assert "STOP_FIRST_FRAME_UNBOUND" in w.attention() and "keyframes_index.json" in w.attention()


def test_a_first_frame_naming_the_design_target_passes_the_start_check_before_the_still_exists(tmp_path):
    # the bound path may not exist yet (the still is made by this run): an absolute path to the target is enough
    w = World(tmp_path)
    (w.muse / "assets" / "setups" / "S1.png").unlink()
    _set_first_frame(w, "V1", str(w.muse / "assets" / "setups" / "S1.png"))
    out, code = w.go()
    st = w.state()
    assert out["code"] == "DONE" and code == 0
    assert st["stills"]["S1"]["status"] == "PASS" and st["video"]["V1"]["status"] == "PASS"


def test_unverified_by_design_flags_the_still_for_review_after_one_send(tmp_path):
    # AP1 r2: KF_S511 (head down by staging) was re-sent three times with the same design and CAPPED
    w = World(tmp_path, max_attempts_per_shot=3)
    w.still_script["S1"] = ["UNVERIFIED_BY_DESIGN", "UNVERIFIED_BY_DESIGN", "UNVERIFIED_BY_DESIGN"]
    out, code = w.go()
    st = w.state()
    assert st["stills"]["S1"]["status"] == "FLAGGED"
    assert st["stills"]["S1"]["reason"].startswith("KF_UNVERIFIED_BY_DESIGN:why")
    assert sum(1 for x in w.sent if x["wave"]["kind"] == "stills") == 1
    assert "FLAGGED S1" in w.attention() and code == 1


class RejectWorld(World):
    """``lane-design promote`` answers each code of ``reject[sid]`` in turn (then OK)."""

    def __init__(self, tmp, reject=None, **kw: Any) -> None:
        super().__init__(tmp, **kw)
        self.reject = {k: list(v) for k, v in (reject or {}).items()}

    def muse_cmd(self, argv):
        if argv[3] == "lane-design":
            sid = argv[argv.index("--shot-id") + 1]
            if self.reject.get(sid):
                self.muse_calls.append(list(argv))
                return 3, json.dumps({"ok": False, "code": self.reject[sid].pop(0), "reason": "x.png: ASPECT 1.50"})
        return super().muse_cmd(argv)


def test_a_rejected_take_is_sent_again_with_the_next_take_index_and_then_passes(tmp_path):
    # AP1 r2: KF_S523 came back 3:2; promote refused it (TAKE_REJECTED) and the still was FLAGGED instead of re-sent
    w = RejectWorld(tmp_path, reject={"S1": ["TAKE_REJECTED"]}, max_attempts_per_shot=3)
    out, code = w.go()
    st = w.state()
    assert out["code"] == "DONE" and code == 0
    assert st["stills"]["S1"]["status"] == "PASS" and st["stills"]["S1"]["attempts"] == 2
    second = [x["wave"] for x in w.sent if x["wave"]["kind"] == "stills"][1]["spec_args"]
    assert second[second.index("--take-index") + 1] == "2"


def test_a_take_rejected_every_time_caps_with_the_reject_reason(tmp_path):
    w = RejectWorld(tmp_path, reject={"S1": ["TAKE_REJECTED"] * 2}, max_attempts_per_shot=2)
    out, code = w.go()
    st = w.state()
    assert st["stills"]["S1"]["status"] == "CAPPED" and st["stills"]["S1"]["reason"].startswith("TAKE_REJECTED")
    assert sum(1 for x in w.sent if x["wave"]["kind"] == "stills") == 2 and code == 1


def test_a_weak_lead_face_refusal_is_sent_again_like_a_rejected_take(tmp_path):
    # WP slice2 fixes: the still-approval face precheck refuses (KF_LEAD_FACE_WEAK); the still is re-keyed under the cap
    w = RejectWorld(tmp_path, reject={"S1": ["KF_LEAD_FACE_WEAK"]}, max_attempts_per_shot=3)
    out, code = w.go()
    st = w.state()
    assert out["code"] == "DONE" and code == 0
    assert st["stills"]["S1"]["status"] == "PASS" and st["stills"]["S1"]["attempts"] == 2


def test_a_weak_lead_face_every_time_caps_with_that_reason(tmp_path):
    w = RejectWorld(tmp_path, reject={"S1": ["KF_LEAD_FACE_WEAK"] * 2}, max_attempts_per_shot=2)
    w.go()
    st = w.state()
    assert st["stills"]["S1"]["status"] == "CAPPED" and st["stills"]["S1"]["reason"].startswith("KF_LEAD_FACE_WEAK")


class VideoSpecFailWorld(World):
    """The spec of every video wave holding ``bad`` is refused, naming only ``bad`` (as the KF lead-face check does)."""

    def __init__(self, tmp, bad="V1", **kw: Any) -> None:
        super().__init__(tmp, **kw)
        self.bad = bad

    def exec_wave(self, wd: Dict[str, Any], prefix: str = "j-") -> Dict[str, Any]:
        if wd["kind"] == "video" and self.bad in wd["ids"]:
            self.sent.append({"wave": wd, "spec_failed": True})
            return {"state": "FAILED", "account": "A",
                    "reason": f"SPEC_FAILED KF_LEAD_FACE_WEAK: {self.bad}: the lead's face would fail (SMALL_FACE)"}
        return super().exec_wave(wd, prefix)


def test_a_wave_spec_refusal_flags_only_the_named_shot_and_requeues_its_wave_mates(tmp_path):
    # AP1 r2: "KF_LEAD_FACE_WEAK: S516: ..." refused the wave spec and S511/S514/S516/S517 were all FLAGGED with it
    w = VideoSpecFailWorld(tmp_path, bad="V1", stills=("S1", "S2", "S3"), video=("V1", "V2", "V3"), wave_size=3)
    out, code = w.go()
    st = w.state()
    assert st["video"]["V1"]["status"] == "FLAGGED" and "KF_LEAD_FACE_WEAK" in st["video"]["V1"]["reason"]
    assert st["video"]["V2"]["status"] == "PASS" and st["video"]["V3"]["status"] == "PASS"
    assert st["video"]["V2"]["attempts"] == 1 and st["video"]["V3"]["attempts"] == 1   # the refusal was refunded
    assert sum(1 for x in w.sent if x.get("spec_failed")) == 1
    assert "FLAGGED V2" not in w.attention() and "FLAGGED V1" in w.attention() and code == 1


def test_a_named_id_must_match_whole():
    from film_pipeline.agentic.lane_autopilot import _named_ids
    r = "SPEC_FAILED KF_LEAD_FACE_WEAK: S610__dp_arrival1: small face"
    assert _named_ids(r, ["S610", "S610__dp_arrival1", "KF_S610"]) == {"S610__dp_arrival1"}
    assert _named_ids("SPEC_FAILED USAGE: a stills batch holds at most 4 slots", ["S1", "S2"]) == set()


def test_the_first_frame_check_runs_after_an_in_flight_round_is_re_intaken(tmp_path, monkeypatch):
    # coordinator review (Low): the start check ran before run_current, so a resume with an in-flight round stopped
    # before re-intaking it. Now the in-flight wave is intaken first; only shots still PENDING are checked.
    import pytest
    from film_pipeline.agentic import lane_autopilot as AP
    w = World(tmp_path, streaming=True)
    real_save, state = AP.Ctx.save, {"fed": 0}

    def save(self):
        real_save(self)
        if self.st["fed_waves"] and not state["fed"]:
            state["fed"] = 1
            raise RuntimeError("crash")
    monkeypatch.setattr(AP.Ctx, "save", save)
    with pytest.raises(RuntimeError):
        w.go()
    monkeypatch.setattr(AP.Ctx, "save", real_save)
    assert w.state()["current"] is not None
    _set_first_frame(w, "V1", "")          # would fail the start check if it ran before the re-intake
    out, code = w.go()
    assert out["code"] == "DONE" and code == 0 and out["items"]["video"]["V1"] == "PASS"


# --- AP1 p3: spec python left on the previous runtime -> every child CLI exits 7 with the reason on stderr ---

def test_runtime_mismatch_names_the_spec_and_manifest_interpreters(tmp_path):
    from film_pipeline.agentic import lane_autopilot as la
    man = tmp_path / "rt.runtime_manifest.json"
    man.write_text(json.dumps({"python_executable": str(tmp_path / "rt18" / "python.exe")}), encoding="utf-8")
    env = {"STUDIO_RUNTIME_MANIFEST": str(man)}
    assert la._runtime_mismatch(str(tmp_path / "rt18" / "python.exe"), env) == ""
    assert la._runtime_mismatch(str(tmp_path / "RT18" / "python.exe"), env) in ("", la._runtime_mismatch(
        str(tmp_path / "RT18" / "python.exe"), env))   # case follows the OS (normcase)
    why = la._runtime_mismatch(str(tmp_path / "rt17" / "python.exe"), env)
    assert "rt17" in why and "rt18" in why
    assert la._runtime_mismatch("py", {}) == ""
    assert "unreadable" in la._runtime_mismatch("py", {"STUDIO_RUNTIME_MANIFEST": str(tmp_path / "missing.json")})


def test_a_runtime_mismatch_stops_before_any_send(tmp_path, monkeypatch):
    man = tmp_path / "rt.runtime_manifest.json"
    man.write_text(json.dumps({"python_executable": str(tmp_path / "other" / "python.exe")}), encoding="utf-8")
    monkeypatch.setenv("STUDIO_RUNTIME_MANIFEST", str(man))
    w = World(tmp_path, stills=("S1",), video=("V1",))
    out, code = w.go()
    assert w.state()["stop"] == "STOP_RUNTIME_MISMATCH"
    assert w.sent == [] and code != 0
    assert "STOP_RUNTIME_MISMATCH" in w.attention()


def test_a_child_refusal_keeps_its_stderr_and_a_json_stdout_is_left_alone():
    import sys
    from film_pipeline.agentic import lane_autopilot as la
    rc, out = la._default_cmd([sys.executable, "-c",
                               "import sys; sys.stderr.write('RUNTIME_MANIFEST_MISMATCH: interpreter x\\n'); sys.exit(7)"])
    assert rc == 7 and "RUNTIME_MANIFEST_MISMATCH: interpreter x" in out
    rc, out = la._default_cmd([sys.executable, "-c",
                               "import sys, json; print(json.dumps({'ok': False, 'code': 'X'}, indent=2)); "
                               "sys.stderr.write('noise\\n'); sys.exit(1)"])
    assert rc == 1 and la._json_out(out) == {"ok": False, "code": "X"} and "noise" not in out


def test_qc_speech_defects_route_to_the_registry_not_an_unknown_stop():
    from film_pipeline.agentic import lane_autopilot as la
    from film_pipeline.production.defects import DEFECTS
    for qc in ("STRAY_SPEECH", "REPEATED_LINE", "SPOKEN_STAGE_DIRECTION", "LIPSYNC_FROZEN_MOUTH"):
        assert la.defect_codes([f"DEFECT_{qc}: x"]) == ["WRONG_SPEAKER_LIPSYNC"]
    assert la.defect_codes(["DEFECT_VISUAL_IDENTITY_DRIFT: y"]) == ["IDENTITY_DRIFT"]
    assert all(v in DEFECTS for v in la.DEFECT_MAP.values())


def test_unverified_camera_measurement_cannot_trigger_an_automatic_retake():
    from types import SimpleNamespace
    from film_pipeline.agentic import lane_autopilot as la
    status = []
    ctx = SimpleNamespace(video={"V1": {}}, set_status=lambda *args: status.append(args))
    la.Ctx._route(ctx, "V1", ["DEFECT_TAKE_SIZE_DRIFT: x", "DEFECT_CAMERA_TRAJECTORY_UNVERIFIED: y"])
    assert status == [("video", "V1", "FLAGGED", "CAMERA_TRAJECTORY_UNVERIFIED")]
    assert ctx.video["V1"]["route"]["action"] == "CLASSIFY"


def test_every_film_qc_engine_defect_code_is_mapped():
    import re
    from pathlib import Path
    from film_pipeline.agentic import lane_autopilot as la
    from muse_studio.core import film_qc_engine
    src = Path(film_qc_engine.__file__).read_text(encoding="utf-8")
    codes = set(re.findall(r'"DEFECT_([A-Z_]+):', src)) | set(re.findall(r'f"DEFECT_([A-Z_]+):', src))
    assert "UNLICENSED_HEAD_MOTION" in codes and len(codes) >= 15
    assert sorted(c for c in codes if c not in la.DEFECT_MAP) == []
    assert la.defect_codes(["DEFECT_UNLICENSED_HEAD_MOTION: nod"]) == ["CAMERA_INSTABILITY"]


def _requeue_world(tmp_path):
    w = World(tmp_path, stills=("S1", "S2"), video=("V1", "V2"), wave_size=1)
    out, code = w.go()
    assert code == 0, out
    w.spec["run_id"] = "r1"
    w.spec_path.write_text(json.dumps(w.spec), encoding="utf-8")
    return w


def _edit_state(w, fn):
    p = w.film / "_autopilot" / "r1" / "autopilot_state.json"
    st = json.loads(p.read_text(encoding="utf-8"))
    fn(st)
    p.write_text(json.dumps(st), encoding="utf-8")


def test_requeue_rekeys_a_still_past_its_promoted_take_and_remakes_a_stale_pass_shot(tmp_path):
    from film_pipeline.agentic import lane_autopilot as AP
    w = _requeue_world(tmp_path)

    def setup(st):
        st["stills"]["S1"].update(take_index=2, promoted=str(tmp_path / "takes" / "KF_S1_v1_t3.png"), attempts=3)
        st["video"]["V2"].update(status="FLAGGED", attempts=3)
        st["stop"], st["stop_reason"] = "STOP_X", "x"
    _edit_state(w, setup)
    _sent(w, {"S1": "old", "V1": "old", "V2": "old"})   # all three designs changed since their last send
    out, code = AP.requeue(w.spec_path, ["S1", "V1", "V2"], "r5 beat edit")
    assert code == 0, out
    st = w.state()
    s1 = st["stills"]["S1"]
    assert s1["status"] == "PENDING" and s1["redo"] and s1["attempts"] == 0 and s1["take_index"] == 4
    assert s1["reason"] == "REQUEUE:r5 beat edit"
    assert st["video"]["V1"]["status"] == "PENDING" and st["video"]["V1"]["attempts"] == 0   # was PASS: re-made
    assert st["video"]["V2"]["attempts"] == 0                                                 # changed design
    assert st["stills"]["S2"]["status"] == "PASS" and st["stop"] == ""
    assert list((w.film / "_autopilot" / "r1").glob("autopilot_state.pre_requeue_*.json"))
    assert _lock_is_free(w.film / "_autopilot" / "autopilot.lock")


def test_requeue_refuses_a_running_autopilot_a_round_in_flight_a_held_slot_and_unknown_ids(tmp_path):
    from film_pipeline.agentic import lane_autopilot as AP
    w = _requeue_world(tmp_path)
    before = w.state()
    lock = w.film / "_autopilot" / "autopilot.lock"
    fd, refused = AP._take_lock(lock, {"pid": 4242, "run_id": "r1"})       # a running autopilot holds the OS lock
    assert refused is None
    out, code = AP.requeue(w.spec_path, ["S1"])
    assert code == 3 and out["code"] == "AUTOPILOT_RUNNING" and out["pid"] == 4242 and out["run_id"] == "r1"
    AP._drop_lock(fd)
    out, code = AP.requeue(w.spec_path, ["S1"])                            # released: the editor takes it
    assert code == 0, out
    _edit_state(w, lambda st: st.update(current={"round": 9}))
    out, code = AP.requeue(w.spec_path, ["S2"])
    assert code == 3 and out["code"] == "ROUND_IN_FLIGHT"
    _edit_state(w, lambda st: st.update(current=None, held={"abc123|S2": {"next_try": 0}}))
    out, code = AP.requeue(w.spec_path, ["S2"])
    assert code == 3 and out["code"] == "HELD_IN_SCOPE" and out["held"] == ["S2"]
    out, code = AP.requeue(w.spec_path, ["NOPE"])
    assert code == 2 and "NOPE" in out["reason"]
    assert w.state()["stills"]["S2"] == before["stills"]["S2"]


# AP1 p5 (S605/S613): a face that drifts only later in the take, from a keyframe that matches the anchor, was routed to
# "restage the still"; at the still's cap that flagged the shot with no send. Resend the take once instead.
DRIFT_LATE = ("DEFECT_FACE_IDENTITY_DRIFT: CHAR_A no longer looks like its anchor from 3.2s "
              "(min 0.43, median 0.56, threshold 0.45).")
DRIFT_KF = ("DEFECT_FACE_IDENTITY_DRIFT: CHAR_A no longer looks like its anchor from 1.8s (min 0.29, median 0.45, "
            "threshold 0.45). The keyframe itself is off identity (cos 0.30): re-key the shot, do not only resend the take.")


def test_identity_drift_late_in_the_take_resends_the_take_and_keeps_the_still(tmp_path):
    w = World(tmp_path)
    w.video_script["V1"] = [("QC_REJECT", [DRIFT_LATE]), "PASS"]
    out, code = w.go()
    st = w.state()
    assert (code, out["code"]) == (0, "DONE")
    assert st["video"]["V1"]["attempts"] == 2 and st["video"]["V1"]["route"]["action"] == "resend_take"
    assert st["stills"]["S1"]["take_index"] == 1 and len([x for x in w.sent if x["wave"]["kind"] == "stills"]) == 1


def test_identity_drift_twice_or_from_an_off_identity_keyframe_restages_the_still(tmp_path):
    from film_pipeline.agentic import lane_autopilot as AP
    w = World(tmp_path)
    w.video_script["V1"] = [("QC_REJECT", [DRIFT_LATE]), ("QC_REJECT", [DRIFT_LATE]), "PASS"]
    out, code = w.go()
    st = w.state()
    assert (code, out["code"]) == (0, "DONE")
    assert st["video"]["V1"]["route"]["action"] == "restage_clean_character_still"
    assert st["stills"]["S1"]["take_index"] == 2
    assert not AP._drift_in_take([DRIFT_KF])
    assert not AP._drift_in_take(["DEFECT_FACE_IDENTITY_DRIFT: CHAR_A no longer looks like its anchor (min 0.3)."])
    assert not AP._drift_in_take([DRIFT_LATE, "DEFECT_FACE_IDENTITY_DRIFT: x"])
    assert AP._drift_in_take([DRIFT_LATE])


# AP1 r5/r6: agent review PASS of FLAGGED / CAPPED stills and takes was hand state surgery each round; `--approve`
# promotes through the Muse CLI, signs approvals.jsonl, and requeues the shots that waited only on those stills.
def test_approve_promotes_flagged_still_and_take_signs_and_requeues_the_waiting_shot(tmp_path):
    from film_pipeline.agentic import lane_autopilot as AP
    w = _requeue_world(tmp_path)
    kf = tmp_path / "takes_in" / "S1_v1_t4.png"
    clip = tmp_path / "takes_in" / "V2_v3_t1.mp4"
    kf.parent.mkdir(parents=True, exist_ok=True)
    kf.write_bytes(b"still")
    clip.write_bytes(b"clip")

    def setup(st):
        st["stills"]["S1"].update(status="FLAGGED", reason="KF_UNVERIFIED_BY_DESIGN:x", take_index=2)
        st["video"]["V1"].update(status="FLAGGED", reason="STILL_FLAGGED:S1", attempts=2)
        st["video"]["V2"].update(status="FLAGGED", reason="ESCALATE_TO_TECH_LEAD", attempts=3)
    _edit_state(w, setup)
    _sent(w, {"V1": "old"})   # V1's design changed since its last send: one attempt kept
    calls = []
    out, code = AP.approve(w.spec_path, [f"S1={kf}", f"V2={clip}"], "back to camera by design",
                           muse_cmd=lambda argv: (calls.append(argv), (0, '{"ok": true}'))[1])
    assert code == 0, out
    assert calls[0][3:] == ["lane-design", str(w.muse), "promote", "--shot-id", "S1", "--take", str(kf)]
    assert calls[1][3:7] == ["promote-take", str(w.muse), "V2", str(clip)] and "--allow-qc-reject" in calls[1]
    st = w.state()
    s1 = st["stills"]["S1"]
    assert s1["status"] == "PASS" and s1["promoted"] == str(kf) and s1["take_index"] == 4
    assert st["video"]["V1"]["status"] == "PENDING" and st["video"]["V1"]["attempts"] == 1
    assert st["video"]["V2"]["status"] == "PASS" and st["video"]["V2"]["reason"].startswith("AGENT_REVIEW_PASS:")
    rows = [json.loads(x) for x in (w.film / "_autopilot" / "r1" / "approvals.jsonl").read_text(
        encoding="utf-8").splitlines() if x.strip()]
    mine = [r for r in rows if r.get("why")]
    assert [(r["id"], r["kind"]) for r in mine] == [("S1", "still"), ("V2", "take")]
    assert all(r["signed"] == AP.AGENT_SIGNED and len(r["sha256"]) == 64 for r in mine)
    assert list((w.film / "_autopilot" / "r1").glob("autopilot_state.pre_approve_*.json"))


def test_approve_refuses_without_why_a_missing_file_a_running_autopilot_and_a_failed_promote(tmp_path):
    from film_pipeline.agentic import lane_autopilot as AP
    w = _requeue_world(tmp_path)
    kf = tmp_path / "S1_v1_t4.png"
    kf.write_bytes(b"still")
    before = w.state()
    ok = lambda argv: (0, '{"ok": true}')   # noqa: E731
    assert AP.approve(w.spec_path, [f"S1={kf}"], " ", muse_cmd=ok)[1] == 2
    assert AP.approve(w.spec_path, ["S1"], "why", muse_cmd=ok)[1] == 2
    out, code = AP.approve(w.spec_path, [f"S1={tmp_path / 'nope.png'}"], "why", muse_cmd=ok)
    assert code == 2 and "S1" in out["reason"]
    fd, _ = AP._take_lock(w.film / "_autopilot" / "autopilot.lock", {"pid": 4242})
    out, code = AP.approve(w.spec_path, [f"S1={kf}"], "why", muse_cmd=ok)
    assert code == 3 and out["code"] == "AUTOPILOT_RUNNING"
    AP._drop_lock(fd)
    out, code = AP.approve(w.spec_path, [f"S1={kf}"], "why",
                           muse_cmd=lambda argv: (1, '{"ok": false, "code": "TAKE_REJECTED"}'))
    assert code == 1 and out["code"] == "PROMOTE_FAILED" and out["reason"] == "TAKE_REJECTED"
    assert w.state() == before
    ap = w.film / "_autopilot" / "r1" / "approvals.jsonl"
    rows = [json.loads(x) for x in ap.read_text(encoding="utf-8").splitlines() if x.strip()] if ap.exists() else []
    assert not [r for r in rows if r.get("signed") == AP.AGENT_SIGNED]


def test_requeue_advances_take_index_past_take_files_a_hand_promote_left_behind(tmp_path):
    from film_pipeline.agentic import lane_autopilot as AP
    w = _requeue_world(tmp_path)
    takes = w.film / "takes"
    takes.mkdir(parents=True, exist_ok=True)
    for n in (3, 5):
        (takes / f"S1_v1_t{n}.png").write_bytes(b"x")
    _edit_state(w, lambda st: st["stills"]["S1"].update(take_index=2, promoted=str(takes / "S1_v1_t3.png")))
    out, code = AP.requeue(w.spec_path, ["S1"])
    assert code == 0, out
    assert w.state()["stills"]["S1"]["take_index"] == 6


# AP1 r7: the reviewed take is the film-package copy (films/<id>/takes/S513_v7_t1.mp4) while promote-take matches only
# the project's candidate paths (BATCHES_V2/<batch>/verified_clips/S513.mp4); a take of the last wave can also be an
# unscored candidate (TAKE_NOT_PASSING). promote-take reports {"success": false, "error", "message"} in pretty JSON.
def test_approve_maps_a_take_copy_to_its_batch_clip_scores_an_unscored_candidate_and_names_the_failure(tmp_path):
    from film_pipeline.agentic import lane_autopilot as AP
    w = _requeue_world(tmp_path)
    batch = w.muse / "BATCHES_V2" / "b2" / "verified_clips"
    batch.mkdir(parents=True, exist_ok=True)
    (w.muse / "BATCHES_V2" / "b1" / "verified_clips").mkdir(parents=True, exist_ok=True)
    (w.muse / "BATCHES_V2" / "b1" / "verified_clips" / "V2.mp4").write_bytes(b"othr")   # same size, other bytes
    (batch / "V2.mp4").write_bytes(b"clip")
    copy = tmp_path / "film_takes" / "V2_v7_t1.mp4"
    copy.parent.mkdir(parents=True, exist_ok=True)
    copy.write_bytes(b"clip")
    _edit_state(w, lambda st: st["video"]["V2"].update(status="FLAGGED", reason="ESCALATE_TO_TECH_LEAD", attempts=3))
    not_scored = '{\n  "success": false,\n  "error": "TAKE_NOT_PASSING",\n  "message": "did not pass FilmQC"\n}'
    replies = [(1, not_scored), (0, '{"qc": 1}'), (0, '{\n  "success": true\n}')]
    calls = []

    def cmd(argv):
        calls.append(argv)
        return replies.pop(0)
    out, code = AP.approve(w.spec_path, [f"V2={copy}"], "hidden face by design", muse_cmd=cmd)
    assert code == 0, out
    assert calls[0][3:7] == ["promote-take", str(w.muse), "V2", str(batch / "V2.mp4")]
    assert calls[1][3:] == ["qc-audit", str(w.muse), "--shots", "V2"] and calls[2] == calls[0]
    assert w.state()["video"]["V2"]["status"] == "PASS"
    rows = [json.loads(x) for x in (w.film / "_autopilot" / "r1" / "approvals.jsonl").read_text(
        encoding="utf-8").splitlines() if x.strip()]
    mine = [r for r in rows if r.get("signed") == AP.AGENT_SIGNED]
    assert mine[-1]["take"] == str(copy) and mine[-1]["clip"] == str(batch / "V2.mp4")

    _edit_state(w, lambda st: st["video"]["V2"].update(status="FLAGGED", reason="ESCALATE_TO_TECH_LEAD"))
    before = w.state()
    out, code = AP.approve(w.spec_path, [f"V2={copy}"], "why", muse_cmd=lambda argv: (1, not_scored))
    assert code == 1 and out["reason"] == "TAKE_NOT_PASSING: did not pass FilmQC"
    assert w.state() == before


# Codex AP1 batch H2 / fixes-6 H1: requeue / approve reset attempts only when the design changed since the last send,
# judged against the sent_fingerprint the autopilot recorded when it counted that send (Ellipsis = no record at all).
def _sent(w, fps):
    def fn(st):
        for i, fp in fps.items():
            it = st["stills"].get(i) or st["video"][i]
            if fp is ...:
                it.pop("sent_fingerprint", None)
            else:
                it["sent_fingerprint"] = fp
    _edit_state(w, fn)


def _lock_is_free(lock):
    from film_pipeline.agentic import lane_autopilot as AP
    fd, refused = AP._take_lock(lock, {"pid": 1})
    AP._drop_lock(fd)
    return refused is None


def test_requeue_at_the_cap_with_an_unchanged_design_is_refused_and_leaves_the_state(tmp_path):
    from film_pipeline.agentic import lane_autopilot as AP
    w = _requeue_world(tmp_path)
    assert AP._design_fingerprint(w.muse, "S1") and AP._design_fingerprint(w.muse, "V1")
    _sent(w, {"S1": AP._design_fingerprint(w.muse, "S1"), "V2": ...})   # S1: last send = current design
    _edit_state(w, lambda st: (st["stills"]["S1"].update(status="FLAGGED", attempts=3),
                               st["video"]["V2"].update(status="FLAGGED", attempts=3)))
    before = w.state()
    out, code = AP.requeue(w.spec_path, ["S1", "V1"], "same design")
    assert code == 3 and out["code"] == "CAP_REACHED" and out["ids"] == ["S1"]
    out, code = AP.requeue(w.spec_path, ["V2"], "no record")              # unknown design = unchanged
    assert code == 3 and out["code"] == "CAP_REACHED" and out["ids"] == ["V2"]
    assert w.state() == before


def test_requeue_resets_a_changed_design_and_keeps_an_unknown_one_below_the_cap(tmp_path):
    from film_pipeline.agentic import lane_autopilot as AP
    w = _requeue_world(tmp_path)
    _sent(w, {"S1": AP._design_fingerprint(w.muse, "S1"), "V1": "stale", "V2": ...})
    _edit_state(w, lambda st: (st["stills"]["S1"].update(status="FLAGGED", attempts=2),
                               st["video"]["V1"].update(status="FLAGGED", attempts=3),
                               st["video"]["V2"].update(status="FLAGGED", attempts=2)))
    out, code = AP.requeue(w.spec_path, ["S1", "V1", "V2"], "r8 restage")
    assert code == 0, out
    st = w.state()
    assert st["stills"]["S1"]["attempts"] == 2 and st["stills"]["S1"]["status"] == "PENDING"
    assert st["video"]["V1"]["attempts"] == 0 and st["video"]["V2"]["attempts"] == 2
    rows = {r["id"]: r for r in out["requeued"]}
    assert rows["V1"]["design_changed"] and not rows["S1"]["design_changed"]


def test_the_attempt_records_the_sent_design_and_a_refund_restores_the_previous_one(tmp_path):
    from film_pipeline.agentic import lane_autopilot as AP
    w = _requeue_world(tmp_path)
    st = w.state()
    for kind, i in (("stills", "S1"), ("video", "V1")):
        assert st[kind][i]["sent_fingerprint"] == AP._design_fingerprint(w.muse, i) != ""
    it = {"attempts": 2, "sent_fingerprint": "B", "sent_fingerprint_prev": "A"}
    AP._refund(it)
    assert it == {"attempts": 1, "sent_fingerprint": "A"}
    it = {"attempts": 0, "sent_fingerprint": "A"}
    AP._refund(it)
    assert it == {"attempts": 0, "sent_fingerprint": "A"}


@pytest.mark.parametrize("probe", [..., None, [], {}, "", 0, {"V1": "OLD"}])
def test_a_missing_or_malformed_sent_record_keeps_the_cap_whatever_old_sidecars_say(tmp_path, probe):
    # Codex AP1 fixes-6 H1 probes: no usable record of the last send (old state, null, [], "") = design unchanged,
    # and the BATCHES_V2 sidecars (null shots, a list, an older OLD) are no longer read at all.
    from film_pipeline.agentic import lane_autopilot as AP
    w = _requeue_world(tmp_path)
    for batch, shots in (("a", {"V1": None}), ("b", []), ("c", {"V1": "OLD", "S1": "OLD"})):
        d = w.muse / "BATCHES_V2" / batch
        d.mkdir(parents=True, exist_ok=True)
        (d / "render_fingerprints.json").write_text(json.dumps({"batch_id": batch, "shots": shots}), encoding="utf-8")
    _sent(w, {"S1": probe, "V1": probe})
    _edit_state(w, lambda st: (st["stills"]["S1"].update(status="CAPPED", attempts=3),
                               st["video"]["V1"].update(status="CAPPED", attempts=3)))
    before = w.state()
    out, code = AP.requeue(w.spec_path, ["S1", "V1"], "probe")
    assert code == 3 and out["code"] == "CAP_REACHED" and sorted(out["ids"]) == ["S1", "V1"]
    assert w.state() == before


def test_approve_does_not_requeue_a_waiting_shot_at_the_cap_with_an_unchanged_design(tmp_path):
    from film_pipeline.agentic import lane_autopilot as AP
    w = _requeue_world(tmp_path)
    kf = tmp_path / "takes_in" / "S1_v1_t4.png"
    kf.parent.mkdir(parents=True, exist_ok=True)
    kf.write_bytes(b"still")
    _edit_state(w, lambda st: (st["stills"]["S1"].update(status="FLAGGED", reason="KF_UNVERIFIED_BY_DESIGN:x"),
                               st["video"]["V1"].update(status="FLAGGED", reason="STILL_FLAGGED:S1", attempts=3)))
    out, code = AP.approve(w.spec_path, [f"S1={kf}"], "back to camera by design",
                           muse_cmd=lambda argv: (0, '{"ok": true}'))
    assert code == 0, out
    st = w.state()
    assert st["stills"]["S1"]["status"] == "PASS"
    assert st["video"]["V1"]["status"] == "FLAGGED" and st["video"]["V1"]["attempts"] == 3
    assert {"id": "V1", "kind": "video", "requeued": False, "code": "CAP_REACHED", "attempts": 3} in out["approved"]


# Codex AP1 fixes-6 H2: autopilot.lock is an OS lock held for the writer's whole life; the file is never deleted, a
# second taker is refused (same process or not) and a killed holder frees it.
def test_only_one_of_many_threads_takes_the_lock(tmp_path):
    import threading
    from film_pipeline.agentic import lane_autopilot as AP
    lock = tmp_path / "_autopilot" / "autopilot.lock"
    gate, got = threading.Barrier(8), []

    def take(n):
        gate.wait()
        fd, refused = AP._take_lock(lock, {"pid": n})
        got.append((n, fd, refused))

    threads = [threading.Thread(target=take, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    winners = [g for g in got if g[1] is not None]
    assert len(got) == 8 and len(winners) == 1
    assert all(r["code"] == "AUTOPILOT_RUNNING" for _, fd, r in got if fd is None)
    assert AP._lock_info(lock) == {"pid": winners[0][0]}
    AP._drop_lock(winners[0][1])
    assert lock.exists() and _lock_is_free(lock)


def test_a_killed_holder_frees_the_lock(tmp_path):
    import os
    import subprocess
    import sys
    from film_pipeline.agentic import lane_autopilot as AP
    lock = tmp_path / "autopilot.lock"
    code = ("import sys, time, os, pathlib; from film_pipeline.agentic import lane_autopilot as AP; "
            "fd, r = AP._take_lock(pathlib.Path(sys.argv[1]), {'pid': os.getpid(), 'run_id': 'child'}); "
            "print(('held ' + str(os.getpid())) if r is None else 'refused', flush=True); time.sleep(120)")
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}
    child = subprocess.Popen([sys.executable, "-c", code, str(lock)], stdout=subprocess.PIPE, text=True, env=env)
    holder = ""
    try:
        # a venv launcher on Windows runs the interpreter as its own child: compare with the pid it reports
        word, _, holder = child.stdout.readline().strip().partition(" ")
        assert word == "held"
        fd, refused = AP._take_lock(lock, {"pid": 1})
        assert fd is None and refused["pid"] == int(holder) and refused["run_id"] == "child"
    finally:
        if holder.isdigit() and int(holder) != child.pid:
            import signal
            import time
            try:
                os.kill(int(holder), signal.SIGTERM)   # TerminateProcess on Windows: the real holder
            except OSError:
                pass
            for _ in range(100):   # the OS releases the byte lock once the process is gone
                if not AP.LR._pid_alive(int(holder)):
                    break
                time.sleep(0.1)
        child.kill()
        child.wait(30)
    import time
    for _ in range(50):   # Windows frees a dead process's byte lock asynchronously (observed < 0.2 s)
        fd, refused = AP._take_lock(lock, {"pid": 2})
        if refused is None:
            break
        time.sleep(0.1)
    assert refused is None and AP._lock_info(lock) == {"pid": 2}
    AP._drop_lock(fd)


def test_run_autopilot_is_refused_while_an_editor_holds_the_lock(tmp_path):
    from film_pipeline.agentic import lane_autopilot as AP
    w = _requeue_world(tmp_path)
    lock = w.film / "_autopilot" / "autopilot.lock"
    fd, _ = AP._take_lock(lock, {"pid": 777, "requeue": True})
    rounds = []
    try:
        out, code = AP.run_autopilot(w.spec_path, run_round=lambda *a, **k: rounds.append(1) or ({}, 1))
    finally:
        AP._drop_lock(fd)
    assert code == 3 and out["code"] == "AUTOPILOT_RUNNING" and out["pid"] == 777 and rounds == []
    assert lock.exists() and _lock_is_free(lock)


# Codex AP1 fix6c High: an older runtime's lock (O_EXCL + pid JSON at byte 0, no OS lock) is judged before overwrite.
def test_a_live_legacy_lock_refuses_requeue_approve_and_the_autopilot_and_is_left_intact(tmp_path):
    import os
    from film_pipeline.agentic import lane_autopilot as AP
    w = _requeue_world(tmp_path)
    lock = w.film / "_autopilot" / "autopilot.lock"
    legacy = json.dumps({"pid": os.getpid(), "run_id": "old"}).encode("utf-8")   # this test process: alive
    lock.write_bytes(legacy)
    before = w.state()
    out, code = AP.requeue(w.spec_path, ["S1"])
    assert code == 3 and out["code"] == "AUTOPILOT_RUNNING" and out["pid"] == os.getpid() and out["run_id"] == "old"
    out, code = AP.approve(w.spec_path, ["S1=x.png"], "why")
    assert code == 3 and out["code"] == "AUTOPILOT_RUNNING"
    rounds = []
    out, code = AP.run_autopilot(w.spec_path, run_round=lambda *a, **k: rounds.append(1) or ({}, 1))
    assert code == 3 and out["code"] == "AUTOPILOT_RUNNING" and rounds == []
    assert w.state() == before and lock.read_bytes() == legacy


def test_a_dead_legacy_lock_is_taken_over(tmp_path, monkeypatch):
    from film_pipeline.agentic import lane_autopilot as AP
    w = _requeue_world(tmp_path)
    lock = w.film / "_autopilot" / "autopilot.lock"
    lock.write_bytes(json.dumps({"pid": 4242, "run_id": "old"}).encode("utf-8"))
    monkeypatch.setattr(AP.LR, "_pid_alive", lambda pid: False)
    out, code = AP.requeue(w.spec_path, ["S1"])
    assert code == 0, out
    assert lock.exists() and _lock_is_free(lock) and lock.read_bytes() == b"\n"


@pytest.mark.parametrize("content", [b'{"pi', b'{"run_id": "old"}', b'{"pid": "4242"}', b"[4242]", b"\r\n{}"])
def test_a_partial_pid_less_or_unknown_lock_is_refused_fail_closed(tmp_path, monkeypatch, content):
    from film_pipeline.agentic import lane_autopilot as AP
    w = _requeue_world(tmp_path)
    lock = w.film / "_autopilot" / "autopilot.lock"
    lock.write_bytes(content)
    monkeypatch.setattr(AP.LR, "_pid_alive", lambda pid: False)
    before = w.state()
    out, code = AP.requeue(w.spec_path, ["S1"])
    assert code == 3 and out["code"] == "AUTOPILOT_RUNNING", out
    assert w.state() == before and lock.read_bytes() == content


def test_an_empty_or_released_lock_file_is_taken(tmp_path):
    from film_pipeline.agentic import lane_autopilot as AP
    for content in (b"", b"\n"):
        lock = tmp_path / "autopilot.lock"
        lock.write_bytes(content)
        fd, refused = AP._take_lock(lock, {"pid": 9})
        assert refused is None and AP._lock_info(lock) == {"pid": 9}
        AP._drop_lock(fd)


def test_an_unreadable_state_on_the_re_read_under_the_lock_is_a_usage_error(tmp_path, monkeypatch):
    from film_pipeline.agentic import lane_autopilot as AP
    w = _requeue_world(tmp_path)
    real, seen = AP._read_json, []

    def flaky(path, default=None):
        if str(path).endswith("autopilot_state.json"):
            seen.append(path)
            if len(seen) > 1:
                return None
        return real(path, default)
    monkeypatch.setattr(AP, "_read_json", flaky)
    out, code = AP.requeue(w.spec_path, ["S1"])
    assert code == 2 and "re-read" in out["reason"]
    assert _lock_is_free(w.film / "_autopilot" / "autopilot.lock")


# Codex AP1 batch M6: a bare interpreter name is resolved on PATH before it is compared with the manifest.
def test_a_bare_python_name_resolving_to_the_manifest_interpreter_is_not_a_mismatch(tmp_path, monkeypatch):
    from film_pipeline.agentic import lane_autopilot as la
    exe = tmp_path / "rt24" / "python.exe"
    man = tmp_path / "rt.runtime_manifest.json"
    man.write_text(json.dumps({"python_executable": str(exe)}), encoding="utf-8")
    monkeypatch.setattr(la.shutil, "which", lambda name: str(exe) if name == "python" else None)
    assert la._runtime_mismatch("python", {"STUDIO_RUNTIME_MANIFEST": str(man)}) == ""
    assert "python3" in la._runtime_mismatch("python3", {"STUDIO_RUNTIME_MANIFEST": str(man)})


# AP1 p8 KF_S603: a face-free insert came back NOT_RUN with no notes and no check reason; the flag named nothing.
def test_a_kf_not_run_flag_names_the_item_reasons_when_there_are_no_notes():
    from film_pipeline.agentic import lane_autopilot as AP
    row = {"verdict": "NOT_RUN", "notes": [], "items": {"count": {"status": "NOT_RUN", "reasons": ["NO_FACES"]},
                                                       "axis": {"status": "NOT_RUN", "reasons": ["AXIS_NO_PLAN"]}}}
    assert AP._kf_not_run_note({"status": "RUN", "reason": ""}, [row]) == "AXIS_NO_PLAN,NO_FACES"
    assert AP._kf_not_run_note({"reason": "r"}, [row]) == "r"
    assert AP._kf_not_run_note({"reason": "r"}, [dict(row, notes=["why"])]) == "why"


# AP1 p8 KF_S505: a round-1 runner killed mid-wave left its custody journal in round_1/; later rounds' runners resume only
# their own round's journals, so the settled job stayed "in custody" and its slot held until STOP_HELD.
def test_a_dead_runners_journal_entry_does_not_hold_a_settled_job_but_a_live_or_unreadable_one_does(tmp_path):
    from film_pipeline.agentic import lane_autopilot as AP
    r1 = tmp_path / "round_1"
    r1.mkdir()
    j = r1 / "runner_custody.2864.json"
    j.write_text(json.dumps({"schema": 2, "owner_pid": 2864, "entries": [{"lease_key": "L1", "jd": "jobA"}]}),
                 encoding="utf-8")
    assert not AP._journal_holds(tmp_path, "jobA", lambda pid: False)
    assert AP._journal_holds(tmp_path, "jobA", lambda pid: True)
    assert not AP._journal_holds(tmp_path, "jobB", lambda pid: True)
    j.write_text(json.dumps({"entries": [{"lease_key": "L1", "jd": "jobA"}]}), encoding="utf-8")   # no owner pid
    assert AP._journal_holds(tmp_path, "jobA", lambda pid: False)
    j.write_text("{", encoding="utf-8")
    assert AP._journal_holds(tmp_path, "jobB", lambda pid: False)
