"""trim_by_quality_v1: whole-take hard facts, the reviewer's picked window validated (never adjusted), narration across
shots, kept-seconds report. Offline."""
import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from muse_studio.core import take_verdict as TV
from muse_studio.core import trim_quality as TQ
from muse_studio.core.film_qc_engine import FilmQCEngine as QC
from muse_studio.core.master_assembler import MasterAssembler

LINE = "I never wanted you to leave."


def _bytes(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")


# ---------------------------------------------------------------- facts
def facts(current=(2.0, 5.5), talk=False, **kw):
    base = dict(duration_s=10.0, current=current, has_dialogue=talk, hard_cuts={"cuts": []}, hard_cut_margin_s=0.25,
                motion={"avg_motion_energy": 1.0}, spatial={"settled_in_s": 0.5, "settled_out_s": 9.75},
                dialogue={"speech_start_s": 2.0, "speech_end_s": 4.0, "words": []}, stray={"checked": True, "words": []},
                freeze_spans=[], drift_spans=[], drift_cap_s=None, face_hint_s=None, has_hand_action=False)
    base.update(kw)
    return TQ.hard_facts(**base)


def ev(a, b, step=1.0):
    """Per-second reviewer evidence covering a..b."""
    out, t = [], a
    while t < b - 1e-9:
        e = min(b, t + step)
        out.append({"start_s": round(t, 3), "end_s": round(e, 3), "check": "acting", "value": "held",
                    "source": "reviewer", "result": "ok"})
        t = e
    return out


def val(f, a, b, reason="", evidence=None):
    return TQ.validate_window(f, a, b, reason=reason, evidence=ev(a, b) if evidence is None else evidence)


def test_facts_turn_measurements_into_forbidden_spans():
    f = facts(hard_cuts={"cuts": [{"t": 8.5}]}, motion={"early_transition_cut_s": 1.25, "hand_spike_time_s": 7.0},
              freeze_spans=[{"start_s": 6.0, "end_s": 6.8}], drift_spans=[{"from_s": 9.0, "to_s": 10.0, "code": "zoom"}],
              drift_cap_s=9.0, face_hint_s=9.5, has_hand_action=True,
              stray={"checked": True, "words": [{"start": 1.0, "end": 1.2}]})
    kinds = {(x["kind"], x["start_s"], x["end_s"]) for x in f["forbidden"]}
    assert {("hard_cut", 8.25, 8.75), ("early_transition", 0.0, 1.25), ("freeze", 6.0, 6.8), ("unsettled", 0.0, 0.5),
            ("unsettled", 9.75, 10.0), ("take_drift:zoom", 9.0, 10.0), ("pre_drift_cap", 9.0, 10.0),
            ("face_drift", 9.5, 10.0), ("hand_spike", 6.85, 10.0)} <= kinds
    assert f["speech_words"] == [{"start_s": 1.0, "end_s": 1.2, "kind": "stray_speech"}]
    assert f["measured"] == {"start_s": 0.0, "end_s": 10.0} and f["unmeasured"] == []


@pytest.mark.parametrize("kw, why", [
    ({"hard_cuts": None}, "hard cuts not measured"),
    ({"motion": {"error": "x"}}, "motion not measured"),
    ({"motion": {"is_frozen": True}}, "motion is_frozen"),
    ({"freeze_spans": None}, "freezes not measured"),
    ({"spatial": {}}, "grid stability not measured over the take"),
    ({"stray": {"checked": False, "words": []}}, "stray speech not checked"),
    ({"unmeasured": ["face identity not run"]}, "face identity not run"),
])
def test_a_missing_measurement_shrinks_measured_to_today(kw, why):
    f = facts(**kw)
    assert why in f["unmeasured"] and f["measured"] == {"start_s": 2.0, "end_s": 5.5}
    assert any("is not measured" in p for p in val(f, 2.0, 7.0))
    assert val(f, 2.0, 5.5) == []          # today's window stays valid


def test_dialogue_facts_hold_the_line_and_need_it_measured():
    f = facts(current=(1.75, 4.6), talk=True)
    assert f["lines"] == [{"start_s": 2.0, "end_s": 4.0}] and f["speech_words"] == []
    assert "dialogue line not measured" in facts(talk=True, dialogue={"speech_end_s": None})["unmeasured"]
    assert "dialogue words not timed" in facts(talk=True, dialogue={"speech_start_s": 2.0, "speech_end_s": 4.0})[
        "unmeasured"]


def _w(a, b):
    return {"word": "x", "start": a, "end": b}


def test_extra_speech_outside_the_line_is_forbidden_to_add():
    """Codex r2 H1: a word the ASR heard after the line (QC PASS) cannot come back through a longer window."""
    f = facts(current=(0.75, 2.78), talk=True, dialogue={"speech_start_s": 1.0, "speech_end_s": 2.18,
                                                         "words": [_w(1.0, 1.5), _w(1.6, 2.18), _w(5.0, 5.4)]})
    assert f["speech_words"] == [{"start_s": 5.0, "end_s": 5.4, "kind": "extra_speech"}]
    assert any("extra_speech" in p for p in val(f, 0.75, 6.0))
    assert val(f, 0.75, 4.3) == []


def test_repeated_line_facts_use_the_first_copy():
    """Codex r2 H2: the line is the rescued first copy; the second copy is extra speech."""
    dq = {"speech_start_s": 1.0, "speech_end_s": 4.5, "words": [_w(1.0, 1.5), _w(4.0, 4.5)]}
    f = facts(current=(0.75, 2.25), talk=True, dialogue=dq, line=(1.0, 1.5))
    assert f["lines"] == [{"start_s": 1.0, "end_s": 1.5}]
    assert val(f, 0.75, 3.0) == []
    assert any("extra_speech" in p for p in val(f, 0.75, 6.0))


def test_extra_forbidden_spans_are_recorded():
    f = facts(extra_forbidden=[{"start_s": 0.0, "end_s": 1.5, "kind": "face_identity"}])
    assert ("face_identity", 0.0, 1.5) in {(x["kind"], x["start_s"], x["end_s"]) for x in f["forbidden"]}
    assert any("face_identity" in p for p in val(f, 1.0, 5.5))


def test_parse_freezedetect():
    log = ("[freezedetect @ 0x1] lavfi.freezedetect.freeze_start: 2.5\n"
           "[freezedetect @ 0x1] lavfi.freezedetect.freeze_duration: 1\n"
           "[freezedetect @ 0x1] lavfi.freezedetect.freeze_end: 3.5\n"
           "[freezedetect @ 0x1] lavfi.freezedetect.freeze_start: 9.2\n")
    assert TQ.parse_freezedetect(log, 10.0) == [{"start_s": 2.5, "end_s": 3.5}, {"start_s": 9.2, "end_s": 10.0}]


# ---------------------------------------------------------------- validator: window edge cases
def test_longer_clean_window_is_valid():
    assert val(facts(), 0.5, 9.75) == []


@pytest.mark.parametrize("a, b, needle", [
    (2.0, 10.5, "after the take"),
    (5.0, 5.0, "0 <= start_s < end_s"),
    (2.5, 2.9, "at least 1.0 s"),             # Codex r2 H4: the assembler opens a <= 0.5 s window to the whole take
    (-1.0, 4.0, "0 <= start_s < end_s"),
    (0.0, 5.5, "unsettled"),
    (2.0, 9.9, "unsettled"),
])
def test_invalid_windows_are_rejected_not_adjusted(a, b, needle):
    problems = val(facts(), a, b, evidence=ev(max(a, 0.0), max(b, 0.0)))
    assert problems and any(needle in p for p in problems)


def test_a_forbidden_span_in_the_added_part_rejects():
    f = facts(hard_cuts={"cuts": [{"t": 8.5}]})
    assert any("hard_cut" in p for p in val(f, 2.0, 9.0))
    assert val(f, 2.0, 8.25) == []          # touching the margin edge is allowed


def test_forbidden_span_inside_todays_window_does_not_block():
    """The gates already passed today's window; only what the pick adds is checked against the facts."""
    f = facts(hard_cuts={"cuts": [{"t": 3.0}]})
    assert val(f, 2.0, 7.0) == []


def test_shorter_than_today_needs_a_reason():
    f = facts()
    assert any("shorter than today" in p for p in val(f, 2.0, 4.0))
    assert val(f, 2.0, 4.0, reason="hand morphs from 4.1 s") == []
    assert val(f, 2.0, 5.46) == []          # within tolerance


def test_stray_word_keeps_the_audio_lap_clear():
    f = facts(stray={"checked": True, "words": [{"start": 8.0, "end": 8.3}]})
    assert any("audio lap" in p for p in val(f, 2.0, 7.6))   # 0.4 s from the word: a 0.6 s lap would pick it up
    assert val(f, 2.0, 7.35) == []


def test_dialogue_line_must_stay_whole():
    f = facts(current=(1.75, 4.6), talk=True)
    assert val(f, 1.0, 6.0) == []
    assert any("whole inside" in p for p in val(f, 2.2, 6.0))
    assert any("whole inside" in p for p in val(f, 1.0, 3.9, reason="r"))


def test_dialogue_line_cut_today_can_be_made_whole():
    """Codex r1 H1: today's window may start after the first word; a pick that starts earlier makes the line whole."""
    f = facts(current=(2.15, 4.6), talk=True)
    assert val(f, 1.5, 4.6) == []
    assert any("whole inside" in p for p in val(f, 2.15, 4.6))


@pytest.mark.parametrize("evidence, needle", [
    ([], "per-second reviewer evidence"),
    (ev(2.0, 9.0, step=2.0), "per-second reviewer evidence"),                     # items longer than 1 s
    (ev(2.0, 6.0), "covered up to 6.00"),                                          # a gap at the end
    ([dict(x, source="film_qc_engine") for x in ev(2.0, 9.0)], "per-second"),      # measured items do not count
])
def test_window_needs_per_second_reviewer_evidence(evidence, needle):
    problems = val(facts(), 2.0, 9.0, evidence=evidence)
    assert any(needle in p for p in problems)


def test_no_facts_rejects():
    assert "no trim facts" in TQ.validate_window(None, 1, 2)[0]
    assert "no trim facts" in TQ.validate_window({"version": "trim_by_quality/0"}, 1, 2)[0]


# ---------------------------------------------------------------- apply at assemble
def _report(f, a=2.0, b=5.5, cap=None):
    tw = {"trim_in_s": a, "trim_out_s": b, "trimmed_duration_s": b - a}
    if cap is not None:
        tw["drift_cap_s"] = cap
    return {"verdict": "PASS", "metrics": {"trim_window": tw, TQ.FACTS_KEY: f}}


def _verdict(a, b, reason=""):
    return {"evidence": ev(a, b), TQ.VERDICT_KEY: TQ.window_record(facts(), a, b, reason)}


def test_apply_windows_sets_the_picked_window():
    reports = {"S1": _report(facts()), "S2": _report(facts())}
    statuses = {"S1": {"status": "PASS"}, "S2": {"status": "PASS"}}
    before = json.loads(_bytes(reports))
    out, held = TQ.apply_windows(reports, statuses, {"S1": _verdict(0.5, 9.75), "S2": {}}, TV.OK_STATUSES)
    assert held == {}
    tw = out["S1"]["metrics"]["trim_window"]
    assert (tw["trim_in_s"], tw["trim_out_s"], tw["picked_by"]) == (0.5, 9.75, "take_verdict")
    assert out["S2"] == reports["S2"] and json.loads(_bytes(reports)) == before   # input unchanged


@pytest.mark.parametrize("reports, statuses, needle", [
    ({"S1": _report(facts(hard_cuts={"cuts": [{"t": 8.5}]}))}, {"S1": {"status": "PASS"}}, "hard_cut"),
    ({"S1": _report(facts(), cap=7.0)}, {"S1": {"status": "PASS"}}, "drift cap"),
    ({"S1": _report(facts())}, {"S1": {"status": "FLAGGED_KEPT", "kept_span": [2.0, 8.0]}}, "kept span"),
    ({"S1": {"verdict": "PASS", "metrics": {"trim_window": {"trim_in_s": 2.0, "trim_out_s": 5.5}}}},
     {"S1": {"status": "PASS"}}, "no trim facts"),
])
def test_apply_windows_holds_an_invalid_pick(reports, statuses, needle):
    out, held = TQ.apply_windows(reports, statuses, {"S1": _verdict(0.5, 9.0)}, TV.OK_STATUSES)
    assert needle in held["S1"] and out["S1"] == reports["S1"]


def test_apply_windows_cap_comes_from_the_measured_records():
    """Codex r2 M5: the take-review cap (today's end on a clean take) does not block a pick; a measured cap does."""
    reports = {"S1": _report(facts(), cap=5.5)}
    out, held = TQ.apply_windows(reports, {"S1": {"status": "PASS"}}, {"S1": _verdict(0.5, 9.0)}, TV.OK_STATUSES,
                                 cap_reports={"S1": _report(facts())})
    assert held == {} and "drift_cap_s" not in out["S1"]["metrics"]["trim_window"]
    out, held = TQ.apply_windows(reports, {"S1": {"status": "PASS"}}, {"S1": _verdict(0.5, 9.0)}, TV.OK_STATUSES,
                                 cap_reports={"S1": _report(facts(), cap=7.0)})
    assert "drift cap 7.00" in held["S1"]


def test_apply_windows_skips_blocked_statuses():
    reports = {"S1": _report(facts())}
    out, held = TQ.apply_windows(reports, {"S1": {"status": "FAIL"}}, {"S1": _verdict(0.5, 9.0)}, TV.OK_STATUSES)
    assert held == {} and out == reports


def test_capped_reports_follows_the_picked_end():
    out, _ = TQ.apply_windows({"S1": _report(facts())}, {"S1": {"status": "PASS"}}, {"S1": _verdict(0.5, 9.0)},
                              TV.OK_STATUSES)
    capped = TV.capped_reports(out, {})
    assert capped["S1"]["metrics"]["trim_window"]["drift_cap_s"] == 9.0


def test_take_verdict_stores_the_window(tmp_path):
    clip = tmp_path / "S1.mp4"
    clip.write_bytes(b"x")
    manifest = {"shots": [{"shot_id": "S1"}]}
    reports = {"S1": _report(facts())}
    win = TQ.window_record(facts(), 0.5, 9.0)
    rec = TV.record(tmp_path, manifest, {"S1": clip}, reports, "S1", "PASS", "agent:tech-lead", ev(0.5, 9.0),
                    trim_window=win)
    assert rec["trim_window"] == win
    saved = json.loads(TV.verdict_path(tmp_path, "S1").read_text(encoding="utf-8"))
    assert saved["trim_window"] == win
    assert TV.check(tmp_path, manifest, {"S1": clip}, reports)["S1"]["status"] == "PASS"


def test_flagged_kept_span_binds_to_the_picked_window(tmp_path):
    """Codex r2 M6: FLAGGED with a kept span smaller than today's window is valid when the pick sits inside it."""
    clip = tmp_path / "S1.mp4"
    clip.write_bytes(b"x")
    manifest = {"shots": [{"shot_id": "S1"}]}
    reports = {"S1": _report(facts())}
    own = ev(2.5, 4.5)
    TV.record(tmp_path, manifest, {"S1": clip}, reports, "S1", "FLAGGED", "agent:tech-lead", own, kept_span=(2.5, 4.5),
              trim_window=TQ.window_record(facts(), 2.5, 4.5, "hand morphs at 4.6 s"))
    row = TV.check(tmp_path, manifest, {"S1": clip}, reports)["S1"]
    assert row["status"] == "FLAGGED_KEPT"
    out, held = TQ.apply_windows(reports, {"S1": row}, {"S1": TV._read(TV.verdict_path(tmp_path, "S1"))},
                                 TV.OK_STATUSES)
    assert held == {} and out["S1"]["metrics"]["trim_window"]["trim_out_s"] == 4.5
    TV.record(tmp_path, manifest, {"S1": clip}, reports, "S1", "FLAGGED", "agent:tech-lead", own, kept_span=(2.5, 4.5))
    assert TV.check(tmp_path, manifest, {"S1": clip}, reports)["S1"]["status"] == "FLAGGED_NO_SPAN"   # unchanged


def test_cli_wiring():
    from muse_studio import cli
    assert TQ.enabled({"world_rules": {TQ.FLAG: True}}) is True
    for bible in ({"world_rules": {TQ.FLAG: "true"}}, {"world_rules": {TQ.FLAG: 1}}, {"world_rules": {}}, {}, None):
        assert TQ.enabled(bible) is False
    src = Path(cli.__file__).read_text(encoding="utf-8")
    assert "qc_shot = {**qc_shot, _trim_quality.SHOT_KEY: _trim_quality.VERSION}" in src
    assert src.index("_trim_quality.apply_windows(") < src.index("qc_reports = _take_verdict.capped_reports(")
    assert "cap_reports=tq_cap_reports" in src
    assert src.index("tq_cap_reports = qc_reports") < src.index("qc_reports = _take_review.capped_reports(")
    assert "TRIM_WINDOW_REJECTED" in src and "--window-start" in src and "set_defaults(func=cmd_trim_facts)" in src


# ---------------------------------------------------------------- engine
@pytest.fixture
def media_stub(monkeypatch):
    state = {"cuts": [8.5], "spatial": {"settled_in_s": 2.0, "settled_out_s": 9.75}, "words": [], "freeze": [],
             "motion": {}}
    monkeypatch.setattr(QC, "probe_clip", staticmethod(lambda *a: (
        {"duration": 10.0, "size_bytes": 500000, "width": 1920, "height": 1080}, None)))
    monkeypatch.setattr(QC, "verify_full_decode", staticmethod(lambda *a: (True, "")))
    monkeypatch.setattr(QC, "analyze_temporal_motion_and_freeze", staticmethod(lambda *a, **k: dict(state["motion"])))
    for method in ("analyze_optical_flow", "analyze_actor_visual_consistency"):
        monkeypatch.setattr(QC, method, staticmethod(lambda *a, **k: {}))
    monkeypatch.setattr(QC, "analyze_audio_signal_and_lipsync", staticmethod(lambda *a, **k: {"rms_dbfs": -20.0}))
    monkeypatch.setattr(QC, "verify_native_dialogue", classmethod(lambda cls, p, e: {
        "passed": True, "wer": 0.0, "words": [], "pauses": [], "speech_start_s": 2.0, "speech_end_s": 4.0}))
    monkeypatch.setattr(QC, "detect_hard_cuts", staticmethod(lambda *a, **k: {"cuts": [{"t": t} for t in state["cuts"]]}))
    monkeypatch.setattr(QC, "analyze_spatial_continuity", staticmethod(lambda *a, **k: dict(state["spatial"])))
    monkeypatch.setattr(QC, "detect_stray_speech", staticmethod(lambda *a, **k: {
        "checked": True, "confident_words": 0,
        "words": [{"word": "hm", "start": a, "end": b, "probability": 0.3} for a, b in state["words"]]}))
    monkeypatch.setattr(QC, "detect_freeze_spans", staticmethod(lambda *a, **k: state["freeze"]))
    return state


SILENT = {"shot_id": "S1", "audio_mode": "SILENT_ACTION", "duration_s": 10.0, "target_trim_duration_s": 3.5}
TALK = {"shot_id": "S2", "dialogue": LINE, "audio_mode": "NATIVE_DIALOGUE", "duration_s": 10.0}


def _run(spec, on, **extra):
    shot = {**spec, **extra}
    if on:
        shot[TQ.SHOT_KEY] = TQ.VERSION
    return QC.evaluate_generated_clip(Path("offline.mp4"), shot, min_duration_s=2.5)


def test_engine_on_records_facts_and_never_moves_the_window(media_stub):
    media_stub["motion"] = {"avg_motion_energy": 1.0}
    for spec in (SILENT, TALK):
        off, on = _run(spec, False), _run(spec, True)
        f = on["metrics"].pop(TQ.FACTS_KEY)
        assert json.loads(_bytes(off)) == json.loads(_bytes(on))           # window, verdict, warnings, score unchanged
        assert f["version"] == TQ.VERSION and f["unmeasured"] == []
        assert ("hard_cut", 8.4, 8.6) in {(x["kind"], x["start_s"], x["end_s"]) for x in f["forbidden"]}
    assert f["lines"] == [{"start_s": 2.0, "end_s": 4.0}]


def test_engine_silent_pick_validates_against_recorded_facts(media_stub):
    media_stub["motion"] = {"avg_motion_energy": 1.0}
    media_stub["words"] = [(7.5, 7.7)]
    f = _run(SILENT, True)["metrics"][TQ.FACTS_KEY]
    assert f["current"] == {"start_s": 2.0, "end_s": 5.5}
    assert val(f, 2.0, 6.85) == []
    assert any("audio lap" in p for p in val(f, 2.0, 7.0))
    assert any("hard_cut" in p for p in val(f, 2.0, 9.0))


def test_engine_unmeasured_freeze_shrinks_to_today(media_stub):
    media_stub["freeze"] = None
    f = _run(SILENT, True)["metrics"][TQ.FACTS_KEY]
    assert "freezes not measured" in f["unmeasured"] and f["measured"] == f["current"]


def test_engine_repeated_line_records_the_first_copy(media_stub, monkeypatch):
    monkeypatch.setattr(QC, "verify_native_dialogue", classmethod(lambda cls, p, e: {
        "passed": True, "wer": 0.0, "pauses": [], "speech_start_s": 1.0, "speech_end_s": 4.5,
        "words": [_w(1.0, 1.5), _w(4.0, 4.5)]}))
    monkeypatch.setattr(QC, "find_repeated_copy", classmethod(lambda cls, w, e: {
        "n": 1, "first_end_s": 1.5, "second_start_s": 4.0, "covers_line": 1.0}))
    f = _run(TALK, True)["metrics"][TQ.FACTS_KEY]
    assert f["lines"] == [{"start_s": 1.0, "end_s": 1.5}]
    assert {"start_s": 4.0, "end_s": 4.5, "kind": "extra_speech"} in f["speech_words"]


def _face(monkeypatch, status, rejudge=None):
    from studio_face import face_identity as FI
    monkeypatch.setattr(FI, "run_gate", lambda *a, **k: dict(status))
    if rejudge is not None:
        monkeypatch.setattr(FI, "rejudge", rejudge)


def test_engine_face_not_run_is_unmeasured(media_stub, monkeypatch):
    """Codex r2 M7: a NOT_RUN face gate (models missing, no characters) shrinks measured to today."""
    media_stub["motion"] = {"avg_motion_energy": 1.0}
    _face(monkeypatch, {"status": "NOT_RUN", "reason": "MODELS_MISSING"})
    f = _run(SILENT, True, face_gate={"characters": ["A"]})["metrics"][TQ.FACTS_KEY]
    assert "face identity not run" in f["unmeasured"] and f["measured"] == f["current"]


def _drift_before(limit):
    def rejudge(result, *, needed_s, from_s=None):
        return {"status": "REJECT" if from_s is not None and from_s < limit else "PASS"}
    return rejudge


def test_face_span_forbids_a_measured_drift_before_today(monkeypatch):
    """Codex r2 H3: the face track drifts in 0.5-1.5 s; extending the window over it is forbidden."""
    from studio_face import face_identity as FI
    monkeypatch.setattr(FI, "rejudge", _drift_before(1.5))
    spans, why = QC._face_span_facts({"characters": {"A": {}}}, "PASS", (1.75, 4.6), 10.0)
    assert why == "" and spans == [{"start_s": 0.0, "end_s": 1.5, "kind": "face_identity"}]
    f = facts(current=(1.75, 4.6), extra_forbidden=spans)
    assert any("face_identity" in p for p in val(f, 0.5, 9.0))
    assert val(f, 1.5, 9.0) == []


def test_face_span_hint_and_combined_window(monkeypatch):
    from studio_face import face_identity as FI
    monkeypatch.setattr(FI, "rejudge", lambda r, *, needed_s, from_s=None: {
        "status": "PASS", "suggested_trim_out_s": 7.0 if needed_s > 7.0 else None})
    spans, why = QC._face_span_facts({"characters": {"A": {}}}, "PASS", (2.0, 5.5), 10.0)
    assert why == "" and spans == [{"start_s": 7.0, "end_s": 10.0, "kind": "face_identity"}]
    monkeypatch.setattr(FI, "rejudge", lambda r, *, needed_s, from_s=None: {
        "status": "REJECT" if (from_s < 2.0 and needed_s > 5.5) else "PASS"})
    spans, why = QC._face_span_facts({"characters": {"A": {}}}, "PASS", (2.0, 5.5), 10.0)
    assert spans == [] and "changes the verdict" in why


def test_engine_face_scan_runs_on_the_raw_result(media_stub, monkeypatch):
    media_stub["motion"] = {"avg_motion_energy": 1.0}
    _face(monkeypatch, {"status": "PASS", "characters": {"A": {"samples": []}}}, _drift_before(1.0))
    f = _run(SILENT, True, face_gate={"characters": ["A"]})["metrics"][TQ.FACTS_KEY]
    assert f["unmeasured"] == []
    assert ("face_identity", 0.0, 1.0) in {(x["kind"], x["start_s"], x["end_s"]) for x in f["forbidden"]}


def test_take_drift_not_passed_is_unmeasured(media_stub, monkeypatch):
    from studio_face import take_drift as TD
    monkeypatch.setattr(TD, "drift_spans", lambda *a, **k: [])
    metrics = {"trim_window": {"trim_in_s": 2.0, "trim_out_s": 5.5}, "hard_cuts": {"cuts": []},
               "stray_speech_qc": {"checked": True, "words": []}, "take_drift": {"status": "NOT_JUDGED"}}
    QC._trim_facts(Path("offline.mp4"), {"take_drift_gate": {"on": True}}, metrics, duration=10.0, has_dialogue=False,
                   is_walking_shot=False, motion_res={"avg_motion_energy": 1.0},
                   spatial_res={"settled_in_s": 0.5, "settled_out_s": 9.75}, has_hand_action=False,
                   drift_samples=[1], drift_kf=None, drift_exc=None)
    assert "take drift unchecked" in metrics[TQ.FACTS_KEY]["unmeasured"]


def test_flag_off_never_calls_the_fact_writer(media_stub, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("trim facts ran with the flag OFF")
    monkeypatch.setattr(QC, "_trim_facts", classmethod(boom))
    for spec in (SILENT, TALK):
        assert TQ.FACTS_KEY not in _run(spec, False)["metrics"]


def test_flag_off_golden(media_stub):
    """OFF output frozen on base 3c362330 (engine without this change) with the same stubs."""
    out = {"silent": _run(SILENT, False), "talk": _run(TALK, False),
           "tail": _run(TALK, False, reaction_tail_s=QC.REACTION_TAIL_S)}
    assert hashlib.sha256(_bytes(out)).hexdigest() == GOLDEN_OFF


GOLDEN_OFF = "03a86b156c81a4d1ae54fe89a1e09abbee05b22c3f46ee5e9b49719c417bdbe0"


# ---------------------------------------------------------------- contact sheet
@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not on PATH")
def test_contact_sheet_is_one_grid_within_1280px(tmp_path):
    clip = tmp_path / "c.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=640x360:rate=24:duration=4",
                    "-pix_fmt", "yuv420p", str(clip)], check=True)
    f = facts(current=(1.0, 3.0), hard_cuts={"cuts": [{"t": 3.5}]})
    f["duration_s"] = 4.0
    info = TQ.write_sheet(clip, tmp_path / "sheet.jpg", f)
    assert info["width"] <= 1280 and info["frames"] in (8, 9) and (tmp_path / "sheet.jpg").stat().st_size > 0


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
