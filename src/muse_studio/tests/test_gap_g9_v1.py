"""G9 (``world_rules.gap_g9_v1``): temporal object consistency on the used window of a kept take (lessons L88).

farmer25_s3: a ladder popped in (S043), a letter lifted by itself (S002), a loose arm (S045), a dog changed breed and
colour (S046) inside FilmQC-PASS clips. Fixture frames are a few 256x144 JPEGs cut from those takes; everything else is
synthetic. No models, no network, no VLM (the second-opinion runner is a fake)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

cv2 = pytest.importorskip("cv2")
np = pytest.importorskip("numpy")

from muse_studio import cli as CLI  # noqa: E402
from studio_face import temporal_objects as TO  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "gap_g9"


def _fixture(name):
    files = sorted(FIX.glob(f"{name}_*.jpg"))
    assert len(files) >= 6, name
    return [float(f.stem.rsplit("_", 1)[1]) for f in files], [cv2.imread(str(f)) for f in files]


# ---- flag -----------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("value, on", [(True, True), ("true", False), (1, False), (None, False)])
def test_flag_is_json_true_only(value, on):
    assert TO.enabled({"world_rules": {"gap_g9_v1": value}}) is on
    assert TO.enabled({}) is False and TO.enabled(None) is False


# ---- real s3 fixture frames -----------------------------------------------------------------------------------------
def test_s043_ladder_pop_is_review_required():
    times, frames = _fixture("s043_pop")
    res, _ = TO.residual_series(frames)
    events = TO.residual_events(times, res)
    assert [(e["code"], e["level"]) for e in events] == [(TO.POP_CODE, TO.REVIEW)]
    assert events[0]["t_start"] == pytest.approx(0.75) and events[0]["t_end"] == pytest.approx(0.833)


def test_s043_quiet_span_has_no_event():
    times, frames = _fixture("s043_quiet")
    res, mags = TO.residual_series(frames)
    assert TO.residual_events(times, res) == []
    assert max(mags) <= TO.STATIC_CAMERA_PX


def test_s002_shot_turning_into_letter_is_a_burst():
    times, frames = _fixture("s002_burst")
    res, _ = TO.residual_series(frames)
    codes = {(e["code"], e["level"]) for e in TO.residual_events(times, res)}
    assert (TO.BURST_CODE, TO.REVIEW) in codes


# ---- pure judging on synthetic series --------------------------------------------------------------------------------
def _analysis(res, tracks=(), mag=0.2, fps=12.0):
    times = [i / fps for i in range(len(res) + 1)]
    return {"times": times, "residual": list(res), "flow_median": [mag] * len(res), "tracks": list(tracks)}


def test_sustained_motion_is_not_a_pop_but_small_isolated_change_is_warn():
    assert TO.residual_events([0, 1, 2, 3, 4, 5], [0.006, 0.007, 0.006, 0.007, 0.006]) == []
    ev = TO.residual_events([0, 1, 2, 3, 4], [0.0, 0.0, 0.005, 0.0])
    assert [(e["code"], e["level"]) for e in ev] == [(TO.POP_CODE, TO.WARN)]


def test_burst_levels():
    assert [e["level"] for e in TO.residual_events(list(range(6)), [0.035, 0.035, 0.035, 0.0, 0.0])] == [TO.WARN]
    assert [e["level"] for e in TO.residual_events(list(range(6)), [0.05, 0.06, 0.05, 0.0, 0.0])] == [TO.REVIEW]


def _track(t0, t1, ab0, ab1, area0=0.01, area1=0.01, fps=12.0):
    n = int(round((t1 - t0) * fps)) + 1
    out = []
    for i in range(n):
        f = i / (n - 1)
        out.append({"t": t0 + i / fps, "L": 50.0, "a": ab0[0] + (ab1[0] - ab0[0]) * f,
                    "b": ab0[1] + (ab1[1] - ab0[1]) * f, "area": area0 + (area1 - area0) * f, "box": [0, 0, 4, 4]})
    return {"samples": out}


def test_morph_dog_changes_colour_while_it_grows():
    tr = _track(1.9, 3.4, (128, 127), (140, 146), area0=0.005, area1=0.016)   # S046-like: black dog -> brown boxer
    ev = TO.morph_events([tr])
    assert [(e["code"], e["level"]) for e in ev] == [(TO.MORPH_CODE, TO.WARN)]
    assert TO.morph_events([_track(1.0, 3.0, (128, 127), (160, 150))])[0]["level"] == TO.REVIEW


def test_morph_ignores_short_tracks_stable_colour_and_size_jumps():
    assert TO.morph_events([_track(1.0, 1.6, (128, 127), (160, 160))]) == []          # < TRACK_MIN_S
    assert TO.morph_events([_track(0.0, 3.0, (128, 127), (131, 130))]) == []          # lighting-scale drift
    assert TO.morph_events([_track(0.0, 3.0, (128, 127), (160, 160), 0.002, 0.05)]) == []  # not one object


def test_judge_statuses_never_pass():
    clean = TO.judge(_analysis([0.0] * 40), (0.0, 3.0))
    assert clean["status"] == TO.NO_SIGNAL and clean["trim_candidate"] is None
    assert "PASS" not in json.dumps(clean)
    assert TO.judge(None, (0.0, 3.0))["status"] == TO.UNKNOWN
    moving = TO.judge(_analysis([0.0] * 40, mag=4.0), (0.0, 3.0))
    assert moving["status"] == TO.UNKNOWN and moving["morph_checked"] is False


def test_morph_not_judged_on_moving_camera_but_pop_still_is():
    res = [0.0] * 40
    res[9] = 0.012
    tr = _track(0.5, 3.0, (128, 127), (160, 150))
    out = TO.judge(_analysis(res, [tr], mag=4.0), (0.0, 3.0))
    assert out["status"] == TO.REVIEW and {e["code"] for e in out["events"]} == {TO.POP_CODE}


def test_pop_in_window_proposes_nearest_clean_trim_of_same_length():
    res = [0.0] * 119                    # 10 s at 12 fps
    res[9] = 0.0105                      # pair 0.75 -> 0.83 s, as S043
    out = TO.judge(_analysis(res), (0.0, 3.5), duration=10.0)
    assert out["status"] == TO.REVIEW and out["origin"] == TO.ORIGIN
    cand = out["trim_candidate"]
    assert cand["trim_out_s"] - cand["trim_in_s"] == pytest.approx(3.5, abs=1e-3)
    assert 0.83 <= cand["trim_in_s"] <= 1.2
    assert TO.judge(_analysis(res), (2.0, 5.5), duration=10.0)["status"] == TO.NO_SIGNAL


def test_event_window_margin():
    assert TO._in_window({"t_start": 3.55, "t_end": 3.6}, (0.0, 3.5))
    assert not TO._in_window({"t_start": 3.9, "t_end": 4.0}, (0.0, 3.5))


def test_sheet_times_keep_both_sides_of_an_event():
    ts = TO.sheet_times((0.0, 3.5), [{"t_start": 0.75, "t_end": 0.833}])
    assert len(ts) == 16 and 0.75 in ts and 0.833 in ts and ts[0] == 0.0 and ts[-1] == 3.5


# ---- second opinion (fake runner) ------------------------------------------------------------------------------------
def _clip(path: Path, pop_at: float = 1.5, seconds: float = 3.0):
    """Static textured scene; a bright square appears at ``pop_at`` and stays (a pop-in)."""
    rng = np.random.default_rng(7)
    base = cv2.GaussianBlur(rng.integers(0, 255, (144, 256, 3), dtype=np.uint8), (0, 0), 3)
    wr = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 24.0, (256, 144))
    for i in range(int(seconds * 24)):
        f = base.copy()
        if i / 24.0 >= pop_at:
            cv2.rectangle(f, (150, 40), (200, 110), (240, 240, 240), -1)
        wr.write(f)
    wr.release()
    return path


@pytest.fixture()
def popclip(tmp_path):
    return _clip(tmp_path / "pop.mp4")


def test_check_take_writes_sheet_and_runner_can_only_escalate(tmp_path, popclip):
    seen = []

    def yes(prompt, images):
        seen.append((prompt, images))
        return 'ok {"defect": true, "times_s": [1.5], "what": "white box appears"}'

    out = TO.check_take(popclip, (0.0, 3.0), sheet_path=tmp_path / "s.jpg", runner=yes, duration=3.0)
    assert out["status"] == TO.REVIEW
    assert any(abs(e["t_end"] - 1.5) < 0.1 for e in out["events"])
    sheet = cv2.imread(out["sheet"])
    assert sheet.shape[1] <= 1280 and seen and seen[0][1] == [Path(out["sheet"])]

    analysis = TO.analyse_clip(popclip)
    warn = dict(analysis, residual=[min(r, 0.005) for r in analysis["residual"]])   # force a WARN-level pop
    base = TO.check_take(popclip, (0.0, 3.0), sheet_path=tmp_path / "w.jpg", analysis=warn)
    assert base["status"] == TO.WARN
    up = TO.check_take(popclip, (0.0, 3.0), sheet_path=tmp_path / "w.jpg", analysis=warn, runner=yes)
    assert up["status"] == TO.REVIEW and up["escalated_by"] == "second_opinion"
    for reply in ('{"defect": false}', "no json", RuntimeError("down")):
        def runner(prompt, images, reply=reply):
            if isinstance(reply, Exception):
                raise reply
            return reply
        kept = TO.check_take(popclip, (0.0, 3.0), sheet_path=tmp_path / "w.jpg", analysis=warn, runner=runner)
        assert kept["status"] == TO.WARN


# ---- project / CLI ---------------------------------------------------------------------------------------------------
def _project(tmp_path, clip, flag):
    pdir = tmp_path / "proj"
    pdir.mkdir()
    (pdir / "shots_manifest.json").write_text(json.dumps({"shots": [{"shot_id": "S001"}]}), encoding="utf-8")
    bible = {"world_rules": {"gap_g9_v1": True}} if flag else {"world_rules": {}}
    (pdir / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    audit = {"passed_clips": {"S001": str(clip)},
             "per_shot_qc": {"S001": {"verdict": "PASS", "metrics": {
                 "probe": {"duration": 3.0}, "trim_window": {"trim_in_s": 0.0, "trim_out_s": 3.0}}}}}
    (pdir / "qc_audit_report.json").write_text(json.dumps(audit), encoding="utf-8")
    return pdir


def _snapshot(root: Path):
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def test_flag_off_golden_writes_nothing(tmp_path, popclip, capsys):
    pdir = _project(tmp_path, popclip, flag=False)
    before = _snapshot(tmp_path)
    assert CLI.main(["temporal-check", str(pdir)]) == 0
    assert json.loads(capsys.readouterr().out) == {"enabled": False, "flag": "gap_g9_v1"}
    assert _snapshot(tmp_path) == before


def test_flag_on_cli_reports_and_holds(tmp_path, popclip, capsys):
    pdir = _project(tmp_path, popclip, flag=True)
    assert CLI.main(["temporal-check", str(pdir)]) == 1
    printed = json.loads(capsys.readouterr().out)
    assert printed["needs_review"] == ["S001"]
    report = json.loads((pdir / TO.REPORT_FILE).read_text(encoding="utf-8"))
    assert report["shots"]["S001"]["status"] == TO.REVIEW
    assert (pdir / TO.SHEET_DIR / "S001_window.jpg").is_file()
    assert TO.blocking(report) == ["S001"]


def test_used_window_reads_trim_window_else_whole_clip():
    assert TO.used_window({"metrics": {"trim_window": {"trim_in_s": 0.8, "trim_out_s": 4.3}}}, 10.0) == (0.8, 4.3)
    assert TO.used_window({}, 10.0) == (0.0, 10.0)
    assert TO.used_window({"metrics": {"probe": {"duration": 6.0}}}, None) == (0.0, 6.0)
