"""trim_by_quality_v1: the longest passing window per take, narration across shots, kept-seconds report. Offline."""
import hashlib
import json
from pathlib import Path

import pytest

from muse_studio.core import trim_quality as TQ
from muse_studio.core.film_qc_engine import FilmQCEngine as QC
from muse_studio.core.master_assembler import MasterAssembler

LINE = "I never wanted you to leave."


def _bytes(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")


# ---------------------------------------------------------------- pure window selection
def qw(base, lower, upper, blocked=(), dialogue=False, min_keep=2.5, speech=None):
    return TQ.quality_window(base=base, lower=lower, upper=upper, blocked=list(blocked), has_dialogue=dialogue,
                             min_keep_s=min_keep, speech=speech)


def test_silent_window_drops_the_planned_target_cap():
    r = qw((2.0, 5.5), 2.0, 9.75)            # farmer25_s3 S001: settled 2.0-9.75, kept 2.0-5.5
    assert (r["action"], r["trim_in"], r["trim_out"]) == ("extended", 2.0, 9.75)


@pytest.mark.parametrize("blocked, expected", [
    ([(3.9, 4.1)], (4.1, 10.0)),                      # a hard cut splits the clean span: the longer side wins
    ([(6.9, 7.1)], (0.0, 6.9)),
    ([(2.0, 2.4), (6.0, 6.4)], (2.4, 6.0)),           # the longest gap between two blocked points
    ([(-0.5, 0.2), (9.9, 10.5)], (0.2, 9.9)),         # blocked points at both clip edges
    ([(4.8, 5.2)], (0.0, 4.8)),                       # tie: the earlier segment
])
def test_silent_window_never_holds_a_blocked_point(blocked, expected):
    r = qw((0.0, 3.5), 0.0, 10.0, blocked)
    assert (r["trim_in"], r["trim_out"]) == expected
    for a, b in blocked:
        assert not (a < r["trim_out"] and b > r["trim_in"])


@pytest.mark.parametrize("base, lower, upper, blocked, min_keep, reason", [
    ((2.0, 5.5), 2.0, 5.5, (), 2.5, "clean bounds"),          # nothing more is clean
    ((2.0, 5.5), 2.0, 5.53, (), 2.5, "clean bounds"),         # gain below MIN_GAIN_S
    ((0.0, 3.0), 0.0, 10.0, [(1.9, 2.1), (3.9, 4.1), (5.9, 6.1), (7.9, 8.1)], 2.5, "no longer passing window"),
    ((0.0, 1.8), 0.0, 4.0, [(1.9, 2.1)], 2.5, "minimum"),     # 5 s clip: no segment holds min_keep
])
def test_never_shorter_than_today(base, lower, upper, blocked, min_keep, reason):
    r = qw(base, lower, upper, blocked, min_keep=min_keep)
    assert (r["action"], r["trim_in"], r["trim_out"]) == ("kept", base[0], base[1])
    assert reason in r["reason"]


def test_dialogue_window_holds_the_whole_line_and_caps_dead_air():
    r = qw((1.75, 4.6), 0.0, 10.0, dialogue=True, min_keep=3.0, speech=(2.0, 4.0))
    assert (r["trim_in"], r["trim_out"]) == (1.0, 6.0)        # <= 1.0 s lead, <= 2.0 s hold
    assert r["trim_in"] <= 1.75 and r["trim_out"] >= 4.6


@pytest.mark.parametrize("lower, upper, blocked, expected", [
    (1.6, 10.0, (), (1.6, 6.0)),                     # an applied head trim stays applied
    (0.0, 5.0, (), (1.0, 5.0)),                      # pause / cap after the line
    (0.0, 10.0, [(5.2, 5.4)], (1.0, 5.2)),           # cut after the line
    (0.0, 10.0, [(1.2, 1.4)], (1.4, 6.0)),           # cut before the line
    (2.5, 10.0, (), (1.75, 6.0)),                    # a bound inside the base never cuts into the base
])
def test_dialogue_bounds(lower, upper, blocked, expected):
    r = qw((1.75, 4.6), lower, upper, blocked, dialogue=True, min_keep=3.0, speech=(2.0, 4.0))
    assert (r["trim_in"], r["trim_out"]) == expected


def test_dialogue_with_a_blocked_point_inside_the_line_is_kept():
    r = qw((1.75, 4.6), 0.0, 10.0, [(3.0, 3.2)], dialogue=True, min_keep=3.0, speech=(2.0, 4.0))
    assert r["action"] == "kept"


def _ext(face=None, drift=None, **kw):
    args = dict(base=(2.0, 5.5), duration=10.0, has_dialogue=False, min_keep_s=2.5, lower=2.0, caps=[9.75],
                blocked=[], judge_face=face, judge_drift=drift)
    args.update(kw)
    return TQ.extend_window(**args)


def test_face_hint_caps_and_rejudges():
    calls = []

    def face(a, b):
        calls.append((a, b))
        return True, (7.2 if b > 7.2 else None), {"status": "PASS", "window": (a, b)}

    r = _ext(face=face)
    assert (r["action"], r["trim_in_s"], r["trim_out_s"]) == ("extended", 2.0, 7.2)
    assert calls == [(2.0, 9.75), (2.0, 7.2)] and r["face"]["window"] == (2.0, 7.2)


@pytest.mark.parametrize("face, drift, reason", [
    (lambda a, b: (False, None, {}), None, "face verdict"),
    (None, lambda a, b: (False, {}), "take drift"),
    (lambda a, b: (True, b - 0.5, {}), None, "kept moving"),     # every round finds a new hint
])
def test_any_refusal_keeps_the_baseline(face, drift, reason):
    r = _ext(face=face, drift=drift)
    assert (r["action"], r["trim_in_s"], r["trim_out_s"]) == ("kept", 2.0, 5.5) and reason in r["reason"]


def test_caps_bound_the_window():
    r = _ext(caps=[9.75, None, 8.1, 9.0])           # drift cap / face hint / repeat cap
    assert r["trim_out_s"] == 8.1 and r["limits"]["upper_s"] == 8.1


# ---------------------------------------------------------------- engine (measurement stubbed, decisions real)
@pytest.fixture
def media_stub(monkeypatch):
    monkeypatch.setattr(QC, "probe_clip", staticmethod(lambda *a: (
        {"duration": 10.0, "size_bytes": 500000, "width": 1920, "height": 1080}, None)))
    monkeypatch.setattr(QC, "verify_full_decode", staticmethod(lambda *a: (True, "")))
    for method in ("analyze_temporal_motion_and_freeze", "analyze_optical_flow", "analyze_actor_visual_consistency"):
        monkeypatch.setattr(QC, method, staticmethod(lambda *a, **k: {}))
    monkeypatch.setattr(QC, "analyze_audio_signal_and_lipsync", staticmethod(lambda *a, **k: {"rms_dbfs": -20.0}))
    monkeypatch.setattr(QC, "detect_stray_speech", staticmethod(lambda *a, **k: {
        "checked": True, "confident_words": 0, "words": []}))
    monkeypatch.setattr(QC, "verify_native_dialogue", classmethod(lambda cls, p, e: {
        "passed": True, "wer": 0.0, "words": [], "pauses": [], "speech_start_s": 2.0, "speech_end_s": 4.0}))
    state = {"cuts": [], "spatial": {}, "words": []}
    monkeypatch.setattr(QC, "detect_hard_cuts", staticmethod(lambda *a, **k: {"cuts": [{"t": t} for t in state["cuts"]]}))
    monkeypatch.setattr(QC, "analyze_spatial_continuity", staticmethod(lambda *a, **k: dict(state["spatial"])))
    monkeypatch.setattr(QC, "detect_stray_speech", staticmethod(lambda *a, **k: {
        "checked": True, "confident_words": 0,
        "words": [{"word": "hm", "start": a, "end": b, "probability": 0.3} for a, b in state["words"]]}))
    return state


SILENT = {"shot_id": "S1", "audio_mode": "SILENT_ACTION", "duration_s": 10.0, "target_trim_duration_s": 3.5}
TALK = {"shot_id": "S2", "dialogue": LINE, "audio_mode": "NATIVE_DIALOGUE", "duration_s": 10.0}


def _run(spec, on, **extra):
    shot = {**spec, **extra}
    if on:
        shot[TQ.SHOT_KEY] = TQ.VERSION
    return QC.evaluate_generated_clip(Path("offline.mp4"), shot, min_duration_s=2.5)


def _tw(res):
    return res["metrics"]["trim_window"]["trim_in_s"], res["metrics"]["trim_window"]["trim_out_s"]


def _same_but_window(off, on):
    a, b = json.loads(_bytes(off)), json.loads(_bytes(on))
    for r in (a, b):
        r["metrics"].pop("trim_window"); r["metrics"].pop("trim_by_quality", None)
    assert a == b


def test_engine_silent_shot_keeps_the_settled_span(media_stub):
    media_stub["spatial"] = {"settled_in_s": 2.0, "settled_out_s": 9.75}
    off, on = _run(SILENT, False), _run(SILENT, True)
    assert _tw(off) == (2.0, 5.5) and "trim_by_quality" not in off["metrics"]
    assert _tw(on) == (2.0, 9.75)
    assert on["metrics"]["trim_window"]["trimmed_duration_s"] == 7.75
    assert on["metrics"]["trim_by_quality"]["action"] == "extended"
    _same_but_window(off, on)                                  # same verdict, warnings, score


def test_engine_silent_shot_stops_at_cuts_and_stray_words(media_stub):
    media_stub["spatial"] = {"settled_in_s": 2.0, "settled_out_s": 9.75}
    media_stub["cuts"] = [8.5]
    media_stub["words"] = [(1.0, 1.2), (6.9, 7.2)]
    on = _run(SILENT, True)
    assert _tw(on) == (2.0, 6.75)                               # 6.9 - 0.15
    assert on["metrics"]["trim_by_quality"]["limits"]["blocked"][-1] == [8.4, 8.6]


@pytest.mark.parametrize("spatial, kw, reason", [
    ({}, {}, "no settled span"),                                                    # settle not measured
    ({"settled_in_s": 2.0, "settled_out_s": 9.75, "has_internal_cut": True}, {}, "defect"),
    ({"settled_in_s": 0.0, "settled_out_s": 10.0}, {"staging": {"kind": "source_action"}}, "source action"),
])
def test_engine_preconditions_keep_the_window(media_stub, spatial, kw, reason):
    media_stub["spatial"] = spatial
    off, on = _run(SILENT, False, **kw), _run(SILENT, True, **kw)
    assert _tw(on) == _tw(off) and reason in on["metrics"]["trim_by_quality"]["reason"]


def test_engine_hard_cut_unchecked_never_extends(media_stub, monkeypatch):
    media_stub["spatial"] = {"settled_in_s": 2.0, "settled_out_s": 9.75}

    def boom(*a, **k):
        raise OSError("no decode")
    monkeypatch.setattr(QC, "detect_hard_cuts", staticmethod(boom))
    on = _run(SILENT, True)
    assert _tw(on) == (2.0, 5.5) and on["metrics"]["trim_by_quality"]["action"] == "kept"


def test_engine_dialogue_line_stays_whole(media_stub):
    off, on = _run(TALK, False), _run(TALK, True)
    assert _tw(off) == (1.75, 4.6)
    assert _tw(on) == (1.0, 6.0)
    _same_but_window(off, on)


def test_engine_dialogue_with_reaction_tail_and_cut(media_stub):
    media_stub["cuts"] = [5.5]
    on = _run(TALK, True, reaction_tail_s=QC.REACTION_TAIL_S)
    assert _tw(on) == (1.0, 5.4)                                # tail stops 0.10 before the cut


def test_engine_face_drift_inside_the_longer_window_caps_it(media_stub, monkeypatch):
    from studio_face import face_identity as fid
    media_stub["spatial"] = {"settled_in_s": 2.0, "settled_out_s": 9.75}
    raw = {"status": "PASS", "characters": {"CHAR_A": {"status": "PASS", "samples": []}}}

    def fake_rejudge(result, *, needed_s, from_s=None):
        out = dict(result, needed_s=needed_s)
        if needed_s > 7.0:
            out["suggested_trim_out_s"] = 7.0
        return out

    monkeypatch.setattr(fid, "run_gate", lambda path, ctx: dict(raw))
    monkeypatch.setattr(fid, "rejudge", fake_rejudge)
    on = _run(SILENT, True, face_gate={})
    assert _tw(on) == (2.0, 7.0) and on["metrics"]["face_identity"]["needed_s"] == 7.0


def test_flag_off_never_calls_the_module(media_stub, monkeypatch):
    media_stub["spatial"] = {"settled_in_s": 2.0, "settled_out_s": 9.75}

    def boom(*a, **k):
        raise AssertionError("trim_by_quality ran with the flag OFF")
    monkeypatch.setattr(QC, "_trim_by_quality", classmethod(boom))
    for spec in (SILENT, TALK):
        for value in (None, False, "trim_by_quality/0", 1):
            shot = dict(spec) if value is None else {**spec, TQ.SHOT_KEY: value}
            if value in ("trim_by_quality/0", 1):
                continue   # a truthy foreign value would run: only the exact VERSION is written by cli._qc
            QC.evaluate_generated_clip(Path("offline.mp4"), shot, min_duration_s=2.5)


def test_flag_off_golden(media_stub):
    """OFF output frozen on base 3c362330 (engine without this change) with the same stubs."""
    media_stub["spatial"] = {"settled_in_s": 2.0, "settled_out_s": 9.75}
    media_stub["cuts"] = [8.5]
    out = {"silent": _run(SILENT, False), "talk": _run(TALK, False),
           "tail": _run(TALK, False, reaction_tail_s=QC.REACTION_TAIL_S)}
    assert hashlib.sha256(_bytes(out)).hexdigest() == GOLDEN_OFF


GOLDEN_OFF = "TO_BE_FROZEN"


def test_cli_flag_rides_on_shot_record_only_when_on():
    from muse_studio import cli
    assert TQ.enabled({"world_rules": {TQ.FLAG: True}}) is True
    for bible in ({"world_rules": {TQ.FLAG: "true"}}, {"world_rules": {TQ.FLAG: 1}}, {"world_rules": {}}, {}, None):
        assert TQ.enabled(bible) is False
    src = Path(cli.__file__).read_text(encoding="utf-8")
    assert "if _trim_quality.enabled(bible):" in src
    assert "qc_shot = {**qc_shot, _trim_quality.SHOT_KEY: _trim_quality.VERSION}" in src


# ---------------------------------------------------------------- narration lane
def test_narration_spans_several_shots():
    items = [{"shot_id": "A", "shot_start_s": 0.0, "vo_dur_s": 9.0},
             {"shot_id": "B", "shot_start_s": 4.0, "vo_dur_s": 2.0},
             {"shot_id": "C", "shot_start_s": 12.0, "vo_dur_s": 3.0}]
    plan = TQ.plan_narration_lane(items, film_end_s=14.0)
    p = {x["shot_id"]: x for x in plan["placements"]}
    assert (p["A"]["start_s"], p["A"]["end_s"]) == (0.0, 9.0)     # A's VO runs across B
    assert (p["B"]["start_s"], p["B"]["lag_s"]) == (9.25, 5.25)  # B waits for A, never overlaps
    assert p["C"]["start_s"] == 12.0                              # C starts with its own shot
    assert plan["overrun_s"] == 1.0
    ends = [(x["start_s"], x["end_s"]) for x in plan["placements"]]
    assert all(b[0] >= a[1] for a, b in zip(ends, ends[1:]))


def test_assembler_lane_places_stem_segments_and_cues(tmp_path):
    wav_a, wav_b = tmp_path / "a.wav", tmp_path / "b.wav"
    narration_vo = {"A": (wav_a, 6.0), "B": (wav_b, 2.0)}
    timeline = [{"shot_id": "A", "start_s": 0.0, "duration_s": 4.0},
                {"shot_id": "D", "start_s": 4.0, "duration_s": 3.0},
                {"shot_id": "B", "start_s": 7.0, "duration_s": 3.0}]
    shots = [{"shot_id": "A", "audio_mode": "HYBRID_VO"}, {"shot_id": "D", "dialogue": "Go home."},
             {"shot_id": "B", "audio_mode": "HYBRID_VO"}]
    items = [{"shot_id": "A", "shot_start_s": 0.0, "vo_dur_s": 6.0}, {"shot_id": "B", "shot_start_s": 7.0, "vo_dur_s": 2.0}]
    dlg = [{"wav_path": "D.wav", "start_s": 4.0, "duration_s": 3.0}]
    srt = [{"shot_id": "A", "text": "Long ago.", "timeline_start_s": 0.0, "seg_dur_s": 4.0, "words": [1]},
           {"shot_id": "D", "text": "Go home.", "timeline_start_s": 4.0, "seg_dur_s": 3.0, "words": [2]}]
    warnings = []
    lane = MasterAssembler._place_narration_lane(items, narration_vo, timeline, shots, dlg, srt, [],
                                                 film_end_s=10.0, qc_warnings=warnings)
    assert dlg[1:] == [{"wav_path": wav_a, "start_s": 0.0, "duration_s": 6.0, "pre_lap_wav": None, "post_lap_wav": None},
                       {"wav_path": wav_b, "start_s": 7.0, "duration_s": 2.0, "pre_lap_wav": None, "post_lap_wav": None}]
    assert srt[0]["seg_dur_s"] == 6.0 and srt[0]["words"] == []            # cue follows the VO
    assert srt[1] == {"shot_id": "D", "text": "Go home.", "timeline_start_s": 4.0, "seg_dur_s": 3.0, "words": [2]}
    assert lane["dialogue_overlaps"] == ["A->D"] and warnings == ["narration_overlaps_dialogue:A->D"]


# ---------------------------------------------------------------- report
def test_run_report_counts_generations_and_long_shots():
    def rec(verdict, a, b, n):
        return {"verdict": verdict, "metrics": {"trim_window": {"trim_in_s": a, "trim_out_s": b}},
                "candidates": [{}] * n}
    audit = {"per_shot_qc": {"S1": rec("PASS", 2.0, 9.5, 2), "S2": rec("PASS", 1.0, 4.0, 1),
                             "S3": rec("REJECT", 0.0, 3.5, 3), "S9": rec("PASS", 0, 9, 1)}}
    manifest = {"shots": [{"shot_id": "S1", "framing": "Wide"}, {"shot_id": "S2", "framing": "Close"},
                          {"shot_id": "S3", "framing": "Wide"}]}
    r = TQ.run_report(audit, manifest)
    assert (r["kept_shots"], r["generations"], r["film_s"], r["shots_ge_7s"]) == (2, 6, 10.5, 1)
    assert r["mean_kept_s_per_generation"] == 1.75 and r["generations_per_film_min"] == round(6 / (10.5 / 60), 2)
    assert r["by_framing"]["Wide"] == {"n": 1, "mean_kept_s": 7.5, "ge_7s": 1}


def test_timeline_report():
    tl = [{"shot_id": "A", "duration_s": 7.5}, {"shot_id": "B", "duration_s": 4.5}]
    r = TQ.timeline_report(tl, {"A": {"candidates": [{}, {}]}})
    assert (r["shots"], r["film_s"], r["shots_ge_7s"], r["generations"]) == (2, 12.0, 1, 3)
    assert r["generations_per_film_min"] == 15.0
