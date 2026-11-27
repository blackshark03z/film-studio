"""``world_rules.take_verdict_v1``: every kept take needs a recorded, evidence-backed verdict file for THIS clip before the
master. Tmp dirs, byte-blob clips, a stubbed assembler; no models, no network."""
from __future__ import annotations

import json
import ast
import subprocess
from pathlib import Path

import pytest

from muse_studio import cli as CLI
from muse_studio.core import take_verdict as TV

MANIFEST = {"shots": [{"shot_id": "S1"}, {"shot_id": "S2"}]}


def _qc(trim=(0.0, 4.0), **metrics):
    base = {"trim_window": {"trim_in_s": trim[0], "trim_out_s": trim[1]},
            "motion": {"max_luma_jump": 12.0, "has_flicker": False},
            "dialogue_qc": {"passed": True, "transcript": "we sell at dawn", "expected": "We sell at dawn.", "wer": 0.0,
                            "speech_start_s": 0.4, "speech_end_s": 2.1, "has_long_pause": False},
            "take_drift": {"status": "PASS", "version": "x", "window": [0.0, 4.0], "spans": []}}
    base.update(metrics)
    return {"verdict": "PASS", "defects_count": 0, "metrics": base}


def _world(tmp_path: Path, flag: bool = True, reports=None):
    proj = tmp_path / "film"
    clips = {}
    for sid in ("S1", "S2"):
        clip = proj / "verified_clips" / f"{sid}.mp4"
        clip.parent.mkdir(parents=True, exist_ok=True)
        clip.write_bytes(sid.encode() * 100)
        clips[sid] = clip
    reports = reports if reports is not None else {"S1": _qc(), "S2": _qc()}
    (proj / "shots_manifest.json").write_text(json.dumps(MANIFEST), encoding="utf-8")
    bible = {"world_rules": {TV.FLAG: True}} if flag else {}
    (proj / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    (proj / "qc_audit_report.json").write_text(
        json.dumps({"passed_clips": {k: str(v) for k, v in clips.items()}, "per_shot_qc": reports}), encoding="utf-8")
    return proj, clips, reports


def _status(proj, clips, reports, sid="S1"):
    return TV.check(proj, MANIFEST, clips, reports)[sid]["status"]


def _rec(proj, clips, reports, sid="S1", verdict="PASS", **kw):
    return TV.record(proj, MANIFEST, clips, reports, sid, verdict, kw.pop("reviewer", "agent:claude"), **kw)


# ---- evidence ------------------------------------------------------------------------------------------------------
def test_flag_is_json_true_only():
    assert TV.enabled({"world_rules": {TV.FLAG: True}}) is True
    for off in (None, {}, {"world_rules": {}}, {"world_rules": {TV.FLAG: "true"}}, {"world_rules": {TV.FLAG: 1}}):
        assert TV.enabled(off) is False


def test_qc_evidence_is_timecoded_with_check_value_and_source():
    items = {x["check"]: x for x in TV.evidence_from_qc(_qc())}
    assert set(items) == {"qc_verdict", "flicker", "dialogue_stt_vs_script", "take_drift"}
    stt = items["dialogue_stt_vs_script"]
    assert (stt["start_s"], stt["end_s"], stt["source"], stt["result"]) == (0.4, 2.1, "faster_whisper", "ok")
    assert stt["value"]["stt_words"] == "we sell at dawn" and stt["value"]["script_line"] == "We sell at dawn."
    assert (items["flicker"]["start_s"], items["flicker"]["end_s"]) == (0.0, 4.0)    # the span the master cuts
    assert all(TV._item_problem(x) == "" for x in items.values())
    assert TV.evidence_from_qc(None) == []


def test_drift_span_inside_the_cut_fails_and_one_after_it_does_not():
    drift = {"status": "PASS", "spans": [{"code": "SIZE_DRIFT", "from_s": 3.0, "to_s": 4.0, "steps": 1.5},
                                         {"code": "LIGHT_DRIFT", "from_s": 5.0, "to_s": 6.0}]}
    got = {x["check"]: x for x in TV.evidence_from_qc(_qc(take_drift=drift))}
    assert got["SIZE_DRIFT"]["result"] == "fail" and (got["SIZE_DRIFT"]["start_s"], got["SIZE_DRIFT"]["end_s"]) == (3.0, 4.0)
    assert got["LIGHT_DRIFT"]["result"] == "ok"
    assert TV.measured_result(got.values()) == "fail"


def test_stt_mismatch_and_unchecked_drift_are_measured_as_fail_and_flag():
    items = TV.evidence_from_qc(_qc(dialogue_qc={"passed": False, "transcript": "x", "expected": "y", "wer": 0.9}))
    assert {x["check"]: x["result"] for x in items}["dialogue_stt_vs_script"] == "fail"
    items = TV.evidence_from_qc(_qc(take_drift={"status": "PASS", "unchecked": "reference lost"}))
    assert TV.measured_result(items) == "flag"


# ---- the gate states -----------------------------------------------------------------------------------------------
def test_missing_verdict_holds(tmp_path):
    proj, clips, reports = _world(tmp_path)
    assert _status(proj, clips, reports) == "MISSING"
    assert TV.blocking(TV.check(proj, MANIFEST, clips, reports)) == ["S1", "S2"]


def test_pass_verdict_carries_hash_take_id_and_evidence(tmp_path):
    proj, clips, reports = _world(tmp_path)
    rec = _rec(proj, clips, reports)
    assert rec["media_sha256"] == TV._sha(clips["S1"]) and rec["take_id"] == "S1.mp4"
    assert rec["cut_span"] == {"start_s": 0.0, "end_s": 4.0} and len(rec["evidence"]) == 4
    assert json.loads(TV.verdict_path(proj, "S1").read_text(encoding="utf-8")) == rec
    assert _status(proj, clips, reports) == "PASS" and _status(proj, clips, reports, "S2") == "MISSING"


def test_stale_hash_holds(tmp_path):
    proj, clips, reports = _world(tmp_path)
    _rec(proj, clips, reports)
    clips["S1"].write_bytes(b"a new take")                       # the clip was regenerated after the review
    assert _status(proj, clips, reports) == "STALE"
    _rec(proj, clips, reports)                                    # a fresh review settles it
    assert _status(proj, clips, reports) == "PASS"


def test_verdict_for_another_take_with_the_same_clip_name_is_stale(tmp_path):
    proj, clips, reports = _world(tmp_path)
    _rec(proj, clips, reports)
    path = TV.verdict_path(proj, "S1")
    data = json.loads(path.read_text(encoding="utf-8"))
    data["media_sha256"] = "0" * 64
    path.write_text(json.dumps(data), encoding="utf-8")
    assert _status(proj, clips, reports) == "STALE"


def test_a_changed_cut_span_is_stale(tmp_path):
    proj, clips, reports = _world(tmp_path)
    _rec(proj, clips, reports)
    assert _status(proj, clips, {**reports, "S1": _qc(trim=(0.0, 3.0))}) == "STALE"


def test_fail_verdict_holds(tmp_path):
    proj, clips, reports = _world(tmp_path)
    rec = _rec(proj, clips, reports, verdict="FAIL")
    assert rec["verdict"] == "FAIL"
    st = TV.check(proj, MANIFEST, clips, reports)["S1"]
    assert st["status"] == "FAIL" and "retake" in st["why"]
    assert "S1" in TV.blocking({"S1": st})


def test_flagged_without_a_kept_span_holds_and_with_one_is_kept(tmp_path):
    proj, clips, reports = _world(tmp_path, reports={"S1": _qc(take_drift={"status": "PASS", "unchecked": "lost"}),
                                                     "S2": _qc()})
    with pytest.raises(ValueError, match="kept span"):
        _rec(proj, clips, reports, verdict="FLAGGED")             # record refuses it...
    rec = _rec(proj, clips, reports, verdict="FLAGGED", kept_span=(0.0, 4.0))
    assert rec["kept_span"] == {"start_s": 0.0, "end_s": 4.0}
    assert _status(proj, clips, reports) == "FLAGGED_KEPT"
    path = TV.verdict_path(proj, "S1")                            # ...and a hand-edited file without one holds
    data = json.loads(path.read_text(encoding="utf-8"))
    del data["kept_span"]
    path.write_text(json.dumps(data), encoding="utf-8")
    assert _status(proj, clips, reports) == "FLAGGED_NO_SPAN"


def test_flagged_kept_span_must_cover_the_cut(tmp_path):
    proj, clips, reports = _world(tmp_path, reports={"S1": _qc(take_drift={"status": "PASS", "unchecked": "lost"}),
                                                     "S2": _qc()})
    _rec(proj, clips, reports, verdict="FLAGGED", kept_span=(0.0, 2.5))        # the master cuts 0-4 s
    st = TV.check(proj, MANIFEST, clips, reports)["S1"]
    assert st["status"] == "FLAGGED_NO_SPAN" and "outside" in st["why"]
    no_window = {**reports, "S1": {**reports["S1"], "metrics": {k: v for k, v in reports["S1"]["metrics"].items()
                                                                if k != "trim_window"}}}
    assert _status(proj, clips, no_window) == "STALE"                          # the cut is unknown: nothing can be bound


def test_flagged_take_is_capped_to_its_kept_span_for_the_master(tmp_path):
    proj, clips, reports = _world(tmp_path, reports={"S1": _qc(take_drift={"status": "PASS", "unchecked": "lost"}),
                                                     "S2": _qc()})
    _rec(proj, clips, reports, verdict="FLAGGED", kept_span=(0.0, 4.0))
    statuses = TV.check(proj, MANIFEST, clips, reports)
    out = TV.capped_reports(reports, TV.kept_flagged(statuses))
    assert out["S1"]["metrics"]["trim_window"]["drift_cap_s"] == 4.0
    assert out["S2"]["metrics"]["trim_window"]["drift_cap_s"] == 4.0
    assert "drift_cap_s" not in reports["S1"]["metrics"]["trim_window"]


def test_malformed_or_unreadable_verdict_file_holds_and_is_never_overwritten(tmp_path):
    proj, clips, reports = _world(tmp_path)
    _rec(proj, clips, reports)
    path = TV.verdict_path(proj, "S1")
    good = json.loads(path.read_text(encoding="utf-8"))
    for edit in (dict(evidence=[]), dict(reviewer=" "), dict(verdict="MAYBE"), dict(evidence=["x"]),
                 dict(evidence=[{**good["evidence"][0], "start_s": 3.0, "end_s": 1.0}]),
                 dict(evidence=[{**good["evidence"][0], "source": ""}]),
                 dict(evidence=[{**good["evidence"][0], "result": "great"}])):
        path.write_text(json.dumps({**good, **edit}), encoding="utf-8")
        assert _status(proj, clips, reports) == "INVALID", edit
    path.write_text("{not json", encoding="utf-8")
    assert _status(proj, clips, reports) == "INVALID"
    with pytest.raises(ValueError):
        _rec(proj, clips, reports)
    assert path.read_text(encoding="utf-8") == "{not json"


def test_a_hand_edited_verdict_cannot_soften_what_the_qc_measured(tmp_path):
    bad = _qc(dialogue_qc={"passed": False, "transcript": "x", "expected": "y", "wer": 0.9})
    proj, clips, reports = _world(tmp_path, reports={"S1": bad, "S2": _qc()})
    _rec(proj, clips, reports, verdict="FAIL")
    path = TV.verdict_path(proj, "S1")
    data = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**data, "verdict": "PASS"}), encoding="utf-8")
    st = TV.check(proj, MANIFEST, clips, reports)["S1"]
    assert st["status"] == "INVALID" and "failing" in st["why"]
    path.write_text(json.dumps({**data, "verdict": "FLAGGED", "kept_span": {"start_s": 0.0, "end_s": 4.0}}), encoding="utf-8")
    assert _status(proj, clips, reports) == "INVALID"


