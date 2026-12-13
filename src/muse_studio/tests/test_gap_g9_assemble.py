"""gap_g9_v1 wiring into `_assemble`: a temporal-object flag holds the master until reviewer evidence in the take verdict
of THIS clip covers every flagged span; flag OFF never runs the check."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from muse_studio import cli as CLI
from muse_studio.core import take_verdict as TV
from studio_face import temporal_objects as TO

MANIFEST = {"shots": [{"shot_id": "S1"}, {"shot_id": "S2"}]}


def _qc():
    return {"verdict": "PASS", "defects_count": 0, "metrics": {
        "trim_window": {"trim_in_s": 0.0, "trim_out_s": 4.0},
        "motion": {"max_luma_jump": 12.0, "has_flicker": False}}}


def _world(tmp_path: Path, rules):
    proj = tmp_path / "film"
    clips = {}
    for sid in ("S1", "S2"):
        clip = proj / "verified_clips" / f"{sid}.mp4"
        clip.parent.mkdir(parents=True, exist_ok=True)
        clip.write_bytes(sid.encode() * 100)
        clips[sid] = clip
    reports = {"S1": _qc(), "S2": _qc()}
    (proj / "shots_manifest.json").write_text(json.dumps(MANIFEST), encoding="utf-8")
    (proj / "story_bible.json").write_text(json.dumps({"world_rules": rules} if rules else {}), encoding="utf-8")
    (proj / "qc_audit_report.json").write_text(
        json.dumps({"passed_clips": {k: str(v) for k, v in clips.items()}, "per_shot_qc": reports}), encoding="utf-8")
    return proj, clips, reports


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
                        staticmethod(lambda **kw: calls.append(kw) or {"success": True, "output_path": "m.mp4"}))
    return calls


def _result(**shots):
    return {"version": "t", "flag": TO.FLAG, "shots": {
        "S1": {"status": TO.NO_SIGNAL, "window": [0.0, 4.0], "events": [], "trim_candidate": None, "sheet": None},
        "S2": {"status": TO.NO_SIGNAL, "window": [0.0, 4.0], "events": [], "trim_candidate": None, "sheet": None},
        **shots}}


POP = {"status": TO.REVIEW, "window": [0.0, 4.0], "trim_candidate": {"trim_in_s": 2.0, "trim_out_s": 4.0},
       "sheet": "TEMPORAL_REVIEW/S2.jpg",
       "events": [{"code": "OBJECT_POP_IN", "level": TO.REVIEW, "t_start": 1.4, "t_end": 1.6}]}
UNK = {"status": TO.UNKNOWN, "window": [0.5, 3.5], "trim_candidate": None, "sheet": None, "events": []}


def _ev(lo, hi, result="ok"):
    return {"start_s": lo, "end_s": hi, "check": TO.REVIEW_CHECK, "value": "ladder stays put", "source": "reviewer",
            "result": result}


@pytest.mark.parametrize("command", ["assemble", "assemble-prewarm"])
@pytest.mark.parametrize("options,enabled", [([], True), (["--no-character-tags"], False)])
def test_character_tag_option_reaches_assembler(tmp_path, monkeypatch, command, options, enabled):
    proj, _, _ = _world(tmp_path, {"assemble_prewarm_v1": True, "assemble_fast_v1": True})
    calls = _stub_assembler(monkeypatch)
    args = CLI.build_parser().parse_args([command, str(proj), *options])
    assert args.func(args) == 0
    assert calls[0]["enable_character_tags"] is enabled
    assert calls[0]["native_post"] is False
    assert calls[0]["with_titles"] is False
    assert calls[0]["shots_manifest"] == MANIFEST


@pytest.mark.parametrize("command", ["assemble", "assemble-prewarm"])
def test_native_post_option_is_independent_of_titles(tmp_path, monkeypatch, command):
    proj, _, _ = _world(tmp_path, {"assemble_prewarm_v1": True, "assemble_fast_v1": True})
    calls = _stub_assembler(monkeypatch)
    args = CLI.build_parser().parse_args([command, str(proj), "--native-post"])
    assert args.func(args) == 0
    assert calls[0]["native_post"] is True
    assert calls[0]["enable_character_tags"] is True


def test_flag_off_never_runs_the_temporal_check(tmp_path, monkeypatch):
    proj, _, _ = _world(tmp_path, {})
    calls = _stub_assembler(monkeypatch)
    monkeypatch.setattr(TO, "check_project", lambda *a, **k: pytest.fail("the flag is off"))
    assert CLI._assemble(_Args(proj)) == 0 and len(calls) == 1
    assert not (proj / TO.REPORT_FILE).exists()


def test_flagged_shot_holds_the_master_without_take_verdict(tmp_path, monkeypatch, capsys):
    proj, _, _ = _world(tmp_path, {TO.FLAG: True})
    calls = _stub_assembler(monkeypatch)
    monkeypatch.setattr(TO, "check_project", lambda *a, **k: _result(S2=POP))
    assert CLI._assemble(_Args(proj, allow_missing=True)) == 1 and calls == []
    out = json.loads(capsys.readouterr().out)
    assert out["error"] == "TEMPORAL_REVIEW_PENDING" and list(out["shots"]) == ["S2"]
    assert out["shots"]["S2"]["trim_candidate"] == {"trim_in_s": 2.0, "trim_out_s": 4.0}
    assert TO.REVIEW_CHECK in out["message"]


def test_clean_result_assembles(tmp_path, monkeypatch):
    proj, _, _ = _world(tmp_path, {TO.FLAG: True})
    calls = _stub_assembler(monkeypatch)
    monkeypatch.setattr(TO, "check_project", lambda *a, **k: _result())
    assert CLI._assemble(_Args(proj)) == 0 and len(calls) == 1


def test_reviewer_evidence_covering_the_event_clears_it(tmp_path, monkeypatch, capsys):
    proj, clips, reports = _world(tmp_path, {TO.FLAG: True, TV.FLAG: True})
    calls = _stub_assembler(monkeypatch)
    monkeypatch.setattr(TO, "check_project", lambda *a, **k: _result(S2=POP))
    TV.record(proj, MANIFEST, clips, reports, "S1", "PASS", "agent:claude")
    TV.record(proj, MANIFEST, clips, reports, "S2", "PASS", "agent:claude", reviewer_evidence=[_ev(0.0, 1.0)])
    assert CLI._assemble(_Args(proj)) == 1 and calls == []                  # evidence misses the 1.4-1.6 s event
    assert json.loads(capsys.readouterr().out)["error"] == "TEMPORAL_REVIEW_PENDING"
    TV.record(proj, MANIFEST, clips, reports, "S2", "PASS", "agent:claude", reviewer_evidence=[_ev(1.3, 1.8)])
    assert CLI._assemble(_Args(proj)) == 0 and len(calls) == 1


def test_stale_verdict_or_fail_item_never_clears(tmp_path, monkeypatch, capsys):
    proj, clips, reports = _world(tmp_path, {TO.FLAG: True, TV.FLAG: True})
    calls = _stub_assembler(monkeypatch)
    monkeypatch.setattr(TO, "check_project", lambda *a, **k: _result(S2=POP))
    TV.record(proj, MANIFEST, clips, reports, "S1", "PASS", "agent:claude")
    rec = {"evidence": [_ev(0.0, 4.0), _ev(1.4, 1.6, result="fail")]}
    assert TO.reviewed(_result(S2=POP), {"S2": rec}) == []
    TV.record(proj, MANIFEST, clips, reports, "S2", "PASS", "agent:claude", reviewer_evidence=[_ev(0.0, 4.0)])
    clips["S2"].write_bytes(b"regenerated")                                  # verdict now STALE -> take_verdict holds
    assert CLI._assemble(_Args(proj)) == 1 and calls == []
    assert json.loads(capsys.readouterr().out)["error"] == "TAKE_VERDICT_MISSING"


def test_unknown_needs_the_whole_used_window():
    res = _result(S1=UNK)
    assert TO.reviewed(res, {"S1": {"evidence": [_ev(0.5, 2.0)]}}) == []
    assert TO.reviewed(res, {"S1": {"evidence": [_ev(0.5, 3.5)]}}) == ["S1"]
    assert TO.reviewed(res, {"S1": {"evidence": [dict(_ev(0.5, 3.5), source="faster_whisper")]}}) == []


# --- Codex r1 (a452fdfb) reproductions -------------------------------------------------------------------------------
def _an(res, fps=12.0):
    return {"times": [i / fps for i in range(len(res) + 1)], "residual": list(res), "flow_median": [0.2] * len(res),
            "tracks": []}


def test_r1_pop_on_a_pair_straddling_the_window_edge_is_still_seen():
    res = [0.0] * 119
    res[12] = 0.0105                                   # pair 1.000 -> 1.083 s
    assert TO.judge(_an(res), (1.0, 2.0), duration=10.0)["status"] == TO.REVIEW
    out = TO.judge(_an(res), (1.01, 2.01), duration=10.0)
    assert out["status"] == TO.REVIEW
    cand = out["trim_candidate"]
    assert cand is not None and cand["trim_in_s"] >= 1.083 - 1e-3
    assert TO.judge(_an(res), (cand["trim_in_s"], cand["trim_out_s"]), duration=10.0)["status"] == TO.NO_SIGNAL


def test_r1_evidence_must_cover_exactly_no_margin():
    assert TO.reviewed(_result(S2=POP), {"S2": {"evidence": [_ev(1.5, 1.5)]}}) == []
    assert TO.reviewed(_result(S1=UNK), {"S1": {"evidence": [_ev(0.75, 3.25)]}}) == []
    assert TO.reviewed(_result(S2=POP), {"S2": {"evidence": [_ev(1.4, 1.6)]}}) == ["S2"]


def test_r1_no_probe_duration_uses_the_decoded_clip_and_empty_window_never_clears(tmp_path, monkeypatch):
    clip = tmp_path / "S1.mp4"
    clip.write_bytes(b"x")
    monkeypatch.setattr(TO, "analyse_clip", lambda p: _an([0.0] * 119))
    out = TO.check_project(tmp_path, {"S1": clip}, {}, write=False)
    assert out["shots"]["S1"]["window"] == [0.0, pytest.approx(119 / 12.0, abs=1e-3)]
    empty = _result(S1={"status": TO.UNKNOWN, "window": [0.0, 0.0], "events": [], "trim_candidate": None, "sheet": None})
    assert TO.reviewed(empty, {"S1": {"evidence": [_ev(0.0, 0.0)]}}) == []
    assert TO.judge(_an([0.0] * 20), (0.0, 0.0))["status"] == TO.UNKNOWN
