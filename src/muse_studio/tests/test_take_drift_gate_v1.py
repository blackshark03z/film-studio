"""``world_rules.take_drift_gate_v1``: a keyframe drawn two framing rungs off the plan (KF_SIZE_DRIFT) or in the wrong time of
day (KF_LIGHT_DRIFT) FAILs the keyframe check and goes through the existing attempt-capped redraw. Tmp dirs, synthetic
frames and fakes only: no models, no network, no real film."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tests"))

from film_pipeline.agentic import kf_check as KC  # noqa: E402
from film_pipeline.agentic import lane_autopilot as LA  # noqa: E402
from muse_studio.core import blocking as B  # noqa: E402
from muse_studio.core import director_pass as DP  # noqa: E402
from studio_face import kf_drift as KD  # noqa: E402
from test_s1_autopilot import World  # noqa: E402,F401  (the fake autopilot film)

np = pytest.importorskip("numpy")
Image = pytest.importorskip("PIL.Image")

CHARS = [{"id": "CHAR_ANDRE", "name": "Andre Quinn", "axis_gaze": "looking screen-right"}]


# ---- synthetic frames ------------------------------------------------------------------------------------------------
def _frame(path: Path, kind: str) -> Path:
    """``night``: mostly deep shadow with a small lit patch. ``day``: bright, even, sky-like. ``dim_day``: a dull,
    shadowed day frame that is still not night (no big dark mass)."""
    rng = np.random.default_rng(7)
    if kind == "night":
        a = np.full((90, 160, 3), (14, 17, 26), np.uint8)
        a[30:55, 60:100] = (170, 130, 70)            # a lamp pool: the frame stays 90% shadow
    elif kind == "day":
        a = np.full((90, 160, 3), (175, 185, 195), np.uint8)
    elif kind == "dim_day":
        a = np.full((90, 160, 3), (70, 74, 78), np.uint8)
    else:
        raise AssertionError(kind)
    a = np.clip(a.astype(int) + rng.integers(-6, 7, a.shape), 0, 255).astype(np.uint8)
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(a).save(path)
    return path


def _face(hr: float, cx: float = 0.5) -> dict:
    return {"cx": cx, "hr": hr, "score": 0.9, "cos": {"CHAR_ANDRE": 0.7}}


def _shot(sid: str, framing: str, tod: str | None = None, **extra) -> dict:
    s = {"shot_id": sid, "is_multi_person": False, "characters_present": ["CHAR_ANDRE"], "framing": framing, **extra}
    if tod:
        s["continuity"] = {"time_of_day": tod}
    return s


def _project(root: Path, shots: list[dict], flag) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "shots_manifest.json").write_text(json.dumps({"shots": shots}), encoding="utf-8")
    bible: dict = {"characters": CHARS}
    if flag is not None:
        bible["world_rules"] = {"take_drift_gate_v1": flag}
    (root / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    return root


@pytest.fixture
def fake_models(monkeypatch):
    pytest.importorskip("cv2")
    from film_pipeline.drama import autoqc
    monkeypatch.setattr(autoqc, "models_available", lambda: True)
    monkeypatch.setattr(KC, "reference_embeddings", lambda muse, chars, **kw: {"CHAR_ANDRE": [[1.0]]})


def _check(tmp_path, monkeypatch, shots, frames, faces, flag):
    """``frames``: shot_id -> frame kind; ``faces``: shot_id -> detected faces."""
    items = []
    by_name = {}
    for s in shots:
        p = _frame(tmp_path / "kf" / f"{s['shot_id']}.png", frames[s["shot_id"]])
        items.append({"slot_id": s["shot_id"], "shot_id": s["shot_id"], "path": str(p)})
        by_name[p.name] = faces[s["shot_id"]]
    monkeypatch.setattr(KC, "face_features", lambda path, refs: by_name[Path(path).name])
    return KC.check_keyframes(_project(tmp_path / "p", shots, flag), items)


def _row(out, sid):
    return next(r for r in out["results"] if r["shot_id"] == sid)


# ---- flag off: byte-identical ----------------------------------------------------------------------------------------
def _no_paths(out):
    return {**out, "results": [{k: v for k, v in r.items() if k != "path"} for r in out["results"]]}


def test_flag_off_is_identical_and_leaves_no_trace(tmp_path, monkeypatch, fake_models):
    """The same drifted frames (a daylit frame under a night plan, an MS under an ECU plan) under every flag-off spelling
    give one and the same output, with no drift key anywhere."""
    shots = [_shot("KF_S1", "extreme close-up on the hands", "night"), _shot("KF_S2", "close-up", "night")]
    frames = {"KF_S1": "day", "KF_S2": "day"}
    faces = {"KF_S1": [_face(0.15)], "KF_S2": [_face(0.15)]}
    base = _check(tmp_path / "a", monkeypatch, shots, frames, faces, None)
    for i, flag in enumerate((False, "true", 1, "yes")):   # only the JSON boolean true turns the gate on
        out = _check(tmp_path / f"b{i}", monkeypatch, shots, frames, faces, flag)
        assert _no_paths(out) == _no_paths(base)
    blob = json.dumps(base)
    assert "KF_SIZE_DRIFT" not in blob and "KF_LIGHT_DRIFT" not in blob and "drift_gate" not in blob
    assert set(base) == {"status", "reason", "params", "results", "resend", "corrections", "lead"}
    assert all("size_drift" not in r["items"] and "light" not in r["items"] for r in base["results"])


def test_correction_text_is_empty_without_drift_reasons():
    assert KD.correction_text({"items": {"size_drift": {"status": "PASS", "reasons": []}}}) == []
    assert KC.correction_for({"verdict": "FAIL", "reasons": [], "items": {}}, CHARS) == ""


# ---- size ------------------------------------------------------------------------------------------------------------
def test_size_trip_wide_plan_drawn_as_medium_close(tmp_path, monkeypatch, fake_models):
    shots = [_shot("KF_S1", "wide shot", "day")]
    out = _check(tmp_path, monkeypatch, shots, {"KF_S1": "day"}, {"KF_S1": [_face(0.26)]}, True)
    r = _row(out, "KF_S1")
    assert r["verdict"] == "FAIL" and "KF_SIZE_DRIFT" in r["reasons"] and "KF_LIGHT_DRIFT" not in r["reasons"]
    assert r["items"]["size_drift"]["direction"] == "tighter" and r["items"]["size_drift"]["steps"] >= 2.0
    assert out["resend"] == ["KF_S1"] and "Frame exactly as planned: wide shot" in out["corrections"]["KF_S1"]
    assert out["drift_gate"]["size_drift"] == ["KF_S1"] and out["params"]["kf_drift_gate"] == KD.VERSION


def test_size_one_rung_and_matching_frames_do_not_trip(tmp_path, monkeypatch, fake_models):
    shots = [_shot("KF_S1", "medium shot", "day"), _shot("KF_S2", "medium close-up", "day"),
             _shot("KF_S3", "wide shot", "day")]
    faces = {"KF_S1": [_face(0.15)], "KF_S2": [_face(0.22)], "KF_S3": [_face(0.095)]}   # exact, exact, one rung tighter
    out = _check(tmp_path, monkeypatch, shots, {s["shot_id"]: "day" for s in shots}, faces, True)
    assert [r["verdict"] for r in out["results"]] == ["PASS", "PASS", "PASS"] and out["resend"] == []
    assert out["results"][2]["items"]["size_drift"]["status"] == "PASS"
    assert out["drift_gate"] == {"flag": KD.FLAG, "version": KD.VERSION, "size_drift": [], "light_drift": [], "origins": KD.summary([])["origins"]}


def test_size_detail_shot_with_a_person_in_it_trips_only_when_wider(tmp_path, monkeypatch, fake_models):
    """S510: a planned ECU of hands drawn as a medium shot with the person's face in it."""
    shots = [_shot("KF_S510", "extreme close-up on the hands", "night", shot_role="insert")]
    out = _check(tmp_path, monkeypatch, shots, {"KF_S510": "night"}, {"KF_S510": [_face(0.15)]}, True)
    r = _row(out, "KF_S510")
    assert r["verdict"] == "FAIL" and r["reasons"] == ["KF_SIZE_DRIFT"] and r["items"]["size_drift"]["direction"] == "wider"
    # a hands frame with no face, or with a tiny background face, is not judged
    out = _check(tmp_path / "n", monkeypatch, shots, {"KF_S510": "night"}, {"KF_S510": []}, True)
    assert "size_drift" not in _row(out, "KF_S510")["items"]
    out = _check(tmp_path / "t", monkeypatch, shots, {"KF_S510": "night"}, {"KF_S510": [_face(0.05)]}, True)
    assert "size_drift" not in _row(out, "KF_S510")["items"]