def test_odd_evidence_and_odd_qc_records_hold_or_refuse_without_crashing(tmp_path):
    proj, clips, reports = _world(tmp_path)
    _rec(proj, clips, reports)
    path = TV.verdict_path(proj, "S1")
    good = json.loads(path.read_text(encoding="utf-8"))
    ev0 = good["evidence"][0]
    for bad in ({**ev0, "check": True}, {**ev0, "source": ["Gemini"]}, {**ev0, "source": "gemini"},
                {**ev0, "value": float("nan")}, {**ev0, "start_s": 10 ** 400}):
        path.write_text(json.dumps({**good, "evidence": [bad]}), encoding="utf-8")
        assert _status(proj, clips, reports) == "INVALID", bad
    weird = _qc(take_drift={"status": "PASS", "spans": 1})
    assert TV.measured_result(TV.evidence_from_qc(weird)) == "ok"
    assert [x["check"] for x in TV.evidence_from_qc(_qc(motion={"has_flicker": True, "hand_spike_time_s": 6.0}))
            if x["check"] == "flicker"] == ["flicker"]


def test_flicker_is_timecoded_with_the_cut_span_not_an_unrelated_spike():
    item = [x for x in TV.evidence_from_qc(_qc(motion={"has_flicker": True, "max_luma_jump": 80.0,
                                                       "hand_spike_time_s": 6.0})) if x["check"] == "flicker"][0]
    assert (item["start_s"], item["end_s"], item["result"]) == (0.0, 4.0, "fail")


