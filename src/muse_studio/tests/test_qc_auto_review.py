"""qc-audit catches by itself what the agent's eyes caught in the p1_farmer_v2 benchmark (SPEED_PLAN WS-A):
D15 hard cut inside a take (window-aware trim / reject), D24 repeated line (trim before the second copy), D23 wardrobe
drift (REVIEW flag), D22 lane custody (an AMBIGUOUS / unregistered take is never selected), D19 reviewer pins on
`promote-take` (trim / allow-qc-reject / cut) that survive qc-audit re-runs.

Synthetic clips and fakes only: no provider, no ~/.afp, no film files."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

import muse_studio.cli as cli
from muse_studio.core.autoprod_orchestrator import _render_fingerprint
from muse_studio.core.film_qc_engine import QC_ENGINE_VERSION, FilmQCEngine
from muse_studio.tests.test_parallel_pool_nx6 import _seed_manifest_project
from muse_studio.tests.test_qc_audit_incremental import _counting_eval
from muse_studio.tests.test_review6_fixes import _audit, _make_batch, _shots
from studio_face import wardrobe

FFMPEG = shutil.which("ffmpeg")


def _cut(t: float) -> dict:
    return {"t": t, "bhatt": 0.5, "gray_diff": 30.0}


def _fit(cuts, trim_in, trim_out, duration=6.0, **kw):
    kw.setdefault("has_dialogue", False)
    kw.setdefault("speech_start_s", None)
    kw.setdefault("speech_end_s", None)
    kw.setdefault("min_keep_s", 2.5)
    return FilmQCEngine.fit_window_to_cuts(cuts, trim_in, trim_out, duration, **kw)


def test_engine_version_bumped():
    assert QC_ENGINE_VERSION >= "2026-11-24.6"


# ---- D15: hard cuts ------------------------------------------------------------------------------------------------
def test_cut_outside_window_is_harmless():
    assert _fit([_cut(0.5), _cut(5.8)], 1.0, 5.5)["action"] == "none"


def test_cut_inside_dialogue_window_trims_past_it_when_the_line_is_after():
    # S10 t3/t4: cut at 1.21 s, the line starts at 1.6 s
    r = _fit([_cut(1.21)], 0.0, 5.0, duration=6.0, has_dialogue=True, speech_start_s=1.6, speech_end_s=4.0)
    assert r["action"] == "trimmed" and r["trim_in"] == pytest.approx(1.31) and r["trim_out"] == 5.0
    assert r["inside"] == [1.21]


def test_cut_after_the_line_trims_the_tail_even_when_trim_in_is_already_after_speech_start():
    # settled-in / early-transition trim_in (0.6) sits after speech_start - 0.05 (0.45): the cut at 5.0 is after the line
    r = _fit([_cut(5.0)], 0.6, 6.0, duration=8.0, has_dialogue=True, speech_start_s=0.5, speech_end_s=3.0)
    assert r["action"] == "trimmed" and r["trim_in"] == pytest.approx(0.6) and r["trim_out"] == pytest.approx(4.9)
    # a cut before the line's end is still a reject, whatever trim_in is
    r2 = _fit([_cut(2.0)], 0.6, 6.0, duration=8.0, has_dialogue=True, speech_start_s=0.5, speech_end_s=3.0)
    assert r2["action"] == "reject"


def test_cut_through_the_line_rejects():
    r = _fit([_cut(2.5)], 0.0, 5.0, has_dialogue=True, speech_start_s=1.0, speech_end_s=4.0)
    assert r["action"] == "reject" and "2.50s" in r["reason"]


def test_cut_without_dialogue_keeps_longest_segment_or_rejects():
    ok = _fit([_cut(1.0)], 0.0, 4.0, duration=7.0)
    assert ok["action"] == "trimmed" and ok["trim_in"] == pytest.approx(1.1) and ok["trim_out"] - ok["trim_in"] >= 2.5
    bad = _fit([_cut(1.0), _cut(2.0), _cut(3.0)], 0.0, 4.0, duration=4.0)
    assert bad["action"] == "reject"


@pytest.mark.skipif(FFMPEG is None, reason="ffmpeg not installed")
def test_detect_hard_cuts_on_synthetic_clip(tmp_path: Path):
    def make(path: Path, *segments):
        cmd = [FFMPEG, "-v", "error", "-y"]
        for colour, d in segments:
            cmd += ["-f", "lavfi", "-i", f"color=c={colour}:s=320x180:d={d}:r=24"]
        cmd += ["-filter_complex", f"concat=n={len(segments)}:v=1:a=0", "-pix_fmt", "yuv420p", str(path)]
        subprocess.run(cmd, check=True)

    cut_clip, plain = tmp_path / "cut.mp4", tmp_path / "plain.mp4"
    make(cut_clip, ("red", 1.2), ("blue", 2.8))
    make(plain, ("red", 4.0))
    found = FilmQCEngine.detect_hard_cuts(cut_clip)["cuts"]
    assert len(found) == 1 and found[0]["t"] == pytest.approx(1.208, abs=0.05)
    assert FilmQCEngine.detect_hard_cuts(plain)["cuts"] == []


# ---- D24: repeated line --------------------------------------------------------------------------------------------
def _words(*items):
    return [{"word": w, "start": s, "end": e} for w, s, e in items]


def test_repeated_short_line_found_with_second_copy_start():
    words = _words(("Run", 1.0, 1.3), ("now", 1.3, 1.7), ("Run", 2.6, 2.9), ("now", 2.9, 3.3))
    r = FilmQCEngine.find_repeated_copy(words, "Run now")
    assert r and r["first_end_s"] == pytest.approx(1.7) and r["second_start_s"] == pytest.approx(2.6)


def test_script_repeat_and_single_copy_are_not_flagged():
    twice = _words(("no", 1.0, 1.2), ("no", 1.3, 1.5))
    assert FilmQCEngine.find_repeated_copy(twice, "no no") is None
    once = _words(("Run", 1.0, 1.3), ("now", 1.3, 1.7))
    assert FilmQCEngine.find_repeated_copy(once, "Run now") is None


def test_repeated_ngram_in_long_line():
    exp = "we leave at dawn and we do not come back"
    words = _words(("we", 0.5, 0.6), ("leave", 0.6, 0.9), ("at", 0.9, 1.0), ("dawn", 1.0, 1.4),
                   ("we", 2.2, 2.3), ("leave", 2.3, 2.6), ("at", 2.6, 2.7), ("dawn", 2.7, 3.1))
    r = FilmQCEngine.find_repeated_copy(words, exp)
    assert r and r["second_start_s"] == pytest.approx(2.2)


def test_repeat_covers_line_tells_whole_line_twice_from_a_mid_line_stutter():
    exp = "we leave at dawn and we do not come back"
    stutter = _words(("we", 0.5, 0.6), ("leave", 0.6, 0.9), ("at", 0.9, 1.0), ("dawn", 1.0, 1.4),
                     ("we", 2.2, 2.3), ("leave", 2.3, 2.6), ("at", 2.6, 2.7), ("dawn", 2.7, 3.1))
    assert FilmQCEngine.find_repeated_copy(stutter, exp)["covers_line"] < FilmQCEngine.REPEAT_COVER_MIN
    exp8 = "we leave at dawn and do not return"
    whole = [("we", 0.5), ("leave", 0.8), ("at", 1.1), ("dawn", 1.4), ("and", 1.7), ("do", 2.0), ("not", 2.3), ("return", 2.6)]
    twice = _words(*[(w, t, t + 0.25) for w, t in whole], *[(w, t + 4.0, t + 4.25) for w, t in whole])
    r = FilmQCEngine.find_repeated_copy(twice, exp8)
    assert r and r["covers_line"] >= FilmQCEngine.REPEAT_COVER_MIN and r["second_start_s"] == pytest.approx(4.5)


# ---- D23: wardrobe ---------------------------------------------------------------------------------------------------
def _samples(labs, track=0, step=0.5, t0=0.25):
    return [{"t": t0 + i * step, "track": track, "lab": list(lab)} for i, lab in enumerate(labs)]


def test_wardrobe_flags_sustained_chroma_shift_but_not_lightness_or_single_blips():
    dark = (19.0, -2.0, -2.0)
    drift = {"samples": _samples([dark] * 6 + [(15.0, 5.0, 5.0), (19.0, 11.0, 7.0), (15.0, 10.0, 6.0)])}
    res = wardrobe.judge(drift)
    assert res["status"] == "REVIEW" and res["drift_start_s"] == pytest.approx(3.75) and res["last_clean_s"] == pytest.approx(3.25)
    lighting = {"samples": _samples([dark] * 4 + [(30.0, -2.0, -2.0)] * 4)}      # lightness only
    assert wardrobe.judge(lighting)["status"] == "PASS"
    blip = {"samples": _samples([dark] * 4 + [(19.0, 15.0, 9.0)] + [dark] * 4)}  # one sample only
    assert wardrobe.judge(blip)["status"] == "PASS"


def test_wardrobe_judges_only_the_kept_window_and_per_track():
    dark = (19.0, -2.0, -2.0)
    s = _samples([dark] * 6 + [(19.0, 12.0, 8.0)] * 3)
    assert wardrobe.judge({"samples": s}, from_s=0.0, to_s=3.25)["status"] == "PASS"   # drift is after the window
    two = _samples([dark] * 3) + _samples([(19.0, 12.0, 8.0)] * 3, track=1, t0=1.75)  # another person: new track
    assert wardrobe.judge({"samples": two})["status"] == "PASS"
    assert wardrobe.judge({"samples": []})["status"] == "NOT_RUN"


def test_wardrobe_track_samples_with_fake_faces():
    frames = [(0.25 + i * 0.5, i) for i in range(5)]
    faces = lambda f: [{"hr": 0.3, "score": 0.9, "box": (100.0, 80.0, 50.0)}]
    out = wardrobe.track_samples(frames, faces, lambda frame, face: (20.0, float(frame), 0.0))
    assert [o["track"] for o in out] == [0] * 5 and out[-1]["lab"][1] == 4.0
    jump = wardrobe.track_samples(frames[:2], lambda f: [{"hr": 0.3, "score": 0.9, "box": (100.0 + 400 * f, 80.0, 50.0)}],
                                  lambda frame, face: (20.0, 0.0, 0.0))
    assert [o["track"] for o in jump] == [0, 1]


# ---- D22: lane custody ----------------------------------------------------------------------------------------------
def _lane(proj: Path, bid: str, shot: str, custody: str, **extra):
    jdir = proj / "jobs" / bid
    jdir.mkdir(parents=True, exist_ok=True)
    child = {"slot_id": shot, "custody": custody, "reason": extra.pop("reason", "x"), **extra}
    (jdir / "lane_result.json").write_text(json.dumps({"children": [child]}), encoding="utf-8")


def _two_takes(tmp_path: Path):
    """One shot, two current-design batch takes: A1 (batch POOL_A) and A2 (batch POOL_B)."""
    proj = _seed_manifest_project(tmp_path / "proj", num_shots=1)
    sid, shot = next(iter(_shots(proj).items()))
    fp = _render_fingerprint(shot, False)
    c1 = _make_batch(proj, "POOL_A_R01_B01", sid, b"A1", fingerprint=fp)
    c2 = _make_batch(proj, "POOL_B_R01_B01", sid, b"A2", fingerprint=fp)
    return proj, sid, c1, c2


def _audit_run(proj: Path, capsys) -> dict:
    assert cli.main(["qc-audit", str(proj)]) == 0
    capsys.readouterr()
    return _audit(proj)


def test_custody_block_rules(tmp_path: Path):
    proj, sid, c1, c2 = _two_takes(tmp_path)
    assert cli._lane_custody_block(proj, c1, sid) is None                       # legacy batch: no lane record
    _lane(proj, "POOL_A_R01_B01", sid, "RESULT")
    assert cli._lane_custody_block(proj, c1, sid) is None
    _lane(proj, "POOL_A_R01_B01", sid, "AMBIGUOUS", reason="BATCH_ID_MISMATCH")
    assert "AMBIGUOUS" in cli._lane_custody_block(proj, c1, sid)
    _lane(proj, "POOL_A_R01_B01", sid, "RESULT", ineligible_reason="DESIGN_CHANGED")
    assert "DESIGN_CHANGED" in cli._lane_custody_block(proj, c1, sid)
    _lane(proj, "POOL_A_R01_B01", sid, "RESULT")
    (proj / "jobs" / "POOL_A_R01_B01" / "unconfirmed_submissions.json").write_text(
        json.dumps({"entries": [{"shot_id": sid, "status": "UNCONFIRMED", "result_eligible": False}]}), encoding="utf-8")
    assert "UNCONFIRMED" in cli._lane_custody_block(proj, c1, sid)
    (proj / "jobs" / "POOL_A_R01_B01" / "lane_result.json").write_text("{not json", encoding="utf-8")
    assert "unreadable" in cli._lane_custody_block(proj, c1, sid)               # fail closed


def test_audit_never_keeps_an_ambiguous_take_even_when_it_scores_best(tmp_path: Path, monkeypatch, capsys):
    proj, sid, c1, c2 = _two_takes(tmp_path)
    calls = _counting_eval(monkeypatch, {"A1": 95.0, "A2": 60.0})
    _lane(proj, "POOL_A_R01_B01", sid, "AMBIGUOUS", reason="BATCH_ID_MISMATCH")   # the better take is unregistered
    _lane(proj, "POOL_B_R01_B01", sid, "RESULT")
    rep = _audit_run(proj, capsys)
    assert [t for t, _ in calls] == ["A2"], "the ambiguous take must not even be evaluated"
    rec = rep["per_shot_qc"][sid]
    assert rec["verdict"] == "PASS" and Path(rec["clip_path"]) == c2
    assert [e["batch_id"] for e in rec["lane_custody_excluded"]] == ["POOL_A_R01_B01"]
    assert Path(rep["passed_clips"][sid]).read_bytes()[:2] == b"A2"


def test_audit_with_only_ambiguous_takes_keeps_nothing(tmp_path: Path, monkeypatch, capsys):
    proj, sid, c1, c2 = _two_takes(tmp_path)
    _counting_eval(monkeypatch, {"A1": 95.0, "A2": 60.0})
    rep = _audit_run(proj, capsys)
    assert sid in rep["passed_clips"]
    _lane(proj, "POOL_A_R01_B01", sid, "AMBIGUOUS")
    _lane(proj, "POOL_B_R01_B01", sid, "FAILED_TERMINAL")
    rep = _audit_run(proj, capsys)
    assert sid not in rep["passed_clips"] and not (proj / "verified_clips" / f"{sid}.mp4").exists()
    assert [f["reason"] for f in rep["failed_or_missing"]] == ["LANE_CUSTODY_AMBIGUOUS"]
    assert rep["per_shot_qc"][sid]["defect_code"] == "LANE_CUSTODY_AMBIGUOUS"


def test_promote_take_refuses_a_take_without_lane_custody(tmp_path: Path, monkeypatch, capsys):
    proj, sid, c1, c2 = _two_takes(tmp_path)
    _counting_eval(monkeypatch, {"A1": 95.0, "A2": 60.0})
    _audit_run(proj, capsys)
    _lane(proj, "POOL_B_R01_B01", sid, "AMBIGUOUS")
    assert cli.main(["promote-take", str(proj), sid, str(c2)]) == 1
    assert json.loads(capsys.readouterr().out)["error"] == "LANE_CUSTODY_AMBIGUOUS"


# ---- D19: promote-take pins ---------------------------------------------------------------------------------------------
def _stub_probe(monkeypatch, duration=6.0):
    monkeypatch.setattr(FilmQCEngine, "probe_clip", staticmethod(lambda p: ({"duration": duration}, None)))


def _eval_with_trim(monkeypatch, scores, rejected=()):
    def fake(clip_path, shot_spec=None, min_duration_s=3.0, strip_output_path=None, **kw):
        tag = Path(clip_path).read_bytes()[:8].rstrip(b"\x00").decode()
        bad = tag in rejected
        return {"verdict": "REJECT" if bad else "PASS", "defects": ["DEFECT_HARD_CUT: x"] if bad else [],
                "metrics": {"quality_score": scores.get(tag, 50.0),
                            "trim_window": {"trim_in_s": 0.0, "trim_out_s": 5.0, "trimmed_duration_s": 5.0}}}
    monkeypatch.setattr(FilmQCEngine, "evaluate_generated_clip", staticmethod(fake))
    monkeypatch.setattr(FilmQCEngine, "get_whisper_model", classmethod(lambda cls, *a, **k: None))


def test_override_needs_a_reason(tmp_path: Path, monkeypatch, capsys):
    proj, sid, c1, c2 = _two_takes(tmp_path)
    _eval_with_trim(monkeypatch, {"A1": 80.0, "A2": 60.0})
    _audit_run(proj, capsys)
    for argv in (["--cut"], [str(c2), "--trim-in", "1.3"], [str(c2), "--allow-qc-reject"]):
        assert cli.main(["promote-take", str(proj), sid, *argv]) == 1
        assert json.loads(capsys.readouterr().out)["error"] == "WHY_REQUIRED"


def test_trim_pin_replaces_trim_window_and_survives_audit(tmp_path: Path, monkeypatch, capsys):
    proj, sid, c1, c2 = _two_takes(tmp_path)
    _eval_with_trim(monkeypatch, {"A1": 80.0, "A2": 60.0})
    _stub_probe(monkeypatch, 6.0)
    _audit_run(proj, capsys)
    assert cli.main(["promote-take", str(proj), sid, str(c2), "--trim-in", "1.3", "--why", "cut at 1.21"]) == 0
    capsys.readouterr()
    for _ in range(2):                                    # the pin must survive repeated audits (cached and not)
        rep = _audit_run(proj, capsys)
        rec = rep["per_shot_qc"][sid]
        assert rec["selected_by"] == "promote-take" and Path(rec["clip_path"]) == c2
        tw = rec["metrics"]["trim_window"]
        assert (tw["trim_in_s"], tw["trim_out_s"], tw["trimmed_duration_s"]) == (1.3, 5.0, 3.7)
        assert tw["override"] == "promote-take" and rec["pin"]["why"] == "cut at 1.21"
    assert cli.main(["promote-take", str(proj), sid, str(c2), "--trim-in", "5.5", "--why", "too short"]) == 1
    assert json.loads(capsys.readouterr().out)["error"] == "TRIM_INVALID"
    assert cli.main(["promote-take", str(proj), sid, str(c2), "--trim-in", "nan", "--why", "nan trim"]) == 1
    assert json.loads(capsys.readouterr().out)["error"] == "TRIM_INVALID"      # NaN passes plain comparisons


def test_allow_qc_reject_pin_keeps_a_rejected_take_and_records_the_engine_verdict(tmp_path: Path, monkeypatch, capsys):
    proj, sid, c1, c2 = _two_takes(tmp_path)
    _eval_with_trim(monkeypatch, {"A1": 80.0, "A2": 60.0}, rejected=("A2",))
    _stub_probe(monkeypatch, 6.0)
    _audit_run(proj, capsys)
    assert cli.main(["promote-take", str(proj), sid, str(c2)]) == 1                   # plain promote still PASS-only
    assert json.loads(capsys.readouterr().out)["error"] == "TAKE_NOT_PASSING"
    assert cli.main(["promote-take", str(proj), sid, str(c2), "--allow-qc-reject", "--trim-in", "1.3",
                     "--why", "watched it: only the head cuts"]) == 0
    capsys.readouterr()
    rep = _audit_run(proj, capsys)
    rec = rep["per_shot_qc"][sid]
    assert rec["verdict"] == "PASS" and rec["qc_verdict"] == "REJECT" and rec["pin"]["allow_qc_reject"] is True
    assert Path(rep["passed_clips"][sid]).read_bytes()[:2] == b"A2" and rec["metrics"]["trim_window"]["trim_in_s"] == 1.3


def test_cut_pin_drops_the_shot_and_survives_audit(tmp_path: Path, monkeypatch, capsys):
    proj, sid, c1, c2 = _two_takes(tmp_path)
    _eval_with_trim(monkeypatch, {"A1": 80.0, "A2": 60.0})
    _audit_run(proj, capsys)
    assert (proj / "verified_clips" / f"{sid}.mp4").exists()
    assert cli.main(["promote-take", str(proj), sid, "--cut", "--why", "no cover for the reaction"]) == 0
    capsys.readouterr()
    rep = _audit(proj)
    assert sid not in rep["passed_clips"] and rep["failed_or_missing"][0]["reason"] == "CUT_OVERRIDE"
    assert not (proj / "verified_clips" / f"{sid}.mp4").exists()
    rep = _audit_run(proj, capsys)                                                    # a re-audit must not bring it back
    assert sid not in rep["passed_clips"] and rep["per_shot_qc"][sid]["verdict"] == "CUT"
    assert not (proj / "verified_clips" / f"{sid}.mp4").exists()
    assert cli.main(["promote-take", str(proj), sid, str(c1)]) == 0                   # a plain promote undoes the cut
    capsys.readouterr()
    rep = _audit_run(proj, capsys)
    assert sid in rep["passed_clips"]


def test_review_flags_list_only_kept_takes_with_engine_warnings(tmp_path: Path, monkeypatch, capsys):
    proj, sid, c1, c2 = _two_takes(tmp_path)

    def fake(clip_path, shot_spec=None, min_duration_s=3.0, strip_output_path=None, **kw):
        tag = Path(clip_path).read_bytes()[:8].rstrip(b"\x00").decode()
        warns = ["HARD_CUT_TRIMMED: cut at 1.21s", "WARDROBE_DRIFT_REVIEW: shirt", "OTHER: ignored"] if tag == "A1" else []
        return {"verdict": "PASS", "defects": [], "warnings": warns,
                "metrics": {"quality_score": 90.0 if tag == "A1" else 50.0}}
    monkeypatch.setattr(FilmQCEngine, "evaluate_generated_clip", staticmethod(fake))
    rep = _audit_run(proj, capsys)
    assert rep["review_flags"] == {sid: ["HARD_CUT_TRIMMED", "WARDROBE_DRIFT_REVIEW"]}


def test_wardrobe_ignores_samples_where_the_pose_changed():
    dark = (19.0, -2.0, -2.0)
    skin = (35.0, 8.0, 10.0)
    base = [100.0, 100.0, 100.0]
    s = [{"t": 0.25 + i * 0.5, "track": 0, "lab": list(dark), "box": base} for i in range(4)]
    leaning = [{"t": 2.25 + i * 0.5, "track": 0, "lab": list(skin), "box": [150.0, 100.0, 100.0]} for i in range(4)]
    assert wardrobe.judge({"samples": s + leaning})["status"] == "PASS"          # face moved 0.5 h: pose, not clothing
    shrunk = [{"t": 2.25 + i * 0.5, "track": 0, "lab": list(skin), "box": [100.0, 100.0, 70.0]} for i in range(4)]
    assert wardrobe.judge({"samples": s + shrunk})["status"] == "PASS"           # face height 0.7 of baseline
    same = [{"t": 2.25 + i * 0.5, "track": 0, "lab": list(skin), "box": [110.0, 100.0, 98.0]} for i in range(4)]
    assert wardrobe.judge({"samples": s + same})["status"] == "REVIEW"           # same pose, new colour: clothing


def test_choose_best_result_prefers_a_clean_take_over_an_inconclusive_small_face_take():
    def res(score, warn):
        return {"verdict": "PASS", "defects": [], "warnings": warn, "metrics": {"quality_score": score}}
    inc = res(90.0, ["FACE_IDENTITY_INCONCLUSIVE_SMALL_FACE: CHAR_ANDRE ..."])
    clean = res(88.0, [])
    path, chosen, _ = FilmQCEngine.choose_best_result([(Path("a.mp4"), inc), (Path("b.mp4"), clean)], {})
    assert path == Path("b.mp4")
    path, chosen, _ = FilmQCEngine.choose_best_result([(Path("a.mp4"), inc), (Path("b.mp4"), res(70.0, []))], {})
    assert path == Path("b.mp4")                                    # clean wins even with a lower score
    path, chosen, _ = FilmQCEngine.choose_best_result([(Path("a.mp4"), inc)], {})
    assert path == Path("a.mp4")                                    # only an inconclusive take: still kept for review