def test_size_ladder_parity_with_blocking_and_director_pass():
    assert KD.SIZE_LADDER == B.SIZE_LADDER and KD.SIZE_HR_CENTRES == B.SIZE_HR_CENTRES and KD._BARE_STEP == B._BARE_STEP
    framings = ["wide shot", "Medium Wide", "medium shot", "medium close-up", "close-up", "extreme close-up", "ECU on hands",
                "over-the-shoulder", "OTS close-up", "two-shot", "two-shot wide", "group", "establishing", "full shot",
                "insert of the cup", "macro", "cowboy", "extreme wide", "", None, "tracking"]
    for f in framings:
        assert KD.size_class(f) == DP.size_class(f), f
        assert KD.planned_step(f) == B.planned_step(f), f
    for hr in (0.001, 0.03, 0.05, 0.095, 0.15, 0.2, 0.33, 0.45, 0.5, 0.9):
        assert KD.measured_step(hr) == pytest.approx(B.measured_step(hr))


# ---- light -----------------------------------------------------------------------------------------------------------
def test_light_trips_in_both_directions(tmp_path, monkeypatch, fake_models):
    shots = [_shot("KF_N", "medium shot", "night"), _shot("KF_D", "medium shot", "day")]
    out = _check(tmp_path, monkeypatch, shots, {"KF_N": "day", "KF_D": "night"},
                 {"KF_N": [_face(0.15)], "KF_D": [_face(0.15)]}, True)
    n, d = _row(out, "KF_N"), _row(out, "KF_D")
    assert n["verdict"] == d["verdict"] == "FAIL"
    assert n["reasons"] == d["reasons"] == ["KF_LIGHT_DRIFT"]
    assert n["items"]["light"]["drawn"] == "day" and d["items"]["light"]["drawn"] == "night"
    assert "It is night" in out["corrections"]["KF_N"] and "It is daytime" in out["corrections"]["KF_D"]
    assert sorted(out["resend"]) == ["KF_D", "KF_N"] and out["drift_gate"]["light_drift"] == ["KF_D", "KF_N"]


