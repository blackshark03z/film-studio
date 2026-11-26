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
