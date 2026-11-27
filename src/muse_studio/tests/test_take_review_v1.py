"""``world_rules.take_drift_gate_v1`` at master time: a kept take the gate did not really judge (lost tracking, too few
samples, no or old record, a kept span the judge did not cover) holds the master until a reviewer records a verdict on
the kept span. Tmp dirs, byte-blob clips, a stubbed assembler; no models, no network."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from muse_studio import cli as CLI
from muse_studio.core import take_review as TR
from studio_face import kf_drift, take_drift as TD


def _record(status="PASS", trim=(0.0, 4.0), window="same", version=TD.ANALYSIS_VERSION, **drift):
    drift = {"status": status, "version": version, "window": list(trim) if window == "same" else window, **drift}
    return {"verdict": "PASS", "metrics": {"take_drift": drift,
                                           "trim_window": {"trim_in_s": trim[0], "trim_out_s": trim[1]}}}


LOST = dict(size_not_judged=TD.LOST_REASON, unchecked=f"size not judged, {TD.LOST_REASON}")


# ---- which takes need a verdict ------------------------------------------------------------------------------------
def test_flag_is_json_true_only_and_is_the_gate_flag():
    assert TR.FLAG == kf_drift.FLAG
    assert TR.enabled({"world_rules": {TR.FLAG: True}}) is True
    for off in (None, {}, {"world_rules": {}}, {"world_rules": {TR.FLAG: "true"}}, {"world_rules": {TR.FLAG: 1}}):
        assert TR.enabled(off) is False


def test_a_judged_pass_over_the_kept_span_needs_no_verdict():
    assert TR.hold_reason(_record()) == ""
    assert TR.hold_reason(_record(window=[0.0, 5.0])) == ""                         # a later, narrower trim is covered
    assert TR.hold_reason(_record(trim=(0.0, 4.0), window=[0.0, 3.996])) == ""      # rounding of the stored trim
    assert TR.hold_reason(_record(size_not_judged="camera move planned")) == ""     # a legitimate skip
    assert TR.hold_reason(_record(status="FAIL", reasons=[TD.SIZE_CODE])) == ""     # judged: the QC verdict handles it


@pytest.mark.parametrize("record, word", [
    (None, "no take-drift record"),
    ({"verdict": "PASS", "metrics": {}}, "no take-drift record"),
    (_record(**LOST), TD.LOST_REASON),
    (_record(size_not_judged=TD.FEW_SAMPLES_REASON), TD.FEW_SAMPLES_REASON),        # even without the engine's key
    (_record(status="NOT_JUDGED"), TD.UNREADABLE_REASON),
    ({"metrics": {"take_drift": {"status": "NOT_RUN", "reason": "RuntimeError: boom"}}}, "boom"),
    (_record(version="2026-11-27.5"), "version"),
    (_record(window=[0.0, 3.0]), "kept span"),                                      # a pinned trim past the judged window
    (_record(window=[1.0, 4.0]), "kept span"),
    (_record(window=None), "kept span"),
    (_record(trim=(2.0, 2.4)), "kept span"),                                        # the master then uses the whole clip
    (_record(status=None), "not a verdict"),                                        # current version + window, no status
    (_record(status="MAYBE"), "not a verdict"),
    (_record(window=[None, 4.0]), "kept span"),                                     # odd records hold, never crash
    (_record(window=["0", 4.0]), "kept span"),
    (_record(window=[0.0, float("nan")]), "kept span"),                             # NaN is no span (json.loads accepts it)
    (_record(window=[0.0, float("inf")]), "kept span"),
    ({"metrics": ["bad"]}, "no take-drift record"),
    ({"metrics": {"take_drift": ["bad"]}}, "no take-drift record"),
    ({"metrics": {"take_drift": {"status": "PASS", "version": TD.ANALYSIS_VERSION, "window": [0, 4]},
                  "trim_window": ["bad"]}}, "kept span"),
    ("not a record", "no take-drift record"),
])
def test_every_way_a_kept_take_was_not_judged_needs_a_verdict(record, word):
    assert word in TR.hold_reason(record)


def test_the_kept_span_is_the_one_the_master_cuts():
    assert TR.kept_span(_record(trim=(0.5, 4.0))) == (0.5, 4.0)
    assert TR.kept_span(_record(trim=(2.0, 2.5))) == (0.0, None)
    assert TR.kept_span(None) == (0.0, None)
    assert TR.kept_span({"metrics": {"trim_window": {"trim_in_s": "1", "trim_out_s": True}}}) == (0.0, None)


# ---- the verdict file ----------------------------------------------------------------------------------------------
MANIFEST = {"shots": [{"shot_id": "S1"}, {"shot_id": "S2"}]}


def _world(tmp_path: Path, flag: bool = True, reports=None):
    proj = tmp_path / "film"
    clips = {}
    for sid in ("S1", "S2"):
        clip = proj / "verified_clips" / f"{sid}.mp4"
        clip.parent.mkdir(parents=True, exist_ok=True)
        clip.write_bytes(sid.encode() * 100)
        clips[sid] = clip
    reports = reports if reports is not None else {"S1": _record(), "S2": _record(**LOST)}
    (proj / "shots_manifest.json").write_text(json.dumps(MANIFEST), encoding="utf-8")
    bible = {"world_rules": {TR.FLAG: True}} if flag else {}
    (proj / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    _audit(proj, clips, reports)
    return proj, clips, reports


def _audit(proj, clips, reports):
    audit = {"passed_clips": {k: str(v) for k, v in clips.items()}, "per_shot_qc": reports}
    (proj / "qc_audit_report.json").write_text(json.dumps(audit), encoding="utf-8")


def _status(proj, clips, reports, sid="S2"):
    return TR.check(proj, MANIFEST, clips, reports)[sid]["status"]


def test_only_the_unjudged_take_is_held_and_a_pass_settles_it(tmp_path):
    proj, clips, reports = _world(tmp_path)
    st = TR.check(proj, MANIFEST, clips, reports)
    assert list(st) == ["S2"] and st["S2"]["status"] == "PENDING"
    assert (st["S2"]["trim_in_s"], st["S2"]["trim_out_s"]) == (0.0, 4.0)
    assert not (proj / TR.VERDICT_FILE).exists()                                    # check writes nothing
    rec = TR.record(proj, MANIFEST, clips, reports, "S2", "pass", "S2.mp4 0-4s: framing holds", "agent:claude")
    assert rec["verdict"] == "PASS" and rec["reviewed_at"]
    assert _status(proj, clips, reports) == "PASS" and TR.blocking(TR.check(proj, MANIFEST, clips, reports)) == []


def test_a_retake_verdict_still_holds(tmp_path):
    proj, clips, reports = _world(tmp_path)
    TR.record(proj, MANIFEST, clips, reports, "S2", "RETAKE", "S2.mp4 3.5s: pulled back", "agent:claude")
    assert TR.blocking(TR.check(proj, MANIFEST, clips, reports)) == ["S2"]


def test_a_verdict_goes_stale_when_the_clip_or_the_kept_span_changes(tmp_path):
    proj, clips, reports = _world(tmp_path)
    TR.record(proj, MANIFEST, clips, reports, "S2", "PASS", "S2.mp4 0-4s ok", "agent:claude")
    longer = {**reports, "S2": _record(trim=(0.0, 4.5), **LOST)}
    assert _status(proj, clips, longer) == "STALE"
    TR.build(proj, MANIFEST, clips, longer)
    TR.build(proj, MANIFEST, clips, longer)                                         # a second rebuild keeps the trace
    assert _status(proj, clips, longer) == "STALE"
    TR.record(proj, MANIFEST, clips, longer, "S2", "PASS", "S2.mp4 0-4.5s ok", "agent:claude")
    clips["S2"].write_bytes(b"new take" * 100)
    assert _status(proj, clips, longer) == "STALE"


def test_a_hand_edited_or_unreadable_verdict_file_holds_the_take(tmp_path):
    proj, clips, reports = _world(tmp_path)
    TR.record(proj, MANIFEST, clips, reports, "S2", "PASS", "S2.mp4 ok", "agent:claude")
    path = proj / TR.VERDICT_FILE
    for edit in (dict(evidence=""), dict(reviewer=" "), dict(verdict="MAYBE")):
        data = json.loads(path.read_text(encoding="utf-8"))
        data["shots"]["S2"].update(edit)
        path.write_text(json.dumps(data), encoding="utf-8")
        assert _status(proj, clips, reports) == "INVALID", edit
        TR.record(proj, MANIFEST, clips, reports, "S2", "PASS", "S2.mp4 ok", "agent:claude")
    path.write_text("{not json", encoding="utf-8")
    assert _status(proj, clips, reports) == "INVALID"
    with pytest.raises(ValueError):
        TR.record(proj, MANIFEST, clips, reports, "S2", "PASS", "x", "agent:claude")
    assert path.read_text(encoding="utf-8") == "{not json"                          # never overwritten


def test_an_unreadable_kept_clip_is_invalid_not_a_crash(tmp_path, monkeypatch):
    proj, clips, reports = _world(tmp_path)
    TR.record(proj, MANIFEST, clips, reports, "S2", "PASS", "S2.mp4 ok", "agent:claude")

    def locked(path):
        raise PermissionError("locked")
    monkeypatch.setattr(TR, "_sha", locked)
    assert _status(proj, clips, reports) == "INVALID"
    with pytest.raises(ValueError):
        TR.record(proj, MANIFEST, clips, reports, "S2", "PASS", "x", "agent:claude")


def test_record_refuses_bad_input(tmp_path):
    proj, clips, reports = _world(tmp_path)
    for args in (("S2", "GOOD", "x", "agent:c"), ("S2", "PASS", " ", "agent:c"), ("S2", "PASS", "x", ""),
                 ("S2", "PASS", "x", "agent claude"), ("S1", "PASS", "x", "agent:c"), ("S9", "PASS", "x", "agent:c")):
        with pytest.raises(ValueError):
            TR.record(proj, MANIFEST, clips, reports, *args)
    assert _status(proj, clips, reports) == "PENDING"


def test_a_corrupt_row_in_the_verdict_file_is_never_overwritten(tmp_path):
    proj, clips, reports = _world(tmp_path)
    path = proj / TR.VERDICT_FILE
    path.write_text(json.dumps({"shots": {"S2": "corrupt-row"}}), encoding="utf-8")
    assert _status(proj, clips, reports) == "INVALID"
    with pytest.raises(ValueError):
        TR.record(proj, MANIFEST, clips, reports, "S2", "PASS", "x", "agent:claude")
    with pytest.raises(ValueError):
        TR.build(proj, MANIFEST, clips, reports)
    assert json.loads(path.read_text(encoding="utf-8")) == {"shots": {"S2": "corrupt-row"}}


def test_the_master_cap_covers_every_kept_take_and_never_widens_an_earlier_one():
    reports = {"S2": _record(**LOST), "S3": _record(trim=(0.0, 4.0)), "S4": None, "S5": _record(trim=(0.0, 4.0)),
               "S6": {"metrics": ["bad"]}, "S7": "odd"}
    reports["S3"]["metrics"]["trim_window"]["drift_cap_s"] = 2.5
    reports["S5"]["metrics"]["trim_window"]["drift_cap_s"] = "bad"
    out = TR.capped_reports(reports, ["S2", "S3", "S4", "S5", "S6", "S7", "S9"])
    assert out["S2"]["metrics"]["trim_window"]["drift_cap_s"] == 4.0
    assert out["S3"]["metrics"]["trim_window"]["drift_cap_s"] == 2.5       # an earlier, tighter cap stays
    assert out["S5"]["metrics"]["trim_window"]["drift_cap_s"] == 4.0
    assert out["S4"] is None and "S9" not in out
    assert out["S6"] == {"metrics": {"trim_window": {}}} and out["S7"] == {"metrics": {"trim_window": {}}}  # well-formed
    assert "drift_cap_s" not in reports["S2"]["metrics"]["trim_window"]    # the input is left alone
    assert TR.capped_reports(reports, ["S3"])["S2"] is reports["S2"]       # only the kept takes are touched


# ---- the master gate and the CLI ----------------------------------------------------------------------------------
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


def test_assemble_is_held_until_the_unjudged_take_has_a_pass(tmp_path, monkeypatch, capsys):
    proj, clips, reports = _world(tmp_path)
    calls = _stub_assembler(monkeypatch)
    assert CLI._assemble(_Args(proj, allow_missing=True)) == 1 and calls == []       # --allow-missing is no bypass
    out = json.loads(capsys.readouterr().out)
    assert out["error"] == "TAKE_DRIFT_REVIEW_PENDING" and list(out["shots"]) == ["S2"]
    assert TD.LOST_REASON in out["shots"]["S2"]["reason"]
    assert json.loads((proj / TR.VERDICT_FILE).read_text(encoding="utf-8"))["shots"]["S2"]["verdict"] == ""
    TR.record(proj, MANIFEST, clips, reports, "S2", "PASS", "S2.mp4 0-4s ok", "agent:claude")
    assert CLI._assemble(_Args(proj)) == 0 and len(calls) == 1
    assert set(calls[0]["clip_paths_by_shot"]) == {"S1", "S2"}
    sent = calls[0]["qc_reports"]                                 # no kept take is stretched past its judged/reviewed span
    assert sent["S2"]["metrics"]["trim_window"]["drift_cap_s"] == 4.0
    assert sent["S1"]["metrics"]["trim_window"]["drift_cap_s"] == 4.0


def test_assemble_holds_takes_of_an_audit_that_never_ran_the_gate(tmp_path, monkeypatch, capsys):
    proj, _clips, _reports = _world(tmp_path, reports={"S1": {"metrics": {}}, "S2": _record()})
    calls = _stub_assembler(monkeypatch)
    assert CLI._assemble(_Args(proj)) == 1 and calls == []
    assert list(json.loads(capsys.readouterr().out)["shots"]) == ["S1"]


def test_assemble_with_an_unreadable_verdict_file_holds_without_crashing(tmp_path, monkeypatch, capsys):
    proj, _clips, _reports = _world(tmp_path)
    (proj / TR.VERDICT_FILE).write_text("{not json", encoding="utf-8")
    calls = _stub_assembler(monkeypatch)
    assert CLI._assemble(_Args(proj)) == 1 and calls == []
    assert json.loads(capsys.readouterr().out)["shots"]["S2"]["status"] == "INVALID"


def test_a_judged_take_is_capped_at_its_judged_span_too(tmp_path, monkeypatch):
    # judged [0, 4), tracking lost after 4 s: an 8 s voice-over must not stretch the take into the unjudged tail
    proj, _clips, _reports = _world(tmp_path, reports={"S1": _record(trim=(0.0, 4.0)), "S2": _record(trim=(0.0, 3.0))})
    calls = _stub_assembler(monkeypatch)
    assert CLI._assemble(_Args(proj)) == 0
    sent = calls[0]["qc_reports"]
    assert [sent[s]["metrics"]["trim_window"]["drift_cap_s"] for s in ("S1", "S2")] == [4.0, 3.0]


def test_flag_off_assemble_does_not_look_at_the_take_review(tmp_path, monkeypatch, capsys):
    proj, _clips, _reports = _world(tmp_path, flag=False)
    calls = _stub_assembler(monkeypatch)
    monkeypatch.setattr(TR, "check", lambda *a, **k: pytest.fail("the flag is off"))
    assert CLI._assemble(_Args(proj)) == 0 and len(calls) == 1
    assert not (proj / TR.VERDICT_FILE).exists()


def test_take_review_cli_check_and_record(tmp_path, monkeypatch, capsys):
    proj, _clips, _reports = _world(tmp_path)
    base = dict(shot=None, verdict=None, evidence=None, reviewer=None, self_review=False)
    assert CLI.cmd_take_review(_Args(proj, action="check", **base)) == 1
    assert json.loads(capsys.readouterr().out)["shots"]["S2"]["status"] == "PENDING"
    bad = dict(base, shot="S2", verdict="PASS", evidence="", reviewer="agent:claude")
    assert CLI.cmd_take_review(_Args(proj, action="record", **bad)) == 2
    assert json.loads(capsys.readouterr().out)["error"] == "TAKE_REVIEW_INVALID"
    ok = dict(base, shot="S2", verdict="PASS", evidence="S2.mp4 0-4s ok", reviewer="agent:claude", self_review=True)
    assert CLI.cmd_take_review(_Args(proj, action="record", **ok)) == 0
    capsys.readouterr()
    assert CLI.cmd_take_review(_Args(proj, action="check", **base)) == 0


@pytest.mark.parametrize("text", ['{"passed_clips": {"S1": "x"', "[]", '{"per_shot_qc": [], "passed_clips": {}}',
                                  '{"per_shot_qc": {}, "passed_clips": []}'])
def test_take_review_cli_with_a_broken_audit_report_is_a_controlled_error(tmp_path, capsys, text):
    proj, _clips, _reports = _world(tmp_path)
    (proj / "qc_audit_report.json").write_text(text, encoding="utf-8")
    base = dict(shot="S2", verdict="PASS", evidence="x", reviewer="agent:c", self_review=False)
    for action in ("check", "record"):
        assert CLI.cmd_take_review(_Args(proj, action=action, **base)) == 2
        assert json.loads(capsys.readouterr().out)["error"] == "TAKE_REVIEW_INVALID"


def test_take_review_cli_skips_a_clip_path_that_is_not_text(tmp_path, capsys):
    proj, _clips, _reports = _world(tmp_path)
    (proj / "qc_audit_report.json").write_text(
        json.dumps({"per_shot_qc": {}, "passed_clips": {"S1": 3, "S2": None}}), encoding="utf-8")
    base = dict(shot=None, verdict=None, evidence=None, reviewer=None, self_review=False)
    assert CLI.cmd_take_review(_Args(proj, action="check", **base)) == 0         # nothing kept, nothing to review
    assert json.loads(capsys.readouterr().out)["shots"] == {}


def test_the_web_merge_fails_closed_with_the_flag_on(tmp_path, monkeypatch):
    APP = pytest.importorskip("muse_studio.app")
    proj, clips, _reports = _world(tmp_path)
    shots = [{"id": s, "order": i, "status": "COMPLETED", "output_clip": str(p)} for i, (s, p) in enumerate(clips.items())]
    monkeypatch.setattr(APP.project_mgr, "get_project", lambda _id: {"name": "film", "shots": shots})
    monkeypatch.setattr(APP.project_mgr, "get_project_dir", lambda _id: proj)
    calls = []
    monkeypatch.setattr(APP.MasterAssembler, "assemble_project", staticmethod(lambda **kw: calls.append(kw) or {}))
    with pytest.raises(APP.HTTPException) as refused:
        asyncio.run(APP.merge_videos("p"))
    assert refused.value.status_code == 409 and "TAKE_DRIFT_REVIEW_PENDING" in refused.value.detail and calls == []
    (proj / "shots_manifest.json").unlink()                         # no manifest: the other merge path is gated too
    with pytest.raises(APP.HTTPException) as refused:
        asyncio.run(APP.merge_videos("p"))
    assert refused.value.status_code == 409 and calls == []
    (proj / "story_bible.json").write_text("{}", encoding="utf-8")
    (proj / "shots_manifest.json").write_text(json.dumps(MANIFEST), encoding="utf-8")
    assert asyncio.run(APP.merge_videos("p"))["success"] is True and len(calls) == 1