def test_matching_light_does_not_trip(tmp_path, monkeypatch, fake_models):
    shots = [_shot("KF_N", "medium shot", "night"), _shot("KF_D", "medium shot", "day"),
             _shot("KF_G", "medium shot", "day")]   # a dull shadowed day frame is not night
    out = _check(tmp_path, monkeypatch, shots, {"KF_N": "night", "KF_D": "day", "KF_G": "dim_day"},
                 {s["shot_id"]: [_face(0.15)] for s in shots}, True)
    assert [r["verdict"] for r in out["results"]] == ["PASS"] * 3 and out["resend"] == []
    assert all(r["items"]["light"]["status"] == "PASS" for r in out["results"])


def test_light_is_not_judged_for_dusk_unknown_or_unreadable(tmp_path):
    img = _frame(tmp_path / "x.png", "day")
    assert KD.light_item(_shot("S", "wide", "dusk"), img) is None
    assert KD.light_item(_shot("S", "wide", "evening"), img) is None
    assert KD.light_item(_shot("S", "wide"), img) is None
    assert KD.light_item(_shot("S", "wide", "night"), tmp_path / "missing.png") is None
    assert KD.planned_tod(_shot("S", "wide", lighting_mood="cold moonlight")) == "night"
    assert KD.planned_tod(_shot("S", "wide", lighting_mood="warm morning sun")) == "day"
    assert KD.planned_tod(_shot("S", "wide", blocking={"scene": "SC03_NIGHT_KITCHEN"})) == "night"
    assert KD.planned_tod(_shot("S", "wide", lighting_mood="night lamp, daylight through the door")) is None