def test_the_flagged_cap_survives_the_verdict_file_going_unreadable_after_the_check(tmp_path):
    proj, clips, reports = _world(tmp_path, reports={"S1": _qc(take_drift={"status": "PASS", "unchecked": "lost"}),
                                                     "S2": _qc()})
    _rec(proj, clips, reports, verdict="FLAGGED", kept_span=(0.0, 4.0))
    statuses = TV.check(proj, MANIFEST, clips, reports)
    TV.verdict_path(proj, "S1").write_text("{trunc", encoding="utf-8")
    assert TV.kept_flagged(statuses) == {"S1": (0.0, 4.0)}


def test_unreadable_clip_is_invalid_not_a_crash(tmp_path, monkeypatch):
    proj, clips, reports = _world(tmp_path)
    _rec(proj, clips, reports)

    def locked(path):
        raise PermissionError("locked")
    monkeypatch.setattr(TV, "_sha", locked)
    assert _status(proj, clips, reports) == "INVALID"
    with pytest.raises(ValueError):
        _rec(proj, clips, reports)


# ---- recording rules -----------------------------------------------------------------------------------------------
def test_record_refuses_bad_input(tmp_path):
    proj, clips, reports = _world(tmp_path)
    for kw in (dict(verdict="GOOD"), dict(reviewer=""), dict(reviewer="agent claude"), dict(sid="S9")):
        with pytest.raises(ValueError):
            _rec(proj, clips, reports, **kw)
    with pytest.raises(ValueError, match="no evidence"):
        _rec(proj, clips, {}, "S1")                             # no QC record and no reviewer evidence
    assert _status(proj, clips, reports) == "MISSING"


