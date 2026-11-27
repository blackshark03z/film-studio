"""S1 group 14 (``world_rules.scene_row_review_v1``): each scene row is laid out as ONE contact sheet and needs a recorded
PASS / RESTAGE / CUT verdict before the master is assembled. Tmp dirs, tiny synthetic clips, no models, no network."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from muse_studio import cli as CLI
from muse_studio.core import scene_row_review as SR

np = pytest.importorskip("numpy")
cv2 = pytest.importorskip("cv2")
Image = pytest.importorskip("PIL.Image")


def _clip(path: Path, colour, n: int = 6) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    w = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 6, (160, 90))
    for i in range(n):
        frame = np.full((90, 160, 3), colour, np.uint8)
        frame[:, : 10 + 10 * i] = (255 - colour[0], 255 - colour[1], 255 - colour[2])
        w.write(frame)
    w.release()
    assert path.stat().st_size > 0
    return path


def _shot(sid, order, scene, plate="porch", in_frame=("CHAR_A",), marks=None, framing="Medium"):
    marks = marks if marks is not None else {c: {"side": "left", "depth": "front"} for c in in_frame}
    return {"shot_id": sid, "order": order, "framing": framing, "location": "LOC_FARM",
            "blocking": {"scene": scene, "plate": plate, "in_frame": list(in_frame), "marks": marks}}


def _world(tmp_path: Path, shots, colours=None):
    manifest = {"shots": shots}
    proj = tmp_path / "film"
    proj.mkdir()
    passed = {}
    for i, s in enumerate(shots):
        passed[s["shot_id"]] = str(_clip(proj / "verified_clips" / f"{s['shot_id']}.mp4",
                                         (30 + 25 * i, 90, 140 - 10 * i)))
    (proj / "qc_audit_report.json").write_text(json.dumps({"passed_clips": passed}), encoding="utf-8")
    return proj, manifest


TWO_SCENES = [_shot("S1", 1, "porch"), _shot("S2", 2, "porch"), _shot("S3", 3, "barn", plate="barn"),
              _shot("S4", 4, "porch")]


# ---- flag, rows, facts ---------------------------------------------------------------------------------------------
def test_flag_is_json_true_only():
    assert SR.enabled({"world_rules": {"scene_row_review_v1": True}}) is True
    for off in (None, {}, {"world_rules": {}}, {"world_rules": {"scene_row_review_v1": "true"}},
                {"world_rules": {"scene_row_review_v1": 1}}, {"world_rules": {"scene_row_review_v1": False}}):
        assert SR.enabled(off) is False


def test_rows_are_consecutive_runs_in_story_order_and_a_return_is_its_own_row():
    shuffled = [TWO_SCENES[3], TWO_SCENES[0], TWO_SCENES[2], TWO_SCENES[1]]
    rows = SR.scene_rows({"shots": shuffled})
    assert [(k, [s["shot_id"] for s in v]) for k, v in rows] == [
        ("porch", ["S1", "S2"]), ("barn", ["S3"]), ("porch#2", ["S4"])]


def test_pair_facts_flag_a_background_side_and_cast_jump():
    a = _shot("A", 1, "porch", plate="porch", in_frame=("CHAR_A", "CHAR_B"),
              marks={"CHAR_A": {"side": "left"}, "CHAR_B": {"side": "right"}})
    b = _shot("B", 2, "porch", plate="barn", in_frame=("CHAR_A",), marks={"CHAR_A": {"side": "right"}})
    f = SR.pair_facts(a, b)
    assert (f["from"], f["to"]) == ("A", "B")
    assert f["background"] == "differs"
    assert f["eyeline"] == "differs" and f["side_changes"] == {"CHAR_A": "left->right"}
    assert f["cast_changes"] == ["CHAR_B"]
    same = SR.pair_facts(a, dict(a, shot_id="C"))
    assert same["background"] == "same" and same["eyeline"] == "same" and same["cast_changes"] == []
    unknown = SR.pair_facts({"shot_id": "X"}, {"shot_id": "Y"})
    assert unknown["background"] == "unknown" and unknown["eyeline"] == "unknown"


# ---- sheets + verdict file ----------------------------------------------------------------------------------------
def test_build_draws_one_sheet_per_scene_within_1280_px_and_records_clip_hashes(tmp_path):
    proj, manifest = _world(tmp_path, TWO_SCENES)
    data = SR.build(proj, manifest)
    assert list(data["scenes"]) == ["porch", "barn", "porch#2"]
    for key, rec in data["scenes"].items():
        sheet = proj / rec["sheet"]
        assert sheet.is_file(), key
        assert Image.open(sheet).size[0] <= SR.MAX_SHEET_W
        assert set(rec["clip_sha256"]) == set(rec["shots"]) and rec["missing_clips"] == []
    assert len(data["scenes"]["porch"]["pairs"]) == 1 and data["scenes"]["barn"]["pairs"] == []
    on_disk = json.loads((proj / SR.VERDICT_FILE).read_text(encoding="utf-8"))
    assert on_disk == data and "verdict" not in on_disk["scenes"]["porch"]


def test_a_long_scene_wraps_into_rows_and_a_missing_clip_gets_a_grey_tile(tmp_path):
    shots = [_shot(f"L{i}", i, "long") for i in range(1, 10)]
    proj, manifest = _world(tmp_path, shots)
    (proj / "verified_clips" / "L4.mp4").unlink()
    data = SR.build(proj, manifest)
    rec = data["scenes"]["long"]
    assert rec["missing_clips"] == ["L4"]
    w, h = Image.open(proj / rec["sheet"]).size
    assert w <= SR.MAX_SHEET_W
    assert h > (w // SR.MAX_PER_ROW) * SR.TILE_ASPECT + SR.LABEL_H            # more than one row of tiles


def test_a_scene_with_no_kept_clip_at_all_has_no_sheet(tmp_path):
    proj, manifest = _world(tmp_path, TWO_SCENES)
    (proj / "qc_audit_report.json").write_text(json.dumps({"passed_clips": {}}), encoding="utf-8")
    data = SR.build(proj, manifest)
    assert all(rec["sheet"] == "" for rec in data["scenes"].values())
    assert not (proj / SR.SHEET_DIR).exists()


# ---- verdicts -------------------------------------------------------------------------------------------------------
def _statuses(proj, manifest):
    return {k: v["status"] for k, v in SR.check(proj, manifest).items()}


def test_every_scene_is_pending_until_a_verdict_is_recorded(tmp_path):
    proj, manifest = _world(tmp_path, TWO_SCENES)
    assert _statuses(proj, manifest) == {"porch": "PENDING", "barn": "PENDING", "porch#2": "PENDING"}
    assert set(SR.blocking(SR.check(proj, manifest))) == {"porch", "barn", "porch#2"}
    SR.build(proj, manifest)
    assert _statuses(proj, manifest) == {"porch": "PENDING", "barn": "PENDING", "porch#2": "PENDING"}


def test_pass_and_cut_settle_a_scene_restage_holds_it(tmp_path):
    proj, manifest = _world(tmp_path, TWO_SCENES)
    SR.record(proj, manifest, "porch", "pass", "SCENE_REVIEW/porch.jpg cells 1-2: same side, same porch", "agent:claude",
              self_review=True)
    SR.record(proj, manifest, "barn", "CUT", "SCENE_REVIEW/barn.jpg cell 1: cut, single shot, story cost none", "human:owner")
    SR.record(proj, manifest, "porch#2", "RESTAGE", "S4 cell 1: speaker flipped to screen-right", "agent:claude")
    assert _statuses(proj, manifest) == {"porch": "PASS", "barn": "CUT", "porch#2": "RESTAGE"}
    assert set(SR.blocking(SR.check(proj, manifest))) == {"porch#2"}
    rec = json.loads((proj / SR.VERDICT_FILE).read_text(encoding="utf-8"))["scenes"]["porch"]
    assert rec["self_review"] is True and rec["reviewed_at"] and rec["verdict"] == "PASS"


def test_a_verdict_goes_stale_when_a_kept_clip_changes_or_the_row_changes(tmp_path):
    proj, manifest = _world(tmp_path, TWO_SCENES)
    SR.record(proj, manifest, "porch", "PASS", "porch.jpg cells 1-2 fine", "agent:claude")
    assert _statuses(proj, manifest)["porch"] == "PASS"
    _clip(proj / "verified_clips" / "S2.mp4", (200, 10, 10), n=9)                     # a re-rolled take for S2
    assert _statuses(proj, manifest)["porch"] == "STALE"
    # rebuilding keeps the old verdict only as a record, never as a pass
    SR.build(proj, manifest, sheets=False)
    rec = json.loads((proj / SR.VERDICT_FILE).read_text(encoding="utf-8"))["scenes"]["porch"]
    assert "verdict" not in rec and rec["stale_verdict"]["verdict"] == "PASS"
    assert _statuses(proj, manifest)["porch"] == "STALE"
    # a new review of the new take settles it
    SR.record(proj, manifest, "porch", "PASS", "porch.jpg cells 1-2 after re-roll", "agent:claude")
    assert _statuses(proj, manifest)["porch"] == "PASS"
    # the row itself changes (a shot is inserted): the old verdict no longer describes it
    more = {"shots": [TWO_SCENES[0], _shot("S1b", 1.5, "porch"), TWO_SCENES[1]]}
    _clip(proj / "verified_clips" / "S1b.mp4", (5, 5, 5))
    audit = json.loads((proj / "qc_audit_report.json").read_text(encoding="utf-8"))
    audit["passed_clips"]["S1b"] = str(proj / "verified_clips" / "S1b.mp4")
    (proj / "qc_audit_report.json").write_text(json.dumps(audit), encoding="utf-8")
    assert _statuses(proj, more)["porch"] == "STALE"


def test_a_hand_edited_verdict_without_evidence_or_reviewer_or_with_a_wrong_word_is_invalid(tmp_path):
    proj, manifest = _world(tmp_path, TWO_SCENES)
    SR.record(proj, manifest, "porch", "PASS", "porch.jpg ok", "agent:claude")
    path = proj / SR.VERDICT_FILE
    for edit, expect in ((dict(evidence=""), "INVALID"), (dict(reviewer=" "), "INVALID"), (dict(verdict="MAYBE"), "INVALID")):
        data = json.loads(path.read_text(encoding="utf-8"))
        data["scenes"]["porch"].update(edit)
        path.write_text(json.dumps(data), encoding="utf-8")
        assert _statuses(proj, manifest)["porch"] == expect, edit
        SR.record(proj, manifest, "porch", "PASS", "porch.jpg ok", "agent:claude")


def test_record_refuses_bad_input(tmp_path):
    proj, manifest = _world(tmp_path, TWO_SCENES)
    for args in (("porch", "GOOD", "x", "agent:c"), ("porch", "PASS", " ", "agent:c"), ("porch", "PASS", "x", ""),
                 ("porch", "PASS", "x", "agent claude"), ("nowhere", "PASS", "x", "agent:c")):
        with pytest.raises(ValueError):
            SR.record(proj, manifest, *args)
    assert _statuses(proj, manifest)["porch"] == "PENDING"


# ---- the master gate and the CLI -------------------------------------------------------------------------------------
class _Args:
    def __init__(self, project_dir, **kw):
        self.project_dir = str(project_dir)
        self.output = None
        self.bgm = self.room_tone = None
        self.capcut_draft = False
        self.color_mood = "cinematic_neutral"
        self.__dict__.update(kw)


def _gated_world(tmp_path, monkeypatch, flag):
    proj, manifest = _world(tmp_path, TWO_SCENES)
    (proj / "shots_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    bible = {"world_rules": {"scene_row_review_v1": True}} if flag else {}
    (proj / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    monkeypatch.setattr(CLI, "stale_audit_shots", lambda *a, **k: {})
    monkeypatch.setattr(CLI, "sync_project_to_web_ui", lambda *a, **k: None)
    calls = []
    monkeypatch.setattr(CLI.MasterAssembler, "assemble_project", staticmethod(lambda **kw: calls.append(kw) or {"ok": True}))
    return proj, manifest, calls


def test_assemble_is_held_until_every_scene_is_settled(tmp_path, monkeypatch, capsys):
    proj, manifest, calls = _gated_world(tmp_path, monkeypatch, flag=True)
    assert CLI._assemble(_Args(proj)) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["error"] == "SCENE_REVIEW_PENDING" and set(out["scenes"]) == {"porch", "barn", "porch#2"}
    assert calls == []
    assert (proj / SR.SHEET_DIR / "porch.jpg").is_file()             # the reviewer gets the sheets with the refusal
    SR.record(proj, manifest, "porch", "PASS", "porch.jpg ok", "agent:claude")
    SR.record(proj, manifest, "barn", "CUT", "barn.jpg single", "agent:claude")
    SR.record(proj, manifest, "porch#2", "RESTAGE", "porch#2.jpg flipped", "agent:claude")
    assert CLI._assemble(_Args(proj)) == 1 and calls == []           # RESTAGE still holds the master
    capsys.readouterr()
    SR.record(proj, manifest, "porch#2", "PASS", "porch_2.jpg fixed after restage", "agent:claude")
    assert CLI._assemble(_Args(proj)) == 0 and len(calls) == 1


def test_flag_off_assemble_does_not_look_at_scene_review_at_all(tmp_path, monkeypatch, capsys):
    proj, manifest, calls = _gated_world(tmp_path, monkeypatch, flag=False)
    assert CLI._assemble(_Args(proj)) == 0 and len(calls) == 1
    assert not (proj / SR.VERDICT_FILE).exists() and not (proj / SR.SHEET_DIR).exists()


def test_scene_review_cli_build_check_record(tmp_path, monkeypatch, capsys):
    proj, manifest, _calls = _gated_world(tmp_path, monkeypatch, flag=False)    # the sub-command works with the flag off
    base = dict(scene=None, verdict=None, evidence=None, reviewer=None, self_review=False)
    assert CLI.cmd_scene_review(_Args(proj, action="build", **base)) == 0
    assert json.loads(capsys.readouterr().out)["scenes"]["porch"]["shots"] == 2
    assert CLI.cmd_scene_review(_Args(proj, action="check", **base)) == 1
    capsys.readouterr()
    bad = dict(base, scene="porch", verdict="PASS", evidence="", reviewer="agent:claude")
    assert CLI.cmd_scene_review(_Args(proj, action="record", **bad)) == 2
    assert json.loads(capsys.readouterr().out)["error"] == "SCENE_REVIEW_INVALID"
    for scene in ("porch", "barn", "porch#2"):
        ok = dict(base, scene=scene, verdict="PASS", evidence=f"{scene}.jpg ok", reviewer="agent:claude", self_review=True)
        assert CLI.cmd_scene_review(_Args(proj, action="record", **ok)) == 0
    capsys.readouterr()
    assert CLI.cmd_scene_review(_Args(proj, action="check", **base)) == 0


# ---- CUT leaves the scene out of the master; unreadable clips hold the scene --------------------------------------
def _settle(proj, manifest, **verdicts):
    for scene, v in verdicts.items():
        SR.record(proj, manifest, scene.replace("_2", "#2"), v, f"{scene}.jpg cell 1: {v}", "agent:claude")


def test_a_cut_scene_is_left_out_of_the_master(tmp_path, monkeypatch, capsys):
    proj, manifest, calls = _gated_world(tmp_path, monkeypatch, flag=True)
    _settle(proj, manifest, porch="PASS", barn="CUT", porch_2="PASS")
    assert CLI._assemble(_Args(proj)) == 0 and len(calls) == 1
    sent = calls[0]
    assert [s["shot_id"] for s in sent["shots_manifest"]["shots"]] == ["S1", "S2", "S4"]
    assert set(sent["clip_paths_by_shot"]) == {"S1", "S2", "S4"}
    cap = capsys.readouterr()
    assert "S3" in cap.err and json.loads(cap.out)["scene_review_cut_shots"] == ["S3"]


def test_every_scene_cut_assembles_nothing(tmp_path, monkeypatch, capsys):
    proj, manifest, calls = _gated_world(tmp_path, monkeypatch, flag=True)
    _settle(proj, manifest, porch="CUT", barn="CUT", porch_2="CUT")
    assert CLI._assemble(_Args(proj)) == 1 and calls == []
    assert json.loads(capsys.readouterr().out)["error"] == "SCENE_REVIEW_ALL_CUT"


def test_an_unreadable_kept_clip_is_invalid_not_a_crash(tmp_path, monkeypatch):
    proj, manifest = _world(tmp_path, TWO_SCENES)
    _settle(proj, manifest, porch="PASS", barn="PASS", porch_2="PASS")
    assert set(_statuses(proj, manifest).values()) == {"PASS"}
    real = SR._sha

    def locked(path):
        if Path(path).name == "S3.mp4":
            raise PermissionError("locked")
        return real(path)
    monkeypatch.setattr(SR, "_sha", locked)
    st = _statuses(proj, manifest)
    assert st["barn"] == "INVALID" and st["porch"] == "PASS"
    SR.build(proj, manifest)                                   # the sheet is still drawn, from the readable clips
    assert (proj / SR.SHEET_DIR / "porch.jpg").is_file()