def test_a_passing_drift_check_never_lifts_a_failed_or_not_run_verdict():
    res = {"verdict": "NOT_RUN", "reasons": [], "items": {}}
    out = KD.apply(_shot("S", "medium shot", "day"), Path("missing.png"), [_face(0.15)], res)
    assert out["verdict"] == "NOT_RUN" and out["items"]["size_drift"]["status"] == "PASS"
    res = {"verdict": "FAIL", "reasons": ["FACE_IDENTITY_DRIFT"], "items": {}}
    out = KD.apply(_shot("S", "medium shot", "day"), Path("missing.png"), [_face(0.15)], res)
    assert out["verdict"] == "FAIL" and out["reasons"] == ["FACE_IDENTITY_DRIFT"]
    out = KD.apply(_shot("S", "wide shot", "day"), Path("missing.png"), [_face(0.5)], res)   # both reasons are kept
    assert out["reasons"] == ["FACE_IDENTITY_DRIFT", "KF_SIZE_DRIFT"]


# ---- autopilot: same redraw path, same attempt cap, resume-safe ------------------------------------------------------
class DriftWorld(World):
    """Stills FAIL with a drift code in ``kf_check.json``; ``hold`` makes the stills job custody-ambiguous so the verdict is
    consumed by the post-crash reconcile path instead of the wave path."""

    code = "KF_SIZE_DRIFT"
    hold = False

    def exec_wave(self, wd, prefix="j-"):
        row = super().exec_wave(wd, prefix)
        if wd["kind"] == "stills":
            p = self.film / "takes" / "jobs" / row["job_dir"] / "kf_check.json"
            if p.exists():
                kf = json.loads(p.read_text(encoding="utf-8"))
                for r in kf["results"]:
                    if r["verdict"] == "FAIL":
                        r["reasons"] = [self.code]
                        r["correction"] = f"Correction: fix {self.code}."
                p.write_text(json.dumps(kf), encoding="utf-8")
            if self.hold:
                row["children"] = [(i, "AMBIGUOUS") for i in wd["ids"]]
        return row


@pytest.fixture(autouse=True)
def _ap_env(monkeypatch):
    monkeypatch.setenv("AFP_AUTOPILOT_NO_PROBE_CHECK", "1")
    monkeypatch.setenv("AFP_MIN_FREE_GB", "1")


def test_a_drift_fail_is_redrawn_with_the_correction_then_passes(tmp_path):
    w = DriftWorld(tmp_path, max_attempts_per_shot=3)
    w.still_script["S1"] = ["FAIL", "PASS"]
    out, code = w.go()
    assert (code, out["code"]) == (0, "DONE") and out["items"]["stills"]["S1"] == "PASS"
    stills_waves = [x["wave"] for x in w.sent if x["wave"]["kind"] == "stills"]
    assert len(stills_waves) == 2                                    # one send, one redraw: no extra spend path
    second = stills_waves[1]["spec_args"]
    assert second[second.index("--take-index") + 1] == "2"
    corr = json.loads(Path(second[second.index("--corrections") + 1]).read_text(encoding="utf-8"))
    assert corr == {"S1": "Correction: fix KF_SIZE_DRIFT."}          # the redraw carries the drift correction


def test_the_attempt_cap_is_respected_and_names_the_drift_code(tmp_path):
    w = DriftWorld(tmp_path, max_attempts_per_shot=2)
    w.code = "KF_LIGHT_DRIFT"
    w.still_script["S1"] = ["FAIL", "FAIL", "FAIL", "FAIL"]
    out, code = w.go()
    assert out["items"]["stills"]["S1"] == "CAPPED" and out["items"]["video"]["V1"] == "FLAGGED"
    st = w.state()["stills"]["S1"]
    assert st["attempts"] == 2 and st["reason"].startswith("KF_LIGHT_DRIFT")
    assert len([x for x in w.sent if x["wave"]["kind"] == "stills"]) == 2   # never a third send
    assert "CAPPED S1" in w.attention() and "KF_LIGHT_DRIFT" in w.attention()