def test_a_measured_fail_can_only_be_recorded_as_fail(tmp_path):
    bad = _qc(dialogue_qc={"passed": False, "transcript": "x", "expected": "y", "wer": 0.9})
    proj, clips, reports = _world(tmp_path, reports={"S1": bad, "S2": _qc()})
    for verdict in ("PASS", "FLAGGED"):
        with pytest.raises(ValueError, match="failing"):
            _rec(proj, clips, reports, verdict=verdict, kept_span=(0.0, 4.0))
    assert _rec(proj, clips, reports, verdict="FAIL")["verdict"] == "FAIL"


def test_a_measured_flag_needs_a_reviewer_item_to_pass(tmp_path):
    flagged = _qc(take_drift={"status": "PASS", "unchecked": "reference lost"})
    proj, clips, reports = _world(tmp_path, reports={"S1": flagged, "S2": _qc()})
    with pytest.raises(ValueError, match="flagged"):
        _rec(proj, clips, reports)
    own = TV.parse_evidence("0.0-4.0|take_drift|framing stays a medium close-up|ok")
    rec = _rec(proj, clips, reports, reviewer_evidence=[own])
    assert rec["evidence"][-1]["source"] == "reviewer" and _status(proj, clips, reports) == "PASS"


@pytest.mark.parametrize("review,clears", [
    (["100-101|unrelated|different event|ok"], False),
    (["0-4|unrelated|same time but different check|ok"], False),
    (["100-101|dialogue_stt_vs_script|different time|ok", "0-4|take_drift|checked|ok"], False),
    (["0.5-2|dialogue_stt_vs_script|partial speech|ok", "0-4|take_drift|checked|ok"], False),
    (["0-4|dialogue_stt_vs_script|checked|ok"], False),
    (["0-4|dialogue_stt_vs_script|checked|ok", "0-4|take_drift|checked|ok"], True),
])
def test_pass_requires_matching_review_for_every_flag_and_its_timecode(tmp_path, review, clears):
    qc = _qc(take_drift={"status": "PASS", "unchecked": "reference lost"})
    qc["metrics"]["dialogue_qc"]["has_long_pause"] = True
    proj, clips, reports = _world(tmp_path, reports={"S1": qc, "S2": _qc()})
    own = [TV.parse_evidence(text) for text in review]
    if clears:
        _rec(proj, clips, reports, reviewer_evidence=own)
        assert _status(proj, clips, reports) == "PASS"
    else:
        with pytest.raises(ValueError, match="flagged"):
            _rec(proj, clips, reports, reviewer_evidence=own)
        assert not TV.verdict_path(proj, "S1").exists()
        # Read-time validation must reject the same bypass in a hand-edited file.
        _rec(proj, clips, reports, verdict="FLAGGED", kept_span=(0.0, 4.0))
        path = TV.verdict_path(proj, "S1")
        data = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps({**data, "verdict": "PASS", "evidence": data["evidence"] + own}), encoding="utf-8")
        assert _status(proj, clips, reports) == "INVALID"
        # Stored flags still count when a later QC run is clean.
        assert _status(proj, clips, {"S1": _qc(), "S2": _qc()}) == "INVALID"


def test_reviewer_evidence_parsing():
    assert TV.parse_evidence("1.2-3.4|lip|mouth matches|flag") == {
        "start_s": 1.2, "end_s": 3.4, "check": "lip", "value": "mouth matches", "source": "reviewer", "result": "flag"}
    for bad in ("1-2|x|y", "a-b|x|y|ok", "1|x|y|ok"):
        with pytest.raises(ValueError):
            TV.parse_evidence(bad)


def test_take_without_qc_record_passes_on_reviewer_evidence_alone(tmp_path):
    proj, clips, _ = _world(tmp_path)
    own = TV.parse_evidence("0.0-3.0|watched|hand-placed take reads clean|ok")
    rec = _rec(proj, clips, {}, reviewer_evidence=[own])
    assert rec["cut_span"] == {"start_s": 0.0, "end_s": None}
    assert _status(proj, clips, {}) == "PASS"


# ---- the master gate and the CLI -----------------------------------------------------------------------------------
class _Args:
    def __init__(self, project_dir, **kw):
        self.project_dir = str(project_dir)
        self.output = None
        self.bgm = self.room_tone = None
        self.capcut_draft = False
        self.color_mood = "cinematic_neutral"
        self.__dict__.update(kw)


