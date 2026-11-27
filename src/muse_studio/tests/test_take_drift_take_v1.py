"""``world_rules.take_drift_gate_v1``, take stage: the KEPT window of a take is judged against the keyframe / plan
(``studio_face.take_drift``). farmer25_s2 S510: a planned night ECU of hands zoomed out to a medium by ~4.5 s, the trim cut
the matching head, kept the drifted tail, QC passed it. Synthetic frames and fakes only: no models, no network, no film."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tests"))

cv2 = pytest.importorskip("cv2")
np = pytest.importorskip("numpy")

from film_pipeline.agentic import lane_autopilot as LA  # noqa: E402
from muse_studio import cli as CLI  # noqa: E402
from muse_studio.core.film_qc_engine import FilmQCEngine  # noqa: E402
from studio_face import take_drift as TD  # noqa: E402


# ---- synthetic samples (pure judging) --------------------------------------------------------------------------------
def _samples(scales, p50=60.0, dark=0.5, step=0.5, broken=()):
    first = min(broken) if broken else None
    return [{"t": round(i * step, 3), "scale": s, "inliers": 0 if i in broken else 500, "broken": i in broken,
             "lost": first is not None and i >= first, "p50": p50, "dark": dark} for i, s in enumerate(scales)]


def _s510_scales():
    """ECU at t=0, pulling out to ~x0.25 (a medium) by 4.5 s, then steady: what the raw S510 take did."""
    return [max(0.25, 1.0 - 0.17 * i) if i <= 9 else 0.25 for i in range(20)]


ECU = {"shot_id": "S510", "framing": "Extreme Close-up", "shot_role": "insert", "continuity": {"time_of_day": "night"}}


def test_s510_like_zoom_out_in_the_kept_tail_trips_and_the_trim_is_pipeline():
    r = TD.judge(ECU, _samples(_s510_scales()), (4.5, 9.5), {"p50": 51.0})
    assert r["status"] == "FAIL" and r["reasons"] == ["TAKE_SIZE_DRIFT"]
    assert r["origin"] == {"TAKE_SIZE_DRIFT": "MODEL"}                              # the generator broke the instruction ...
    assert [p["code"] for p in r["pipeline"]] == ["AUTO_SETTLE_TRIM_KEPT_DRIFT"]    # ... our trim kept the tail, QC passed it
    assert r["pipeline"][0]["origin"] == "PIPELINE"
    assert r["items"]["size"]["steps"] <= -2.0 and r["items"]["size"]["direction"] == "wider"
    line = TD.defect_text(r)[0]
    assert line.startswith("TAKE_SIZE_DRIFT: origin=MODEL;") and "wider" in line
    assert "origin=PIPELINE" in TD.pipeline_text(r)[0]


def test_the_same_drift_without_a_trimmed_head_is_model_only():
    r = TD.judge(ECU, _samples(_s510_scales()), (0.0, 9.5), {"p50": 51.0})
    assert r["status"] == "FAIL" and r["pipeline"] == []


def test_a_steady_clip_and_a_mild_move_do_not_trip():
    assert TD.judge(ECU, _samples([1.0] * 20), (0.0, 9.5), {"p50": 51.0})["status"] == "PASS"
    mcu = {"shot_id": "S612", "framing": "Medium Close-up"}
    r = TD.judge(mcu, _samples([1.0 + 0.012 * i for i in range(20)]), (3.0, 9.5), None)   # ~x1.2 by the end (S612: +0.45 rung)
    assert r["status"] == "PASS" and abs(r["items"]["size"]["steps"]) < 1.0


def test_a_push_in_of_two_rungs_trips_in_the_tighter_direction():
    r = TD.judge({"shot_id": "S1", "framing": "Wide Shot"}, _samples([1.0 + 0.4 * i for i in range(12)]), (0.0, 5.5), None)
    assert r["reasons"] == ["TAKE_SIZE_DRIFT"] and r["items"]["size"]["direction"] == "tighter"


def test_lost_tracking_is_not_judged_never_a_trip():
    r = TD.judge(ECU, _samples(_s510_scales(), broken=range(1, 20)), (4.5, 9.5), None)
    assert r["status"] == "NOT_JUDGED" and r["reasons"] == [] and "size" not in r["items"]


def test_a_planned_camera_move_is_not_size_judged():
    wide = {"shot_id": "S1", "framing": "Wide Shot", "camera_motion": "slow push-in", "allow_camera_motion": True}
    r = TD.judge(wide, _samples([1.0 + 0.4 * i for i in range(12)]), (0.0, 5.5), None)      # x5.4 by the end, as planned
    assert r["status"] != "FAIL" and "size" not in r["items"]
    assert TD.judge({**wide, "allow_camera_motion": False, "camera_motion": "dolly out"},
                    _samples([1.0 + 0.4 * i for i in range(12)]), (0.0, 5.5), None)["status"] != "FAIL"
    # the static plan of every farmer25_s2 shot still trips
    assert TD.judge({**ECU, "allow_camera_motion": False, "camera_motion": "static"}, _samples(_s510_scales()),
                    (4.5, 9.5), None)["status"] == "FAIL"


def test_a_reference_lost_before_the_kept_window_is_not_judged_either_way():
    sc = [1.0, 1.0, 1.0, 0.25, 0.25, 0.25, 0.25, 0.25, 0.25, 0.25, 0.25, 0.25]
    r = TD.judge(ECU, _samples(sc, broken=[3]), (2.0, 5.5), None)                    # drift seen only through the lost link
    assert r["status"] == "NOT_JUDGED" and "size" not in r["items"]
    r = TD.judge(ECU, _samples([1.0] * 12, broken=[1]), (2.0, 5.5), None)            # first pair lost, steady tail: no PASS 0.0
    assert r["status"] == "NOT_JUDGED" and "size" not in r["items"]
    r = TD.judge(ECU, _samples([1.0] * 12, broken=[1]), (2.0, 5.5), {"p50": 60.0})   # light passes: the size gap is recorded
    assert r["status"] == "PASS" and r["size_not_judged"] == TD.LOST_REASON


def test_a_partly_tracked_tail_is_never_a_pass_but_its_tracked_part_can_trip():
    # tracked and on plan up to 5.5 s, link broken at 6.0 s, zoom-out hidden in the lost tail
    sc = [1.0] * 12 + [0.25] * 8
    r = TD.judge(ECU, _samples(sc, broken=[12]), (4.5, 10.0), {"p50": 60.0})
    assert "size" not in r["items"] and r["size_not_judged"] == TD.LOST_REASON
    r = TD.judge(ECU, _samples(sc), (4.5, 10.0), None)                                # the same scales, fully tracked
    assert r["reasons"] == ["TAKE_SIZE_DRIFT"]
    # the tracked part already drifted: a later break does not clear it
    r = TD.judge(ECU, _samples(_s510_scales(), broken=[16]), (4.5, 9.5), None)
    assert r["reasons"] == ["TAKE_SIZE_DRIFT"] and "size_not_judged" not in r


def test_the_chain_marks_every_sample_after_a_broken_pair_as_lost():
    frames = [(i * 0.5, np.zeros((36, 64, 3), np.uint8)) for i in range(4)]
    out = TD.chain_scales(frames, pair_fn=lambda a, b: (None, 0), feat_fn=lambda im: 1, stats_fn=lambda im: {"p50": 0.0, "dark": 1.0})
    assert [o["lost"] for o in out] == [False, True, True, True]


def test_the_kept_window_is_half_open_and_never_falls_back_to_the_dropped_part():
    sc = [1.0, 0.25, 0.25]
    assert TD.judge(ECU, _samples(sc), (0.0, 1.0), None)["status"] == "NOT_JUDGED"       # t=1.0 is trim_out: not kept
    r = TD.judge(ECU, _samples([1.0, 0.25, 0.25, 0.25]), (4.5, 9.5), None)               # samples only inside the trimmed head
    assert r["status"] == "NOT_JUDGED" and r["pipeline"] == []


def test_unknown_framing_or_no_samples_is_not_judged():
    assert TD.judge({"shot_id": "S1", "framing": ""}, _samples([0.2] * 20), (0.0, 9.5), None)["status"] == "NOT_JUDGED"
    assert TD.judge(ECU, [], (0.0, 5.0), None)["status"] == "NOT_JUDGED"
    assert TD.judge(ECU, None, None, None)["status"] == "NOT_JUDGED"


def test_light_drift_trips_both_ways_only_with_a_real_shift_from_the_keyframe():
    night = {"shot_id": "S1", "framing": "Medium Shot", "continuity": {"time_of_day": "night"}}
    day = {"shot_id": "S2", "framing": "Medium Shot", "continuity": {"time_of_day": "day"}}
    bright = _samples([1.0] * 12, p50=150.0, dark=0.02)
    r = TD.judge(night, bright, (0.0, 5.5), {"p50": 40.0})
    assert r["reasons"] == ["TAKE_LIGHT_DRIFT"] and r["items"]["light"]["drawn"] == "day"
    assert r["origin"] == {"TAKE_LIGHT_DRIFT": "MODEL"} and "TAKE_LIGHT_DRIFT" in TD.defect_text(r)[0]
    r = TD.judge(day, _samples([1.0] * 12, p50=15.0, dark=0.9), (0.0, 5.5), {"p50": 120.0})
    assert r["reasons"] == ["TAKE_LIGHT_DRIFT"] and r["items"]["light"]["drawn"] == "night"
    # a take as bright as its own keyframe is the keyframe's problem (KF gate), not a take drift
    assert TD.judge(night, bright, (0.0, 5.5), {"p50": 140.0})["status"] == "PASS"


def test_light_is_not_judged_without_a_keyframe_or_a_clear_time_of_day():
    night = {"shot_id": "S1", "framing": "Medium Shot", "continuity": {"time_of_day": "night"}}
    dusk = {"shot_id": "S1", "framing": "Medium Shot", "continuity": {"time_of_day": "dusk"}}
    bright = _samples([1.0] * 12, p50=150.0, dark=0.02)
    assert "light" not in TD.judge(night, bright, (0.0, 5.5), None)["items"]
    assert "light" not in TD.judge(dusk, bright, (0.0, 5.5), {"p50": 40.0})["items"]


def test_correction_text_holds_framing_and_light():
    r = TD.judge(ECU, _samples(_s510_scales()), (4.5, 9.5), {"p50": 51.0})
    text = " ".join(TD.correction_text(r))
    assert "locked" in text and "Extreme Close-up" in text
    assert TD.correction_text({"items": {}}) == []


# ---- the measuring itself, on real (synthetic) pixels ------------------------------------------------------------------
def _textured(w=1280, h=720, seed=3):
    rng = np.random.default_rng(seed)
    im = cv2.GaussianBlur(rng.integers(0, 255, (h, w, 3), dtype=np.uint8), (0, 0), 3)
    for _ in range(160):
        c = tuple(int(x) for x in rng.integers(0, 255, 3))
        p = (int(rng.integers(0, w)), int(rng.integers(0, h)))
        if rng.random() < 0.5:
            cv2.circle(im, p, int(rng.integers(6, 40)), c, -1)
        else:
            cv2.rectangle(im, p, (p[0] + int(rng.integers(10, 80)), p[1] + int(rng.integers(10, 80))), c, -1)
    return im


def _zoomed(im, s):
    h, w = im.shape[:2]
    m = np.float32([[s, 0, w / 2 * (1 - s)], [0, s, h / 2 * (1 - s)]])
    return cv2.warpAffine(im, m, (w, h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)


def test_the_orb_chain_measures_a_zoom_out_and_a_steady_clip():
    base = _textured()
    out = TD.chain_scales((i * 0.5, _zoomed(base, 0.78 ** i)) for i in range(8))         # x0.78 per sample
    assert out[0]["scale"] == 1.0 and not out[0]["broken"]
    assert out[-1]["scale"] == pytest.approx(0.78 ** 7, rel=0.15) and not any(s["broken"] for s in out[1:])
    r = TD.judge({"shot_id": "S", "framing": "Extreme Close-up"}, out, (0.0, 4.0), None)
    assert r["reasons"] == ["TAKE_SIZE_DRIFT"]
    steady = TD.chain_scales((i * 0.5, base) for i in range(8))
    assert all(abs(s["scale"] - 1.0) < 0.01 for s in steady)
    assert TD.judge({"shot_id": "S", "framing": "Extreme Close-up"}, steady, (0.0, 3.5), None)["status"] == "PASS"


def test_a_blank_frame_breaks_the_chain_instead_of_inventing_a_zoom():
    base = _textured()
    out = TD.chain_scales([(0.0, base), (0.5, np.zeros_like(base)), (1.0, base)])
    assert out[1]["broken"] and out[1]["scale"] == 1.0 and out[2]["broken"]


def test_an_unreadable_clip_is_not_judged(tmp_path):
    bad = tmp_path / "nope.mp4"
    bad.write_bytes(b"not a video")
    assert TD.analyse_clip(bad) is None
    assert TD.analyse_clip(tmp_path / "missing.mp4") is None


# ---- wiring: flag, cache key, engine, autopilot -------------------------------------------------------------------------
def test_the_cli_injects_the_per_shot_key_only_when_the_flag_is_json_true():
    assert CLI._take_drift_key({"world_rules": {"take_drift_gate_v1": True}}) == TD.ANALYSIS_VERSION
    for bible in (None, {}, {"world_rules": {}}, {"world_rules": {"take_drift_gate_v1": False}},
                  {"world_rules": {"take_drift_gate_v1": "true"}}, {"world_rules": {"take_drift_gate_v1": 1}}):
        assert CLI._take_drift_key(bible) is None
    assert TD.enabled({"take_drift_gate": TD.ANALYSIS_VERSION}) and not TD.enabled({}) and not TD.enabled(None)


def test_the_cache_key_differs_with_the_flag_and_is_untouched_without_it():
    shot = {"shot_id": "S1", "framing": "Close-up"}
    off = CLI._qc_cache_key("sha", shot, "fp", 3.0)
    assert CLI._qc_cache_key("sha", dict(shot), "fp", 3.0) == off
    assert CLI._qc_cache_key("sha", {**shot, "take_drift_gate": TD.ANALYSIS_VERSION}, "fp", 3.0) != off


def test_the_autopilot_routes_take_drift_codes_through_the_camera_family():
    lines = ["DEFECT_TAKE_SIZE_DRIFT: origin=MODEL; kept window is 3.4 rungs wider ...",
             "DEFECT_TAKE_LIGHT_DRIFT: origin=MODEL; planned night ..."]
    assert LA.defect_codes(lines) == ["CAMERA_INSTABILITY"]
    assert LA.DEFECT_MAP["TAKE_SIZE_DRIFT"] == LA.DEFECT_MAP["TAKE_LIGHT_DRIFT"] == "CAMERA_INSTABILITY"


@pytest.fixture()
def clip(tmp_path):
    from muse_studio.core.video_processor import VideoProcessor
    p = tmp_path / "c.mp4"
    VideoProcessor.create_synthetic_test_clip(p, duration_s=8.0, text="QC")
    return p


def _spec(**extra):
    return {"id": "S510", "dialogue": "", "staging": {"kind": "source_action"}, "audio_mode": "SILENT_ACTION",
            "framing": "Extreme Close-up", "continuity": {"time_of_day": "night"}, "duration_s": 10.0, **extra}


def test_engine_flag_off_never_runs_the_gate_and_leaves_no_trace(clip, monkeypatch):
    calls = []
    monkeypatch.setattr(TD, "analyse_clip", lambda *a, **k: calls.append(a) or _samples(_s510_scales()))
    res = FilmQCEngine.evaluate_generated_clip(clip, _spec(), min_duration_s=2.0)
    assert calls == [] and "take_drift" not in res["metrics"]
    assert not any("TAKE_" in x for x in res["defects"] + res["warnings"])


def test_engine_flag_on_rejects_a_drifted_take_and_records_the_origins(clip, monkeypatch):
    monkeypatch.setattr(TD, "analyse_clip", lambda *a, **k: _samples(_s510_scales()))
    res = FilmQCEngine.evaluate_generated_clip(clip, _spec(take_drift_gate=TD.ANALYSIS_VERSION), min_duration_s=2.0)
    assert res["verdict"] == "REJECT"
    assert any(d.startswith("DEFECT_TAKE_SIZE_DRIFT: origin=MODEL;") for d in res["defects"])
    td = res["metrics"]["take_drift"]
    assert td["status"] == "FAIL" and td["origin"] == {"TAKE_SIZE_DRIFT": "MODEL"} and td["window"] is not None
    assert "CAMERA_INSTABILITY" in LA.defect_codes(res["defects"])


def test_engine_flag_on_with_a_matching_take_adds_nothing(clip, monkeypatch):
    monkeypatch.setattr(TD, "analyse_clip", lambda *a, **k: _samples([1.0] * 20))
    off = FilmQCEngine.evaluate_generated_clip(clip, _spec(), min_duration_s=2.0)
    on = FilmQCEngine.evaluate_generated_clip(clip, _spec(take_drift_gate=TD.ANALYSIS_VERSION), min_duration_s=2.0)
    assert on["defects"] == off["defects"] and on["verdict"] == off["verdict"]
    assert on["metrics"]["take_drift"]["status"] == "PASS" and "take_drift" not in off["metrics"]


def test_engine_flag_on_records_an_unreadable_clip_never_a_silent_pass(clip, monkeypatch):
    monkeypatch.setattr(TD, "analyse_clip", lambda *a, **k: None)
    res = FilmQCEngine.evaluate_generated_clip(clip, _spec(take_drift_gate=TD.ANALYSIS_VERSION), min_duration_s=2.0)
    assert res["metrics"]["take_drift"]["status"] == "NOT_JUDGED"
    assert res["metrics"]["take_drift"]["unchecked"] == TD.UNREADABLE_REASON   # group 15: the autopilot reads this
    assert any(w.startswith("TAKE_DRIFT_UNCHECKED") for w in res["warnings"])

    def boom(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(TD, "analyse_clip", boom)
    res = FilmQCEngine.evaluate_generated_clip(clip, _spec(take_drift_gate=TD.ANALYSIS_VERSION), min_duration_s=2.0)
    assert res["metrics"]["take_drift"]["status"] == "NOT_RUN"
    assert "boom" in res["metrics"]["take_drift"]["unchecked"]
    assert any(w.startswith("TAKE_DRIFT_UNCHECKED") for w in res["warnings"])


def test_unchecked_reason_covers_every_way_a_take_is_not_judged():
    assert TD.unchecked_reason({"status": "NOT_JUDGED"}) == TD.UNREADABLE_REASON
    assert TD.unchecked_reason({"status": "NOT_RUN", "reason": "RuntimeError: x"}) == "RuntimeError: x"
    assert TD.LOST_REASON in TD.unchecked_reason({"status": "PASS", "size_not_judged": TD.LOST_REASON})
    assert TD.FEW_SAMPLES_REASON in TD.unchecked_reason({"status": "PASS", "size_not_judged": TD.FEW_SAMPLES_REASON})
    # a verdict is not unchecked: a FAIL (even with the size lost), a plain PASS and the legitimate skips
    assert TD.unchecked_reason({"status": "FAIL", "size_not_judged": TD.LOST_REASON}) == ""
    assert TD.unchecked_reason({"status": "PASS"}) == ""
    assert TD.unchecked_reason({"status": "PASS", "size_not_judged": "camera move planned"}) == ""


def test_engine_flag_on_a_lost_reference_under_a_pass_is_recorded_unchecked(clip, monkeypatch):
    samples = _samples([1.0] * 20, broken=[1])
    monkeypatch.setattr(TD, "analyse_clip", lambda *a, **k: samples)
    res = FilmQCEngine.evaluate_generated_clip(
        clip, _spec(take_drift_gate=TD.ANALYSIS_VERSION), min_duration_s=2.0)
    td = res["metrics"]["take_drift"]          # nothing else was judgeable here: NOT_JUDGED, still recorded as unchecked
    assert td["status"] != "FAIL" and td["unchecked"]
    assert any(w.startswith("TAKE_DRIFT_UNCHECKED") for w in res["warnings"])


# ---- spans: where a drift starts, and the trim that has to stop before it ------------------------------------------------
def _late_zoom():
    """On plan for 4 s, then the S510 zoom-out."""
    return _samples([1.0] * 8 + _s510_scales()[1:13])


def test_a_span_starts_at_the_onset_not_where_it_crosses_the_bar():
    samples = _samples(_s510_scales())
    [span] = TD.drift_spans(ECU, samples, {"p50": 51.0})
    assert span["code"] == "TAKE_SIZE_DRIFT" and span["direction"] == "wider"
    assert span["from_s"] < span["trip_s"] and span["to_s"] == 9.5
    onset = next(s for s in samples if s["t"] == span["from_s"])
    assert abs(TD.steps_off_plan(TD.planned_rung(ECU), onset["scale"])) >= TD.ONSET_STEPS
    assert TD.pre_drift_cap_s([span]) == span["from_s"] - TD.STEP_S
    assert TD.pre_drift_cap_s([]) is None


def test_short_blips_mild_moves_lost_samples_and_planned_moves_mark_no_span():
    assert TD.drift_spans(ECU, _samples([1.0] + [0.62] * 10), None) == []            # about one rung: the bar is two
    assert TD.drift_spans(ECU, _samples([1.0] * 5 + [0.25] * 2 + [1.0] * 5), None) == []     # two samples only
    assert TD.drift_spans(ECU, _samples(_s510_scales(), broken=range(1, 20)), None) == []
    moving = {**ECU, "camera_motion": "dolly out", "allow_camera_motion": True}
    assert TD.drift_spans(moving, _samples(_s510_scales()), None) == []
    assert TD.drift_spans(ECU, None, None) == []


def test_a_light_span_reaches_back_to_where_the_shift_began():
    samples = _samples([1.0] * 12, p50=51.0, dark=0.5)
    for k, s in enumerate(samples):
        if k >= 4:
            s.update(p50=80.0)                       # shifted from the keyframe, not yet daylit
        if k >= 6:
            s.update(p50=160.0, dark=0.02)           # daylit under a night plan
    [span] = TD.drift_spans(ECU, samples, {"p50": 51.0})
    assert (span["code"], span["from_s"], span["trip_s"]) == ("TAKE_LIGHT_DRIFT", 2.0, 3.0)


def test_a_window_reaching_a_span_fails_even_when_its_median_does_not_trip():
    samples = _late_zoom()
    start = TD.drift_spans(ECU, samples, None)[0]["from_s"]
    assert TD.judge(ECU, samples, (0.0, start), None)["status"] == "PASS"            # half-open: the onset is outside
    r = TD.judge(ECU, samples, (0.0, start + 0.5), None)
    assert r["status"] == "FAIL" and r["items"]["size"]["span_only"] and r["items"]["size"]["span_from_s"] == start
    line = TD.defect_text(r)[0]
    assert line.startswith("TAKE_SIZE_DRIFT: origin=MODEL;") and f"drifted from {start}s" in line


@pytest.mark.parametrize("window, cap, kw, expected", [
    ((0.0, 7.0), 4.0, {}, (0.0, 4.0)),
    ((1.0, 7.0), 4.0, {}, (1.0, 4.0)),                       # the head stays trimmed when the rest is long enough
    ((3.0, 9.0), 4.0, {}, (0.0, 4.0)),                       # otherwise the head is given back
    ((3.0, 9.0), 4.0, {"cuts": None}, None),                 # ... only when it is known cut-free
    ((3.0, 9.0), 4.0, {"cuts": [{"t": 1.0}]}, None),
    ((0.0, 7.0), 2.0, {}, None),                             # shorter than the minimum
    ((0.0, 7.0), 4.0, {"has_dialogue": True, "speech_start_s": 0.5, "speech_end_s": 5.0}, None),
    ((0.0, 7.0), 4.0, {"has_dialogue": True}, None),         # speech unknown
    ((1.0, 7.0), 4.0, {"has_dialogue": True, "speech_start_s": 0.5, "speech_end_s": 3.0}, None),
    ((0.0, 7.0), 4.0, {"has_dialogue": True, "speech_start_s": 0.5, "speech_end_s": 3.5}, (0.0, 4.0)),
])
def test_the_pre_drift_window_holds_the_minimum_and_the_whole_line(window, cap, kw, expected):
    args = {"min_keep_s": 2.5, "has_dialogue": False, "speech_start_s": None, "speech_end_s": None, "cuts": [], **kw}
    assert FilmQCEngine.fit_window_before_drift(*window, cap, **args) == expected


def _silent(**extra):
    return {"id": "S1", "dialogue": "", "audio_mode": "SILENT_ACTION", "framing": "Extreme Close-up", "duration_s": 8.0,
            "take_drift_gate": TD.ANALYSIS_VERSION, **extra}


def test_engine_trims_back_to_the_pre_drift_part_when_it_is_long_enough(clip, monkeypatch):
    samples = _samples([1.0] * 10 + [0.25] * 6)
    monkeypatch.setattr(TD, "analyse_clip", lambda *a, **k: samples)
    start = TD.drift_spans(_silent(), samples, None)[0]["from_s"]
    res = FilmQCEngine.evaluate_generated_clip(clip, _silent(), min_duration_s=2.0)
    assert res["metrics"]["trim_window"]["trim_out_s"] <= start - TD.STEP_S
    assert any(w.startswith("TAKE_DRIFT_TRIMMED: origin=MODEL") for w in res["warnings"])
    assert not any("TAKE_SIZE_DRIFT" in d for d in res["defects"])
    assert res["metrics"]["take_drift"]["status"] == "PASS"


@pytest.mark.parametrize("scales, extra", [
    (None, {}),                                                      # S510: nothing usable before the drift
    ([1.0] * 10 + [0.25] * 6, {"staging": {"kind": "source_action"}}),    # a source action is never trimmed
])
def test_engine_rejects_when_no_usable_pre_drift_window_exists(clip, monkeypatch, scales, extra):
    monkeypatch.setattr(TD, "analyse_clip", lambda *a, **k: _samples(scales or _s510_scales()))
    res = FilmQCEngine.evaluate_generated_clip(clip, _silent(**extra), min_duration_s=2.0)
    assert res["verdict"] == "REJECT"
    assert any(d.startswith("DEFECT_TAKE_SIZE_DRIFT: origin=MODEL;") for d in res["defects"])
    assert not any(w.startswith("TAKE_DRIFT_TRIMMED") for w in res["warnings"])


def test_engine_records_the_drift_cap_so_a_later_stage_cannot_stretch_into_the_drift(clip, monkeypatch):
    samples = _samples([1.0] * 10 + [0.25] * 6)
    monkeypatch.setattr(TD, "analyse_clip", lambda *a, **k: samples)
    start = TD.drift_spans(_silent(), samples, None)[0]["from_s"]
    res = FilmQCEngine.evaluate_generated_clip(clip, _silent(), min_duration_s=2.0)
    cap = res["metrics"]["trim_window"]["drift_cap_s"]
    assert cap == round(start - TD.STEP_S, 2) and res["metrics"]["trim_window"]["trim_out_s"] <= cap
    off = {k: v for k, v in _silent().items() if k != "take_drift_gate"}      # flag off: no gate, no cap recorded
    assert "drift_cap_s" not in FilmQCEngine.evaluate_generated_clip(clip, off, min_duration_s=2.0)["metrics"]["trim_window"]