def test_a_plain_fail_without_a_drift_code_keeps_the_old_reason(tmp_path):
    w = World(tmp_path, max_attempts_per_shot=2)
    w.still_script["S1"] = ["FAIL", "FAIL"]
    w.go()
    assert w.state()["stills"]["S1"]["reason"] == "KF_CHECK_UNRESOLVED"


def test_a_drift_redraw_survives_a_crash_between_intake_and_the_wave_result(tmp_path):
    """The custody-held path re-reads ``kf_check.json`` (reconcile): the drift FAIL on disk becomes a redraw, once."""
    w = DriftWorld(tmp_path, max_attempts_per_shot=3)
    w.hold = True
    w.still_script["S1"] = ["FAIL"]
    calls = {"n": 0}

    def custody(jd, info):
        calls["n"] += 1
        w.hold = False          # the redraw is a clean wave
        return (calls["n"] > 1, "")
    w.custody = custody
    out, code = w.go()
    assert out["items"]["stills"]["S1"] == "PASS"
    st = w.state()["stills"]["S1"]
    assert st["attempts"] == 2                                               # the held take + exactly one redraw
    assert len([x for x in w.sent if x["wave"]["kind"] == "stills"]) == 2    # not lost, not doubled


# ---- review fixes (Codex review of the keyframe stage) -----------------------------------------------------------------
def test_an_odd_framing_gate_classes_value_does_not_raise():
    for bad in (True, 3, "INSERT_OR_BODY_PART", None):
        assert KD.is_detail_shot({"framing": "Close-up", "framing_gate": {"classes": bad}}) in (False, True)
    assert KD.size_item({"framing": "Close-up", "framing_gate": {"classes": True}}, [_face(0.33)])["status"] == "PASS"


def test_a_shot_level_time_of_day_is_read_like_the_continuity_one(tmp_path):
    day = _frame(tmp_path / "d.png", "day")
    shot = {"shot_id": "S1", "time_of_day": "night", "lighting_mood": "warm tungsten practicals"}
    assert KD.planned_tod(shot) == "night"
    item = KD.light_item(shot, day)
    assert item["status"] == "FAIL" and item["origin"] == "MODEL" and item["drawn"] == "day"


def test_the_correction_names_the_planned_framing_and_the_drawn_direction():
    wide = KD.size_item({"framing": "Extreme Close-up"}, [_face(0.15)])        # an ECU drawn as a medium = wider
    assert wide["direction"] == "wider" and wide["origin"] == "MODEL"
    text = " ".join(KD.correction_text({"items": {"size_drift": wide}}))
    assert "not a wider shot" in text and "Extreme Close-up" in text
    tight = KD.size_item({"framing": "Wide Shot"}, [_face(0.50)])
    assert "not a tighter shot" in " ".join(KD.correction_text({"items": {"size_drift": tight}}))


def test_a_macro_framing_is_a_detail_shot_and_a_face_in_it_trips():
    shot = {"framing": "Macro of the hands", "shot_id": "S1"}
    assert KD.is_detail_shot(shot)
    item = KD.size_item(shot, [_face(0.15)])
    assert item and item["status"] == "FAIL" and item["origin"] == "MODEL"


def test_the_flag_is_take_drift_gate_v1_and_the_summary_carries_the_origins():
    assert KD.FLAG == "take_drift_gate_v1"
    assert KD.enabled({"world_rules": {"take_drift_gate_v1": True}}) and not KD.enabled({"world_rules": {"kf_drift_gate_v1": True}})
    assert KD.summary([])["origins"] == {"KF_SIZE_DRIFT": "MODEL", "KF_LIGHT_DRIFT": "MODEL"}


# ---- size: a mark blocked in the foreground of a wide (farmer25_s2: S601 tripped wrongly, S519 rightly) -------------
def _blocked(sid: str, framing: str = "Wide Establishing Shot", depth: str = "front") -> dict:
    return _shot(sid, framing, blocking={"marks": {"CHAR_ANDRE": {"side": "right", "depth": depth}}})