def _stub_assembler(monkeypatch):
    monkeypatch.setattr(CLI, "stale_audit_shots", lambda *a, **k: {})
    monkeypatch.setattr(CLI, "sync_project_to_web_ui", lambda *a, **k: None)
    calls = []
    monkeypatch.setattr(CLI.MasterAssembler, "assemble_project",
                        staticmethod(lambda **kw: calls.append(kw) or {"ok": True}))
    return calls


def test_assemble_refuses_missing_stale_and_fail_and_runs_when_all_pass(tmp_path, monkeypatch, capsys):
    proj, clips, reports = _world(tmp_path)
    calls = _stub_assembler(monkeypatch)
    assert CLI._assemble(_Args(proj, allow_missing=True)) == 1 and calls == []       # --allow-missing is no bypass
    out = json.loads(capsys.readouterr().out)
    assert out["error"] == "TAKE_VERDICT_MISSING" and {k: v["status"] for k, v in out["shots"].items()} == {
        "S1": "MISSING", "S2": "MISSING"}
    _rec(proj, clips, reports, "S1")
    _rec(proj, clips, reports, "S2", verdict="FAIL")
    assert CLI._assemble(_Args(proj)) == 1 and calls == []
    assert {k: v["status"] for k, v in json.loads(capsys.readouterr().out)["shots"].items()} == {"S2": "FAIL"}
    _rec(proj, clips, reports, "S2")
    clips["S1"].write_bytes(b"regenerated")
    assert CLI._assemble(_Args(proj)) == 1 and calls == []
    assert {k: v["status"] for k, v in json.loads(capsys.readouterr().out)["shots"].items()} == {"S1": "STALE"}
    _rec(proj, clips, reports, "S1")
    assert CLI._assemble(_Args(proj)) == 0 and len(calls) == 1
    assert set(calls[0]["clip_paths_by_shot"]) == {"S1", "S2"}


def test_assemble_caps_a_flagged_take_at_its_kept_span(tmp_path, monkeypatch):
    flagged = _qc(take_drift={"status": "PASS", "unchecked": "reference lost"})
    proj, clips, reports = _world(tmp_path, reports={"S1": flagged, "S2": _qc()})
    calls = _stub_assembler(monkeypatch)
    _rec(proj, clips, reports, "S1", verdict="FLAGGED", kept_span=(0.0, 4.0))
    _rec(proj, clips, reports, "S2")
    assert CLI._assemble(_Args(proj)) == 0
    sent = calls[0]["qc_reports"]
    assert sent["S1"]["metrics"]["trim_window"]["drift_cap_s"] == 4.0
    assert sent["S2"]["metrics"]["trim_window"]["drift_cap_s"] == 4.0


