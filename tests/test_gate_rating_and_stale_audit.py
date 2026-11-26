"""GATE_WP: generability rating gates the autopilot send entry (M3); assemble refuses a stale QC audit (M1)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from film_pipeline.agentic import lane_autopilot as AP  # noqa: E402
from test_s1_autopilot import World  # noqa: E402


@pytest.fixture(autouse=True)
def _no_real_probe_db(monkeypatch):
    monkeypatch.setenv("AFP_AUTOPILOT_NO_PROBE_CHECK", "1")
    monkeypatch.setenv("AFP_MIN_FREE_GB", "1")


def _set_manifest(w: World, **fields) -> None:
    p = w.muse / "shots_manifest.json"
    doc = json.loads(p.read_text(encoding="utf-8"))
    for shot in doc["shots"]:
        shot.update(fields)
    p.write_text(json.dumps(doc), encoding="utf-8")


def _videos(w: World):
    return [x for x in w.sent if x["wave"]["kind"] == "video"]


def _beats(w: World, name: str, level, beat_id: str = "B1", *, wrap: bool = False) -> None:
    row = {"beat_id": beat_id, "shot_id": "V1"}
    if level is not None:
        row["generability"] = level
    (w.muse / name).write_text(json.dumps({"beats": [row]} if wrap else [row]), encoding="utf-8")


@pytest.mark.parametrize("level", ["RED", "red"])
def test_red_in_the_directed_beats_dispatches_nothing(tmp_path, level):
    w = World(tmp_path, stills=(), video=("V1",), needs={})
    _set_manifest(w, beat_id="B1", generability=None)   # the manifest carries no rating (AP1 0/47)
    _beats(w, "beats.directed.json", {"level": level, "reason": "pour"}, wrap=True)
    out, code = w.go()
    assert not _videos(w) and w.state()["video"]["V1"]["status"] == "FLAGGED"
    assert w.state()["video"]["V1"]["reason"].startswith("RESTAGE_REQUIRED:beats.directed.json:B1")
    assert out["sends"] == 0


def test_directed_beats_win_over_a_stale_manifest_rating(tmp_path):
    w = World(tmp_path, stills=(), video=("V1",), needs={})   # manifest says GREEN
    _set_manifest(w, beat_id="B1")
    _beats(w, "beats.directed.json", "RED", wrap=True)
    w.go()
    assert not _videos(w)


def test_red_in_raw_beats_blocks_when_there_is_no_directed_file(tmp_path):
    w = World(tmp_path, stills=(), video=("V1",), needs={})
    _set_manifest(w, beat_id="B1", generability=None)
    _beats(w, "beats.json", "RED")
    w.go()
    assert not _videos(w) and w.state()["video"]["V1"]["reason"].startswith("RESTAGE_REQUIRED")


def test_missing_rating_dispatches_nothing_and_asks_for_a_rating(tmp_path):
    w = World(tmp_path, stills=(), video=("V1",), needs={})
    _set_manifest(w, generability=None)
    out, code = w.go()
    assert not _videos(w) and out["sends"] == 0
    assert w.state()["video"]["V1"]["status"] == "FLAGGED" and w.state()["video"]["V1"]["reason"] == "NEEDS_RATING"


def test_an_unknown_level_string_counts_as_missing(tmp_path):
    w = World(tmp_path, stills=(), video=("V1",), needs={})
    _set_manifest(w, generability={"level": "MAYBE"})
    w.go()
    assert not _videos(w) and w.state()["video"]["V1"]["reason"] == "NEEDS_RATING"


def test_the_override_flag_sends_an_unrated_shot_and_logs_it(tmp_path):
    w = World(tmp_path, stills=(), video=("V1",), needs={}, allow_unrated=True)
    _set_manifest(w, generability=None)
    out, code = w.go()
    assert len(_videos(w)) == 1 and w.state()["video"]["V1"]["status"] == "PASS"
    log = (w.tmp / "film" / "_autopilot" / "ATTENTION.md").read_text(encoding="utf-8")
    assert "RATING_OVERRIDE" in log and "V1" in log


def test_the_override_never_sends_a_red_shot(tmp_path):
    w = World(tmp_path, stills=(), video=("V1",), needs={}, allow_unrated=True)
    _set_manifest(w, beat_id="B1", generability=None)
    _beats(w, "beats.directed.json", "RED", wrap=True)
    w.go()
    assert not _videos(w)


@pytest.mark.parametrize("level", ["GREEN", "AMBER", "UNKNOWN"])
def test_green_amber_unknown_dispatch_as_before(tmp_path, level):
    w = World(tmp_path, stills=(), video=("V1",), needs={})
    _set_manifest(w, beat_id="B1", generability=None)
    _beats(w, "beats.directed.json", {"level": level, "reason": "x"}, wrap=True)
    out, code = w.go()
    assert len(_videos(w)) == 1 and w.state()["video"]["V1"]["status"] == "PASS"


def test_one_blocked_shot_does_not_hold_back_its_rated_siblings(tmp_path):
    w = World(tmp_path, stills=(), video=("V1", "V2"), needs={})
    p = w.muse / "shots_manifest.json"
    doc = json.loads(p.read_text(encoding="utf-8"))
    doc["shots"][0]["generability"] = {"level": "RED", "reason": "x"}
    p.write_text(json.dumps(doc), encoding="utf-8")
    w.go()
    sent = [i for x in _videos(w) for i in x["wave"]["ids"]]
    assert sent == ["V2"] and w.state()["video"]["V1"]["reason"].startswith("RESTAGE_REQUIRED")


# ---- M3 on resume: a round planned before the crash is rated again before the runner gets it ------------------------
def _crash_before_the_runner(w: World) -> Path:
    def boom(p, feed=None):
        raise RuntimeError("kill")
    with pytest.raises(RuntimeError):
        w.go(run_round=boom)
    assert w.state()["current"] is not None and not w.sent
    return Path(w.state()["current"]["plan"]).parent


@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("level,reason", [("RED", "RESTAGE_REQUIRED"), (None, "NEEDS_RATING")])
def test_resume_withdraws_a_never_started_wave_whose_shot_is_now_blocked(tmp_path, streaming, level, reason):
    w = World(tmp_path, stills=(), video=("V1",), needs={}, streaming=streaming)
    _crash_before_the_runner(w)
    _set_manifest(w, generability={"level": level} if level else None)
    out, code = w.go()
    st = w.state()
    assert not w.sent and not w.rounds
    # max_sends keeps the withdrawn cost: sends_before is persisted after the build (as before, on the safe side)
    assert out["sends"] == 1
    assert st["video"]["V1"]["status"] == "FLAGGED" and st["video"]["V1"]["reason"].startswith(reason)
    assert st["video"]["V1"]["attempts"] == 0 and st["video"]["V1"]["pending"] == [] and st["current"] is None
    assert "RATING_WITHDRAWN" in w.attention()


def test_resume_repicks_the_rated_wave_mate_of_a_withdrawn_wave(tmp_path):
    w = World(tmp_path, stills=(), video=("V1", "V2"), needs={}, wave_size=2)
    _crash_before_the_runner(w)
    p = w.muse / "shots_manifest.json"
    doc = json.loads(p.read_text(encoding="utf-8"))
    doc["shots"][0]["generability"] = {"level": "RED", "reason": "x"}
    p.write_text(json.dumps(doc), encoding="utf-8")
    out, code = w.go()
    assert [x["wave"]["ids"] for x in w.sent] == [["V2"]] and out["sends"] == 3   # 2 withdrawn (kept) + 1
    st = w.state()
    assert st["video"]["V2"]["status"] == "PASS" and st["video"]["V2"]["attempts"] == 1
    assert st["video"]["V1"]["reason"].startswith("RESTAGE_REQUIRED")


def test_resume_of_an_unrated_planned_wave_sends_it_with_the_override(tmp_path):
    w = World(tmp_path, stills=(), video=("V1",), needs={})
    _crash_before_the_runner(w)
    _set_manifest(w, generability=None)
    w.spec["allow_unrated"] = True
    out, code = w.go()
    assert len(_videos(w)) == 1 and out["code"] == "DONE" and "RATING_OVERRIDE" in w.attention()


def test_resume_with_unchanged_ratings_runs_the_planned_wave_once(tmp_path):
    w = World(tmp_path, stills=(), video=("V1",), needs={})
    _crash_before_the_runner(w)
    out, code = w.go()
    assert len(_videos(w)) == 1 and out["code"] == "DONE" and out["sends"] == 1


def _step_file(rdir: Path) -> None:
    (rdir / "ap0_video_0-A-1.spec.out").write_text("{}", encoding="utf-8")


def _custody_entry(rdir: Path) -> None:
    (rdir / "runner_custody.4242.json").write_text(json.dumps(
        {"schema": 2, "owner_pid": 4242, "entries": [{"lease_key": "k", "wave_id": "ap0_video_0", "jd": ""}]}),
        encoding="utf-8")


def _unreadable_journal(rdir: Path) -> None:
    (rdir / "runner_custody.4242.json").write_text("{", encoding="utf-8")


def _running_row(rdir: Path) -> None:
    (rdir / "runner_state.json").write_text(json.dumps(
        {"waves": {"ap0_video_0": {"state": "RUNNING", "attempts": 1}}}), encoding="utf-8")


@pytest.mark.parametrize("trace", [_step_file, _custody_entry, _unreadable_journal, _running_row])
def test_resume_stops_and_dispatches_nothing_when_a_blocked_wave_may_have_started(tmp_path, trace):
    w = World(tmp_path, stills=(), video=("V1",), needs={})
    trace(_crash_before_the_runner(w))
    _set_manifest(w, generability={"level": "RED"})
    out, code = w.go()
    st = w.state()
    assert code != 0 and out["code"] == "STOP_RATING_RESUME" and not w.sent and not w.rounds
    assert st["current"] is not None and st["video"]["V1"]["attempts"] == 1 and out["sends"] == 1


def test_resume_hands_a_finished_wave_to_the_runner_even_when_the_rating_turned_red(tmp_path):
    w = World(tmp_path, stills=(), video=("V1",), needs={})
    rdir = _crash_before_the_runner(w)
    plan = AP.LR.load_plan(json.loads((rdir / "plan.json").read_text(encoding="utf-8")))
    wave = plan["waves"][0]
    row = {"state": "DONE", "attempts": 1, "job_dir": "j-1", "children": [["V1", "RESULT"]]}
    (rdir / "runner_state.json").write_text(json.dumps(
        {"waves": {wave.wave_id: row}, "fingerprints": {wave.wave_id: AP.LR.wave_fingerprint(wave)}}), encoding="utf-8")
    _set_manifest(w, generability={"level": "RED"})
    seen = []

    def restore(p, feed=None):   # the real runner restores a DONE wave by fingerprint; it sends nothing
        seen.append([x["wave_id"] for x in json.loads(Path(p).read_text(encoding="utf-8"))["waves"]])
        return {"stop_reason": "", "waves": {wave.wave_id: row}, "accounts": {}}, 0
    out, code = w.go(run_round=restore)
    assert seen == [["ap0_video_0"]] and not w.sent and out["code"] != "STOP_RATING_RESUME" and out["sends"] == 1


# ---- M1: assemble refuses an audit that was not proven for the current design ----------------------------------------
import muse_studio.cli as cli  # noqa: E402
from muse_studio.core.autoprod_orchestrator import _render_fingerprint  # noqa: E402


def _audited_project(tmp_path: Path, monkeypatch, *, with_fp: bool = True):
    """Two shots with a first-frame image and a clip each; qc_audit_report.json records their fingerprints."""
    proj = tmp_path / "proj"
    (proj / "verified_clips").mkdir(parents=True)
    shots, passed, fps = [], {}, {}
    for sid in ("S1", "S2"):
        kf = proj / "assets" / f"KF_{sid}.png"
        kf.parent.mkdir(parents=True, exist_ok=True)
        kf.write_bytes(b"kf-" + sid.encode())
        clip = proj / "verified_clips" / f"{sid}.mp4"
        clip.write_bytes(b"x" * (150 * 1024))
        shot = {"shot_id": sid, "compiled_prompt": "p", "duration_s": 5, "audio_mode": "DIALOGUE",
                "dialogue": f"line {sid}", "speaker": "A", "first_frame_path": str(kf), "extra_refs": []}
        shots.append(shot)
        passed[sid] = str(clip)
        fps[sid] = _render_fingerprint(shot, False)
    (proj / "shots_manifest.json").write_text(json.dumps({"shots": shots}), encoding="utf-8")
    audit = {"passed_clips": passed, "per_shot_qc": {s: {"verdict": "PASS"} for s in passed}}
    if with_fp:
        audit["render_fingerprints"] = fps
    (proj / "qc_audit_report.json").write_text(json.dumps(audit), encoding="utf-8")
    calls = []

    def fake_assemble(**kw):
        calls.append(sorted(kw["clip_paths_by_shot"]))
        return {"success": True}

    monkeypatch.setattr(cli.MasterAssembler, "assemble_project", staticmethod(fake_assemble))
    monkeypatch.setattr(cli, "sync_project_to_web_ui", lambda p: None)
    return proj, calls


def _edit_manifest(proj: Path, sid: str, **fields) -> None:
    p = proj / "shots_manifest.json"
    doc = json.loads(p.read_text(encoding="utf-8"))
    next(s for s in doc["shots"] if s["shot_id"] == sid).update(fields)
    p.write_text(json.dumps(doc), encoding="utf-8")


def _relative_kf_paths(proj: Path) -> None:
    """Rewrite the manifest to film-relative KF paths and record the film-resolved fingerprints (as lane batches do)."""
    manifest = json.loads((proj / "shots_manifest.json").read_text(encoding="utf-8"))
    audit = json.loads((proj / "qc_audit_report.json").read_text(encoding="utf-8"))
    for shot in manifest["shots"]:
        sid = shot["shot_id"]
        audit["render_fingerprints"][sid] = _render_fingerprint(shot, False)   # path is still absolute here
        shot["first_frame_path"] = f"assets/KF_{sid}.png"
    (proj / "shots_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (proj / "qc_audit_report.json").write_text(json.dumps(audit), encoding="utf-8")


def test_assemble_resolves_relative_keyframe_paths_against_the_film_folder(tmp_path, monkeypatch, capsys):
    proj, calls = _audited_project(tmp_path, monkeypatch)
    _relative_kf_paths(proj)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    assert cli.main(["assemble", str(proj)]) == 0
    assert calls == [["S1", "S2"]]


def test_assemble_refuses_a_changed_keyframe_behind_a_relative_path(tmp_path, monkeypatch, capsys):
    proj, calls = _audited_project(tmp_path, monkeypatch)
    _relative_kf_paths(proj)
    (proj / "assets" / "KF_S2.png").write_bytes(b"kf-S3")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    assert cli.main(["assemble", str(proj)]) == 1
    out = capsys.readouterr().out
    assert "QC_AUDIT_STALE" in out and '"S2": "STALE_DESIGN"' in out and '"S1"' not in out
    assert calls == []


def test_an_old_copy_in_the_cwd_does_not_hide_a_changed_film_keyframe(tmp_path, monkeypatch, capsys):
    proj, calls = _audited_project(tmp_path, monkeypatch)
    _relative_kf_paths(proj)
    elsewhere = tmp_path / "elsewhere"
    (elsewhere / "assets").mkdir(parents=True)
    for sid in ("S1", "S2"):
        (elsewhere / "assets" / f"KF_{sid}.png").write_bytes((proj / "assets" / f"KF_{sid}.png").read_bytes())
    (proj / "assets" / "KF_S2.png").write_bytes(b"kf-S3")
    monkeypatch.chdir(elsewhere)
    assert cli.main(["assemble", str(proj)]) == 1
    out = capsys.readouterr().out
    assert '"S2": "STALE_DESIGN"' in out and '"S1"' not in out
    assert calls == []


def test_assemble_accepts_cwd_relative_paths_that_stay_inside_the_film_folder(tmp_path, monkeypatch, capsys):
    proj, calls = _audited_project(tmp_path, monkeypatch)
    _relative_kf_paths(proj)
    manifest = json.loads((proj / "shots_manifest.json").read_text(encoding="utf-8"))
    for shot in manifest["shots"]:
        shot["first_frame_path"] = f"{proj.name}/{shot['first_frame_path']}"
    (proj / "shots_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    monkeypatch.chdir(proj.parent)
    assert cli.main(["assemble", str(proj)]) == 0
    assert calls == [["S1", "S2"]]


def test_assemble_of_an_unchanged_project_still_assembles(tmp_path, monkeypatch, capsys):
    proj, calls = _audited_project(tmp_path, monkeypatch)
    assert cli.main(["assemble", str(proj)]) == 0
    assert calls == [["S1", "S2"]]


def test_assemble_refuses_before_rendering_when_a_dialogue_line_changed(tmp_path, monkeypatch, capsys):
    proj, calls = _audited_project(tmp_path, monkeypatch)
    _edit_manifest(proj, "S2", dialogue="a different line")
    rc = cli.main(["assemble", str(proj)])
    out = json.loads(capsys.readouterr().out)
    assert rc == 1 and out["error"] == "QC_AUDIT_STALE" and out["stale_shots"] == {"S2": "STALE_DESIGN"}
    assert "S2" in out["message"] and "S1" not in out["message"] and calls == []


def test_assemble_refuses_when_one_keyframe_byte_changed(tmp_path, monkeypatch, capsys):
    proj, calls = _audited_project(tmp_path, monkeypatch)
    kf = proj / "assets" / "KF_S1.png"
    kf.write_bytes(kf.read_bytes() + b"!")
    rc = cli.main(["assemble", str(proj)])
    out = json.loads(capsys.readouterr().out)
    assert rc == 1 and out["error"] == "QC_AUDIT_STALE" and list(out["stale_shots"]) == ["S1"] and calls == []


def test_assemble_refuses_an_audit_without_fingerprints_unless_overridden(tmp_path, monkeypatch, capsys):
    proj, calls = _audited_project(tmp_path, monkeypatch, with_fp=False)
    assert cli.main(["assemble", str(proj)]) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["error"] == "QC_AUDIT_STALE" and set(out["stale_shots"].values()) == {"NO_FINGERPRINT"} and calls == []
    assert cli.main(["assemble", str(proj), "--allow-unproven-audit"]) == 0 and calls == [["S1", "S2"]]


def test_a_hand_placed_take_the_audit_marked_unknown_assembles_as_before(tmp_path, monkeypatch, capsys):
    proj, calls = _audited_project(tmp_path, monkeypatch, with_fp=False)
    ap = proj / "qc_audit_report.json"
    audit = json.loads(ap.read_text(encoding="utf-8"))
    audit["per_shot_qc"] = {s: {"verdict": "PASS", "fingerprint": None} for s in audit["passed_clips"]}
    ap.write_text(json.dumps(audit), encoding="utf-8")
    assert cli.main(["assemble", str(proj)]) == 0 and calls == [["S1", "S2"]]
    assert "hand-placed take" in capsys.readouterr().err


def test_the_unproven_override_never_waives_a_mismatching_fingerprint(tmp_path, monkeypatch, capsys):
    proj, calls = _audited_project(tmp_path, monkeypatch)
    _edit_manifest(proj, "S1", duration_s=9)
    assert cli.main(["assemble", str(proj), "--allow-unproven-audit"]) == 1
    assert json.loads(capsys.readouterr().out)["stale_shots"] == {"S1": "STALE_DESIGN"} and calls == []


def test_a_simulate_flavoured_audit_is_not_stale(tmp_path, monkeypatch, capsys):
    proj, calls = _audited_project(tmp_path, monkeypatch)
    audit_p = proj / "qc_audit_report.json"
    audit = json.loads(audit_p.read_text(encoding="utf-8"))
    shots = json.loads((proj / "shots_manifest.json").read_text(encoding="utf-8"))["shots"]
    audit["render_fingerprints"] = {s["shot_id"]: _render_fingerprint(s, True) for s in shots}
    audit_p.write_text(json.dumps(audit), encoding="utf-8")
    assert cli.main(["assemble", str(proj)]) == 0 and calls == [["S1", "S2"]]


# ---- preprod review: scene keyframes wait while the report says keyframes_blocked ------------------------------------
def _review(w: World, blocked: bool) -> None:
    (w.muse / "PREPROD_REVIEW.json").write_text(
        json.dumps({"keyframes_blocked": blocked, "summary": {"hard_open": 1 if blocked else 0}}), encoding="utf-8")


def _sent_stills(w: World):
    return sorted(i for x in w.sent if x["wave"]["kind"] == "stills" for i in x["wave"]["ids"])


def test_an_open_review_holds_scene_keyframes_but_not_anchors(tmp_path):
    w = World(tmp_path, stills=("KF_V1", "AN1"), video=(), needs={})
    _review(w, True)
    w.go()
    assert _sent_stills(w) == ["AN1"]
    row = w.state()["stills"]["KF_V1"]
    assert row["status"] == "FLAGGED" and row["reason"].startswith("PREPROD_REVIEW_OPEN") and row["attempts"] == 0


def test_a_clear_review_sends_keyframes_as_before(tmp_path):
    w = World(tmp_path, stills=("KF_V1",), video=(), needs={})
    _review(w, False)
    w.go()
    assert _sent_stills(w) == ["KF_V1"] and w.state()["stills"]["KF_V1"]["status"] == "PASS"


def test_allow_open_review_sends_the_keyframe_and_logs_it(tmp_path):
    w = World(tmp_path, stills=("KF_V1",), video=(), needs={}, allow_open_review=True)
    _review(w, True)
    w.go()
    assert _sent_stills(w) == ["KF_V1"] and "REVIEW_OVERRIDE" in w.attention()


def test_resume_withdraws_a_planned_keyframe_wave_when_the_review_blocks(tmp_path):
    w = World(tmp_path, stills=("KF_V1",), video=(), needs={})
    _crash_before_the_runner(w)
    _review(w, True)
    w.go()
    st = w.state()
    assert not w.sent and not w.rounds and st["current"] is None
    assert st["stills"]["KF_V1"]["status"] == "FLAGGED" and st["stills"]["KF_V1"]["attempts"] == 0
    assert "REVIEW_WITHDRAWN" in w.attention()


def test_resume_stops_when_a_blocked_keyframe_wave_may_have_started(tmp_path):
    w = World(tmp_path, stills=("KF_V1",), video=(), needs={})
    rdir = _crash_before_the_runner(w)
    wid = json.loads((rdir / "plan.json").read_text(encoding="utf-8"))["waves"][0]["wave_id"]
    (rdir / "runner_state.json").write_text(
        json.dumps({"waves": {wid: {"state": "RUNNING", "attempts": 1}}}), encoding="utf-8")
    _review(w, True)
    out, code = w.go()
    assert code != 0 and out["code"] == "STOP_REVIEW_RESUME" and not w.sent and not w.rounds
    assert w.state()["current"] is not None