def _named(hr: float, who: str = "CHAR_ANDRE") -> dict:
    return {**_face(hr), "id": who}


def test_a_character_blocked_in_the_foreground_of_a_wide_gets_half_a_rung_more():
    s601 = KD.size_item(_blocked("S601"), [_named(0.17)])          # 2.33 rungs: the wide the plan asked for
    assert s601["status"] == "PASS" and s601["front_wide_steps"] == KD.KF_FRONT_WIDE_DRIFT_STEPS == 2.5
    s519 = KD.size_item(_blocked("S519", "Wide Shot"), [_named(0.236)])   # 3.17 rungs: drawn as a medium, delivered so
    assert s519["status"] == "FAIL" and s519["reasons"] == ["KF_SIZE_DRIFT"]
    assert KD.params()["front_wide_steps"] == 2.5


@pytest.mark.parametrize("shot, face", [
    (_blocked("S1"), _face(0.17)),                                  # nobody identified: no allowance
    (_blocked("S1", depth="mid"), _named(0.17)),                    # not blocked in the foreground
    (_blocked("S1"), _named(0.17, "CHAR_OTHER")),                   # another character carries no mark
    (_shot("S1", "Wide Establishing Shot"), _named(0.17)),          # no blocking at all
    (_blocked("S1", "Extreme Wide Shot"), _named(0.095)),           # the allowance is for a planned wide only
    (_blocked("S1", "Medium Wide Shot"), _named(0.236)),
])
def test_every_other_two_rung_drift_still_trips(shot, face):
    assert KD.size_item(shot, [face])["status"] == "FAIL"


def test_the_foreground_allowance_never_hides_a_second_oversized_face():
    other = _named(0.16, "CHAR_OTHER")                              # smaller than the lead, 2.17 rungs, no front mark
    assert KD.size_item(_blocked("S1"), [_named(0.17), other])["status"] == "FAIL"


def test_the_keyframe_check_hands_the_identity_to_the_size_rule(tmp_path, monkeypatch, fake_models):
    shots = [_blocked("KF_FRONT"), _blocked("KF_MID", depth="mid")]
    faces = {"KF_FRONT": [_face(0.17)], "KF_MID": [_face(0.17)]}
    out = _check(tmp_path, monkeypatch, shots, {"KF_FRONT": "day", "KF_MID": "day"}, faces, True)
    assert _row(out, "KF_FRONT")["items"]["size_drift"]["status"] == "PASS"
    assert _row(out, "KF_MID")["items"]["size_drift"]["status"] == "FAIL"


# ---- autopilot: a drifted take is re-sent with the correction, then split; the keyframe is redrawn only when it is off ---
SIZE_LINE = ("DEFECT_TAKE_SIZE_DRIFT: origin=MODEL; kept window is 3.4 rungs wider than the planned Extreme Close-up "
             "(zoom x0.25 since the first frame)")
KF_OFF_LINE = f"DEFECT_FACE_IDENTITY_DRIFT: x; {LA.KF_OFF_NOTE}"


def _drift_world(tmp_path, script, **over) -> World:
    w = World(tmp_path, **{"max_attempts_per_shot": 3, **over})
    size = {"status": "FAIL", "reasons": ["TAKE_SIZE_DRIFT"], "planned": "Extreme Close-up"}
    w.report["per_shot_qc"]["V1"] = {"metrics": {"take_drift": {
        "reasons": ["TAKE_SIZE_DRIFT"], "items": {"size": size},
        "spans": [{"code": "TAKE_SIZE_DRIFT", "from_s": 2.5}]}}}
    w.video_script["V1"] = list(script)
    return w


def _waves(w: World, kind: str) -> list:
    return [x["wave"] for x in w.sent if x["wave"]["kind"] == kind]


def _corrections(wave: dict):
    a = wave["spec_args"]
    return json.loads(Path(a[a.index("--corrections") + 1]).read_text(encoding="utf-8")) if "--corrections" in a else None