@pytest.mark.parametrize("start,old_cap", [(0.0, None), (1.0, 5.5)])
def test_pass_hybrid_vo_cannot_extend_beyond_the_judged_cut(tmp_path, monkeypatch, start, old_cap):
    from muse_studio.core.master_assembler import MasterAssembler

    qc = _qc(trim=(start, 4.0))
    if old_cap is not None:
        qc["metrics"]["trim_window"]["drift_cap_s"] = old_cap
    proj, clips, reports = _world(tmp_path, reports={"S1": qc, "S2": _qc()})
    manifest = {"shots": [{"shot_id": "S1", "audio_mode": "HYBRID_VO", "voiceover_text": "A longer voice over."}]}
    (proj / "shots_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    _rec(proj, clips, reports)
    assemble = MasterAssembler.assemble_project
    calls = _stub_assembler(monkeypatch)
    assert CLI._assemble(_Args(proj)) == 0
    sent = calls[0]["qc_reports"]

    # Run the real duration-selection path, stopping before encoding or audio processing.
    monkeypatch.setattr(MasterAssembler, "_probe_duration", staticmethod(lambda p: 6.0 if p.suffix == ".mp3" else 8.0))
    monkeypatch.setattr(MasterAssembler, "_generate_edge_tts", staticmethod(lambda *a: True))
    monkeypatch.setattr(MasterAssembler, "_measure_clip_color_stats", staticmethod(lambda p: (100.0,) * 4))
    durations = []

    class DurationSelected(Exception):
        pass

    def stop_before_encode(*args, **kwargs):
        durations.append(kwargs["clip_dur"])
        raise DurationSelected

    monkeypatch.setattr(MasterAssembler, "_build_di_grade_vf", staticmethod(stop_before_encode))
    with pytest.raises(DurationSelected):
        assemble(manifest, {"S1": clips["S1"]}, proj / "master.mp4", qc_reports=sent,
                 story_bible={"film_title": "Reviewed Take"}, music_policy="none")
    assert durations == [4.0 - start]  # raw clip 8 s, VO 6 s: no unreviewed tail may enter the master
    assert sent["S1"]["metrics"]["trim_window"]["drift_cap_s"] == 4.0
    assert reports["S1"]["metrics"]["trim_window"].get("drift_cap_s") == old_cap


def test_flag_off_assemble_is_unchanged_and_never_looks_at_verdicts(tmp_path, monkeypatch):
    proj, _clips, reports = _world(tmp_path, flag=False)
    calls = _stub_assembler(monkeypatch)
    monkeypatch.setattr(TV, "check", lambda *a, **k: pytest.fail("the flag is off"))
    assert CLI._assemble(_Args(proj)) == 0 and len(calls) == 1
    assert calls[0]["qc_reports"] == reports and calls[0]["qc_reports"] is not None   # QC records handed over untouched
    assert not (proj / TV.VERDICT_DIR).exists()


def test_flag_off_variants_hand_the_master_the_same_call(tmp_path, monkeypatch):
    # a missing flag, false and a non-true value all leave the master call identical (only the paths differ)
    runs = []
    for i, rules in enumerate(({}, {TV.FLAG: False}, {TV.FLAG: "true"})):
        proj, _clips, _reports = _world(tmp_path / str(i), flag=False)
        (proj / "story_bible.json").write_text(json.dumps({"world_rules": rules}), encoding="utf-8")
        calls = _stub_assembler(monkeypatch)
        assert CLI._assemble(_Args(proj)) == 0
        runs.append({k: v for k, v in calls[0].items()
                     if k not in ("clip_paths_by_shot", "output_mp4", "story_bible")})
        assert sorted(calls[0]["clip_paths_by_shot"]) == ["S1", "S2"] and not (proj / TV.VERDICT_DIR).exists()
    assert runs[0] == runs[1] == runs[2] and runs[0]["qc_reports"]["S1"]["metrics"]["trim_window"] == {
        "trim_in_s": 0.0, "trim_out_s": 4.0}


def test_both_gates_can_be_on_together(tmp_path, monkeypatch, capsys):
    from muse_studio.core import take_review as TR
    proj, clips, reports = _world(tmp_path)
    (proj / "story_bible.json").write_text(json.dumps({"world_rules": {TV.FLAG: True, TR.FLAG: True}}), encoding="utf-8")
    from studio_face import take_drift as TD
    for r in reports.values():
        r["metrics"]["take_drift"]["version"] = TD.ANALYSIS_VERSION
    (proj / "qc_audit_report.json").write_text(
        json.dumps({"passed_clips": {k: str(v) for k, v in clips.items()}, "per_shot_qc": reports}), encoding="utf-8")
    calls = _stub_assembler(monkeypatch)
    assert CLI._assemble(_Args(proj)) == 1 and json.loads(capsys.readouterr().out)["error"] == "TAKE_VERDICT_MISSING"
    for sid in ("S1", "S2"):
        _rec(proj, clips, reports, sid)
    assert CLI._assemble(_Args(proj)) == 0 and len(calls) == 1


def test_take_verdict_cli_check_and_record(tmp_path, capsys):
    proj, _clips, _reports = _world(tmp_path)
    base = dict(shot=None, verdict=None, reviewer=None, evidence=None, kept_start=None, kept_end=None, self_review=False)
    assert CLI.cmd_take_verdict(_Args(proj, action="check", **base)) == 1
    assert json.loads(capsys.readouterr().out)["shots"]["S1"]["status"] == "MISSING"
    bad = dict(base, shot="S1", verdict="PASS", reviewer="")
    assert CLI.cmd_take_verdict(_Args(proj, action="record", **bad)) == 2
    assert json.loads(capsys.readouterr().out)["error"] == "TAKE_VERDICT_INVALID"
    for sid in ("S1", "S2"):
        ok = dict(base, shot=sid, verdict="PASS", reviewer="agent:claude", self_review=True,
                  evidence=["0.0-4.0|watched|reads clean|ok"])
        assert CLI.cmd_take_verdict(_Args(proj, action="record", **ok)) == 0
        assert json.loads(capsys.readouterr().out)["evidence_items"] == 5
    assert CLI.cmd_take_verdict(_Args(proj, action="check", **base)) == 0
    capsys.readouterr()
    flagged = dict(base, shot="S1", verdict="FLAGGED", reviewer="agent:claude", kept_start=0.0)   # no --kept-end
    assert CLI.cmd_take_verdict(_Args(proj, action="record", **flagged)) == 2


@pytest.mark.parametrize("text", ['{"passed_clips": {"S1": "x"', "[]"])
def test_take_verdict_cli_with_a_broken_audit_report_is_a_controlled_error(tmp_path, capsys, text):
    proj, _clips, _reports = _world(tmp_path)
    (proj / "qc_audit_report.json").write_text(text, encoding="utf-8")
    base = dict(shot="S1", verdict="PASS", reviewer="agent:c", evidence=None, kept_start=None, kept_end=None,
                self_review=False)
    for action in ("check", "record"):
        assert CLI.cmd_take_verdict(_Args(proj, action=action, **base)) == 2
        assert json.loads(capsys.readouterr().out)["error"] == "TAKE_VERDICT_INVALID"


@pytest.mark.parametrize("source", ["reviewer", "film_qc_engine"])
def test_stored_failing_evidence_cannot_be_softened_even_when_current_qc_passes(tmp_path, source):
    proj, clips, reports = _world(tmp_path)
    _rec(proj, clips, reports)
    path = TV.verdict_path(proj, "S1")
    data = json.loads(path.read_text(encoding="utf-8"))
    data["evidence"].append({**TV.parse_evidence("0-4|hands|broken hand|fail"), "source": source})
    path.write_text(json.dumps(data), encoding="utf-8")
    assert _status(proj, clips, reports) == "INVALID"


@pytest.mark.parametrize("result", ["fail", "flag"])
def test_reviewer_defect_cannot_be_recorded_as_pass(tmp_path, result):
    proj, clips, reports = _world(tmp_path)
    with pytest.raises(ValueError):
        _rec(proj, clips, reports, reviewer_evidence=[TV.parse_evidence(f"0-4|hands|bad hands|{result}")])
    assert not TV.verdict_path(proj, "S1").exists()


def test_drift_before_trim_in_does_not_fail_the_kept_span():
    drift = {"status": "PASS", "spans": [
        {"code": "BEFORE", "from_s": 0.0, "to_s": 1.0},
        {"code": "OVERLAP", "from_s": 1.0, "to_s": 3.0}]}
    got = {x["check"]: x for x in TV.evidence_from_qc(_qc(trim=(2.0, 4.0), take_drift=drift))}
    assert got["BEFORE"]["result"] == "ok"
    assert got["OVERLAP"]["result"] == "fail"


@pytest.mark.parametrize("edit,status", [
    ({"version": 2}, "INVALID"), ({"version": True}, "INVALID"),
    ({"shot_id": "S2"}, "STALE"), ({"take_id": "another.mp4"}, "STALE")])
def test_verdict_schema_and_take_identity_are_checked(tmp_path, edit, status):
    proj, clips, reports = _world(tmp_path)
    _rec(proj, clips, reports)
    path = TV.verdict_path(proj, "S1")
    data = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**data, **edit}), encoding="utf-8")
    assert _status(proj, clips, reports) == status