def test_a_drifted_take_is_resent_with_the_correction_and_the_keyframe_is_left_alone(tmp_path):
    w = _drift_world(tmp_path, [("QC_REJECT", [SIZE_LINE]), "PASS"])
    out, code = w.go()
    assert (code, out["code"]) == (0, "DONE")
    first, second = _waves(w, "video")
    assert _corrections(first) is None
    text = _corrections(second)["V1"]
    assert "Extreme Close-up" in text and "no zoom" in text
    assert len(_waves(w, "stills")) == 1                       # the keyframe passed its check: never redrawn
    route = w.state()["video"]["V1"]["route"]
    assert route["action"] == "resend_take" and route["origin"] == "MODEL"


def test_a_second_drift_asks_for_a_shorter_or_split_beat_and_sends_nothing_more(tmp_path):
    w = _drift_world(tmp_path, [("QC_REJECT", [SIZE_LINE]), ("QC_REJECT", [SIZE_LINE]), "PASS"])
    out, code = w.go()
    st = w.state()["video"]["V1"]
    assert code == 1 and (st["status"], st["reason"]) == ("FLAGGED", LA.SPLIT_ACTION)
    assert st["route"]["drift_from_s"] == 2.5 and st["route"]["origin"] == "MODEL"
    assert len(_waves(w, "video")) == 2 and len(_waves(w, "stills")) == 1
    assert LA.SPLIT_ACTION in w.attention()


def test_a_drift_with_no_attempt_left_is_split_never_kept(tmp_path):
    w = _drift_world(tmp_path, [("QC_REJECT", [SIZE_LINE])], max_attempts_per_shot=1)
    out, code = w.go()
    st = w.state()["video"]["V1"]
    assert code == 1 and st["reason"] == LA.SPLIT_ACTION and len(_waves(w, "video")) == 1


def test_only_a_keyframe_that_is_off_is_redrawn(tmp_path):
    w = _drift_world(tmp_path, [("QC_REJECT", [SIZE_LINE, KF_OFF_LINE]), "PASS"])
    out, code = w.go()
    assert (code, out["code"]) == (0, "DONE")
    assert len(_waves(w, "stills")) == 2
    route = w.state()["video"]["V1"]["route"]
    assert route["action"] == "restage_start_still" and route["origin"] == "PIPELINE"


def test_another_defect_goes_to_the_router_and_its_later_send_keeps_the_correction(tmp_path):
    # the face line has no "from Ns" (not shown to start inside the take): the identity route decides, not this one
    w = _drift_world(tmp_path, [("QC_REJECT", ["DEFECT_FACE_IDENTITY_DRIFT: x", SIZE_LINE]), "PASS"])
    w.go()
    st = w.state()["video"]["V1"]
    assert st["route"]["action"] == "restage_clean_character_still"
    first, later = _waves(w, "video")
    assert _corrections(first) is None and "no zoom" in _corrections(later)["V1"]


def test_a_retry_without_take_drift_carries_no_corrections_file(tmp_path):
    w = World(tmp_path, max_attempts_per_shot=3)
    w.video_script["V1"] = [("QC_REJECT", ["DEFECT_HARD_CUT"]), "PASS"]
    w.go()
    assert [_corrections(x) for x in _waves(w, "video")] == [None, None]
    assert "take_corrections" not in w.state()["video"]["V1"]


def _unchecked_world(tmp_path, record) -> World:
    w = World(tmp_path, max_attempts_per_shot=3)
    w.report["per_shot_qc"]["V1"] = {"metrics": {"take_drift": record}}
    w.video_script["V1"] = ["PASS"]
    return w


@pytest.mark.parametrize("record", [
    {"status": "NOT_JUDGED", "unchecked": "clip unreadable or no plan to compare with"},
    {"status": "NOT_RUN", "reason": "RuntimeError: boom", "unchecked": "RuntimeError: boom"},
    {"status": "PASS", "size_not_judged": "x", "unchecked": "size not judged, reference lost"},
])
def test_a_take_the_gate_could_not_judge_is_flagged_never_passed(tmp_path, record):
    w = _unchecked_world(tmp_path, record)
    out, code = w.go()
    st = w.state()["video"]["V1"]
    assert (st["status"], st["reason"]) == ("FLAGGED", "TAKE_DRIFT_UNCHECKED") and code == 1
    assert len(_waves(w, "video")) == 1                      # review, not a new send