@pytest.mark.parametrize("ids", [("S/1", "S_1"), ("S:1", "S/1"), ("", "_"), ("S1", "s1")])
def test_colliding_shot_names_cannot_overwrite_another_shots_verdict(tmp_path, ids):
    proj, original_clips, _ = _world(tmp_path)
    manifest = {"shots": [{"shot_id": sid} for sid in ids]}
    clips = dict(zip(ids, original_clips.values()))
    reports = {sid: _qc() for sid in ids}
    for sid in ids:
        with pytest.raises(ValueError, match="same verdict file"):
            TV.record(proj, manifest, clips, reports, sid, "PASS", "agent:test")
    assert all(row["status"] == "INVALID" for row in TV.check(proj, manifest, clips, reports).values())
    assert not (proj / TV.VERDICT_DIR).exists()


@pytest.mark.parametrize("bad", [10 ** 400, None, True, float("nan"), -1.0, "4"])
def test_invalid_qc_trim_numbers_hold_instead_of_reaching_the_assembler(tmp_path, bad):
    proj, clips, reports = _world(tmp_path)
    _rec(proj, clips, reports)
    reports["S1"]["metrics"]["trim_window"]["trim_out_s"] = bad
    assert _status(proj, clips, reports) == "INVALID"
    with pytest.raises(ValueError, match="finite nonnegative"):
        _rec(proj, clips, reports)


def test_replacing_a_verdict_keeps_its_exact_bytes_in_history(tmp_path):
    proj, clips, reports = _world(tmp_path)
    _rec(proj, clips, reports, verdict="FAIL")
    path = TV.verdict_path(proj, "S1")
    old = path.read_bytes()
    _rec(proj, clips, reports)
    assert _status(proj, clips, reports) == "PASS"
    history = list((path.parent / "history" / path.stem).glob("*.json"))
    assert len(history) == 1 and history[0].read_bytes() == old


@pytest.mark.parametrize("changed", [b"{truncated", b'{"verdict":"concurrent review"}'])
def test_verdict_changed_after_preflight_is_preserved_and_not_overwritten(tmp_path, monkeypatch, changed):
    proj, clips, reports = _world(tmp_path)
    _rec(proj, clips, reports)
    path = TV.verdict_path(proj, "S1")
    collect = TV.evidence_from_qc

    def change_during_collection(qc):
        path.write_bytes(changed)
        return collect(qc)

    monkeypatch.setattr(TV, "evidence_from_qc", change_during_collection)
    with pytest.raises(ValueError, match="changed while recording"):
        _rec(proj, clips, reports)
    assert path.read_bytes() == changed


def test_file_appearing_after_preflight_is_not_overwritten(tmp_path, monkeypatch):
    proj, clips, reports = _world(tmp_path)
    path = TV.verdict_path(proj, "S1")
    collect = TV.evidence_from_qc

    def create_during_collection(qc):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"{concurrent")
        return collect(qc)

    monkeypatch.setattr(TV, "evidence_from_qc", create_during_collection)
    with pytest.raises(ValueError, match="cannot record"):
        _rec(proj, clips, reports)
    assert path.read_bytes() == b"{concurrent"