def test_a_judged_take_or_a_gate_that_is_off_still_passes(tmp_path):
    for record in ({"status": "PASS", "reasons": [], "items": {"size": {"status": "PASS"}}}, None):
        w = World(tmp_path / ("on" if record else "off"), max_attempts_per_shot=3)
        if record:
            w.report["per_shot_qc"]["V1"] = {"metrics": {"take_drift": record}}
        w.video_script["V1"] = ["PASS"]
        out, code = w.go()
        assert (code, out["code"]) == (0, "DONE") and w.state()["video"]["V1"]["status"] == "PASS"


def test_unchecked_helper_reads_only_the_recorded_reason():
    rep = {"per_shot_qc": {"A": {"metrics": {"take_drift": {"status": "NOT_JUDGED", "unchecked": "why"}}},
                           "B": {"metrics": {"take_drift": {"status": "FAIL", "unchecked": "ignored"}}},
                           "C": {"metrics": {}}}}
    assert LA.take_drift_unchecked(rep, "A") == "why"
    assert LA.take_drift_unchecked(rep, "B") == "" and LA.take_drift_unchecked(rep, "C") == ""
    assert LA.take_drift_unchecked({}, "A") == "" and LA.take_drift_unchecked(None, "A") == ""


def test_the_retake_sentence_is_never_empty():
    assert "lighting" in LA.retake_correction({}, ["TAKE_LIGHT_DRIFT"])
    assert "no zoom" in LA.retake_correction({}, ["TAKE_FRAMING_DRIFT"])


# ---- the final audit: a drift found only there is re-sent with the correction; an unjudged PASS is flagged ---------------
def _final_audit_regression(world: World, line: str) -> None:
    calls = {"n": 0}

    def hook(w):
        calls["n"] += 1
        if calls["n"] == 1:
            w.report["passed_clips"].pop("V1")
            w.report["failed_or_missing"].append({"shot_id": "V1", "reason": "QC_REJECT", "defects": [line]})
            (w.muse / "qc_audit_report.json").write_text(json.dumps(w.report), encoding="utf-8")
    world.audit_hook = hook


def test_a_drift_found_by_the_final_audit_is_resent_with_the_correction(tmp_path):
    w = _drift_world(tmp_path, ["PASS", "PASS"])
    _final_audit_regression(w, SIZE_LINE)
    out, code = w.go()
    first, second = _waves(w, "video")
    assert _corrections(first) is None and "no zoom" in _corrections(second)["V1"]
    assert (code, out["code"]) == (0, "DONE")
    assert w.state()["video"]["V1"]["route"]["action"] == "resend_take"


def test_a_plain_final_audit_regression_is_still_sent_again_unchanged(tmp_path):
    w = World(tmp_path, max_attempts_per_shot=3)
    _final_audit_regression(w, "DEFECT_HARD_CUT")
    w.video_script["V1"] = ["PASS", "PASS"]
    out, code = w.go()
    assert [_corrections(x) for x in _waves(w, "video")] == [None, None] and out["code"] == "DONE"


def test_the_final_audit_flags_a_pass_the_gate_could_not_judge(tmp_path):
    w = World(tmp_path, max_attempts_per_shot=3)
    w.video_script["V1"] = ["PASS"]

    def hook(world):
        world.report["per_shot_qc"]["V1"] = {"metrics": {"take_drift": {
            "status": "NOT_RUN", "reason": "RuntimeError: boom", "unchecked": "RuntimeError: boom"}}}
        (world.muse / "qc_audit_report.json").write_text(json.dumps(world.report), encoding="utf-8")
    w.audit_hook = hook
    out, code = w.go()
    st = w.state()
    assert (st["video"]["V1"]["status"], st["video"]["V1"]["reason"]) == ("FLAGGED", "TAKE_DRIFT_UNCHECKED")
    assert code == 1 and st["final_audit"]["pass_count"] == 0 and len(_waves(w, "video")) == 1