def test_publish_race_keeps_both_concurrent_and_previous_verdicts(tmp_path, monkeypatch):
    proj, clips, reports = _world(tmp_path)
    _rec(proj, clips, reports)
    path = TV.verdict_path(proj, "S1")
    old = path.read_bytes()
    link = TV.os.link

    def create_before_publish(src, dst):
        if Path(src).suffix == ".tmp":
            path.write_bytes(b"{concurrent")
        return link(src, dst)

    monkeypatch.setattr(TV.os, "link", create_before_publish)
    with pytest.raises(ValueError, match="cannot record"):
        _rec(proj, clips, reports)
    assert path.read_bytes() == b"{concurrent"
    assert old in [p.read_bytes() for p in (path.parent / "history" / path.stem).glob("*.json")]
    assert not list(path.parent.glob("*.tmp"))


def test_failed_publication_restores_the_previous_verdict(tmp_path, monkeypatch):
    proj, clips, reports = _world(tmp_path)
    _rec(proj, clips, reports)
    path = TV.verdict_path(proj, "S1")
    old = path.read_bytes()
    link = TV.os.link

    def fail_publication(src, dst):
        if Path(src).suffix == ".tmp":
            raise PermissionError("blocked write")
        return link(src, dst)

    monkeypatch.setattr(TV.os, "link", fail_publication)
    with pytest.raises(ValueError, match="blocked write"):
        _rec(proj, clips, reports)
    assert path.read_bytes() == old
    assert not list((path.parent / "history" / path.stem).glob("*.json"))
    assert not list(path.parent.glob("*.tmp"))


@pytest.mark.parametrize("bad", ["not an object", {"metrics": None}, {"metrics": {"trim_window": []}}])
def test_malformed_qc_objects_hold_and_are_not_recorded(tmp_path, bad):
    proj, clips, reports = _world(tmp_path)
    _rec(proj, clips, reports)
    reports["S1"] = bad
    assert _status(proj, clips, reports) == "INVALID"
    with pytest.raises(ValueError, match="object"):
        _rec(proj, clips, reports)


@pytest.mark.parametrize("off", [False, None, "true", 1])
def test_flag_off_stdout_and_assembler_call_are_byte_identical(tmp_path, monkeypatch, capsys, off):
    proj, _, _ = _world(tmp_path, flag=False)
    (proj / "story_bible.json").write_text(json.dumps({"world_rules": {TV.FLAG: off}}), encoding="utf-8")
    calls = _stub_assembler(monkeypatch)
    monkeypatch.setattr(TV, "check", lambda *a, **k: pytest.fail("the flag is off"))
    # Compare the same input against the immutable pre-WP assembler, including every kwarg.
    old_cli = subprocess.run(
        ["git", "show", "4db19d82:src/muse_studio/cli.py"], check=True, capture_output=True,
        cwd=Path(__file__).resolve().parents[3]).stdout.decode("utf-8")
    old_assemble = next(n for n in ast.parse(old_cli).body if isinstance(n, ast.FunctionDef) and n.name == "_assemble")
    namespace = dict(CLI.__dict__)
    exec(compile(ast.Module(body=[old_assemble], type_ignores=[]), "pre-WP:cli.py", "exec"), namespace)
    assert namespace["_assemble"](_Args(proj)) == 0
    baseline = capsys.readouterr().out.encode("utf-8")
    assert CLI._assemble(_Args(proj)) == 0
    assert capsys.readouterr().out.encode("utf-8") == baseline
    assert calls[0] == calls[1]
    assert not (proj / TV.VERDICT_DIR).exists()


def test_the_web_merge_fails_closed_with_the_verdict_flag_on(tmp_path, monkeypatch):
    # Codex finish review: the web merge called the assembler with take_verdict_v1 on and no verdicts
    import asyncio
    APP = pytest.importorskip("muse_studio.app")
    proj, clips, _reports = _world(tmp_path)
    shots = [{"id": s, "order": i, "status": "COMPLETED", "output_clip": str(p)} for i, (s, p) in enumerate(clips.items())]
    monkeypatch.setattr(APP.project_mgr, "get_project", lambda _id: {"name": "film", "shots": shots})
    monkeypatch.setattr(APP.project_mgr, "get_project_dir", lambda _id: proj)
    calls = []
    monkeypatch.setattr(APP.MasterAssembler, "assemble_project", staticmethod(lambda **kw: calls.append(kw) or {}))
    with pytest.raises(APP.HTTPException) as refused:
        asyncio.run(APP.merge_videos("p"))
    assert refused.value.status_code == 409 and "TAKE_VERDICT_MISSING" in refused.value.detail and calls == []
    (proj / "story_bible.json").write_text("{}", encoding="utf-8")
    assert asyncio.run(APP.merge_videos("p"))["success"] is True and len(calls) == 1
