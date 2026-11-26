"""WP-L (world_rules.cut_review_v1): the trim window of a scene-turn line keeps the reaction after it."""
import json
import subprocess

import pytest

from muse_studio.core import director_wiring
from muse_studio.core.film_qc_engine import FilmQCEngine
from muse_studio.core.video_processor import VideoProcessor

LINE = "I never wanted you to leave."


@pytest.fixture(scope="module")
def clip(tmp_path_factory):
    path = tmp_path_factory.mktemp("wpl") / "turn.mp4"   # moving picture with sound: the take passes QC
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=24:duration=10",
                    "-f", "lavfi", "-i", "sine=frequency=220:duration=10", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-shortest", str(path)], check=True)
    return path


def _evaluate(monkeypatch, clip, *, pauses=(), cuts=(), cut_error=False, **extra):
    def fake_asr(cls, clip_path, expected):
        return {"passed": True, "wer": 0.0, "words": [], "pauses": list(pauses),
                "speech_start_s": 2.0, "speech_end_s": 4.0}

    def fake_cuts(path):
        if cut_error:
            raise OSError("no decode")
        return {"cuts": [{"t": t} for t in cuts], "fps": 24.0, "frames": 240}

    monkeypatch.setattr(FilmQCEngine, "verify_native_dialogue", classmethod(fake_asr))
    monkeypatch.setattr(FilmQCEngine, "detect_hard_cuts", staticmethod(fake_cuts))
    spec = {"id": "S1", "dialogue": LINE, "audio_mode": "NATIVE_DIALOGUE", "duration_s": 10.0, **extra}
    return FilmQCEngine.evaluate_generated_clip(clip, spec, min_duration_s=2.0)


def test_turn_line_window_ends_after_the_reaction(monkeypatch, clip):
    plain = _evaluate(monkeypatch, clip)
    assert plain["verdict"] != "REJECT", plain["defects"]
    turn = _evaluate(monkeypatch, clip, reaction_tail_s=FilmQCEngine.REACTION_TAIL_S)
    assert plain["metrics"]["trim_window"]["trim_out_s"] == pytest.approx(4.6)       # speech end + 0.60, unchanged
    assert "reaction_tail" not in plain["metrics"]
    window = turn["metrics"]["trim_window"]
    assert window["trim_out_s"] == pytest.approx(6.0)                                # speech end + 2.0
    assert window["trim_in_s"] == plain["metrics"]["trim_window"]["trim_in_s"]
    assert window["trimmed_duration_s"] == pytest.approx(6.0 - window["trim_in_s"])
    assert turn["metrics"]["reaction_tail"] == {"base_trim_out_s": 4.6, "trim_out_s": 6.0}
    assert (turn["verdict"], turn["defects"], turn["warnings"]) == (plain["verdict"], plain["defects"], plain["warnings"])


@pytest.mark.parametrize("kwargs, expected", [
    ({"cuts": (5.3,)}, 5.2),                                          # stops before a hard cut in the tail
    ({"pauses": ({"start": 4.0, "end": 5.9},)}, 5.75),                # stops before words the ASR check dropped
    ({"cut_error": True}, 4.6),                                       # cuts unknown: never extended
])
def test_tail_stops_at_footage_that_is_not_clean(monkeypatch, clip, kwargs, expected):
    res = _evaluate(monkeypatch, clip, reaction_tail_s=2.0, **kwargs)
    assert res["metrics"]["trim_window"]["trim_out_s"] == pytest.approx(expected)


def test_rejected_take_is_not_extended(monkeypatch, tmp_path):
    frozen = tmp_path / "frozen.mp4"
    VideoProcessor.create_synthetic_test_clip(frozen, duration_s=10.0, text="QC")
    res = _evaluate(monkeypatch, frozen, reaction_tail_s=2.0)
    assert res["verdict"] == "REJECT" and "reaction_tail" not in res["metrics"]
    assert res["metrics"]["trim_window"]["trim_out_s"] == pytest.approx(4.6)


@pytest.mark.parametrize("later, hint, expected", [
    ("PASS", None, 6.0),
    ("PASS", 6.4, 6.0),          # drift starts after the longer window
    ("PASS", 5.2, 4.6),          # drift starts inside it
    ("REJECT", None, 4.6),       # the longer window would change the verdict
])
def test_tail_never_changes_the_face_verdict(monkeypatch, clip, later, hint, expected):
    from studio_face import face_identity as fid

    raw = {"status": "PASS", "characters": {"CHAR_A": {"status": "PASS", "samples": []}}}

    def fake_rejudge(result, *, needed_s, from_s=None):
        if needed_s <= 5.0:
            return dict(result, needed_s=needed_s)
        out = dict(result, status=later, needed_s=needed_s)
        if hint is not None:
            out["suggested_trim_out_s"] = hint
        return out

    monkeypatch.setattr(fid, "run_gate", lambda path, ctx: dict(raw))
    monkeypatch.setattr(fid, "rejudge", fake_rejudge)
    res = _evaluate(monkeypatch, clip, reaction_tail_s=2.0, face_gate={})
    assert res["metrics"]["trim_window"]["trim_out_s"] == pytest.approx(expected)
    assert res["metrics"]["face_identity"]["status"] == "PASS"
    assert not any("FACE" in d for d in res["defects"])


def test_limits():
    def out(trim_out=4.6, **kw):
        base = {"speech_end_s": 4.0, "tail_s": 2.0, "duration": 10.0, "caps": (), "cuts": [], "pauses": []}
        return FilmQCEngine.reaction_tail_out_s(trim_out, **{**base, **kw})

    assert out() == 6.0
    assert out(duration=5.0) == 5.0
    assert out(caps=(None, 5.1, None)) == 5.1                        # hand spike / repeated line / face drift caps
    assert out(caps=(4.2,)) == 4.6                                   # never shorter than the base window
    assert out(cuts=[{"t": 1.0}]) == 6.0                             # a cut before the window does not matter
    assert out(cuts=[{"t": 4.6}]) == 4.6                             # a cut right at the base end: no extension
    assert out(cuts=[{"t": 4.6 - 0.05}]) == 4.6                      # the boundary the cut-in-window gate skips
    assert out(pauses=[{"start": 2.5, "end": 3.8}]) == 6.0           # a pause inside the line does not matter
    assert out(trim_out=6.5) == 6.5


# ---- which shots are marked ------------------------------------------------------------------------------------------
BEATS = [
    {"beat_id": "B1", "dialogue": "Hello there."},
    {"beat_id": "B2", "dialogue": "You lied to me.", "scene_turn": True},
    {"beat_id": "B3", "dialogue": "I had to."},
]
SHOTS = [
    {"shot_id": "S1", "beat_id": "B1", "dialogue": "Hello there."},
    {"shot_id": "S2a", "beat_id": "B2", "dialogue": "You lied"},
    {"shot_id": "S2b", "beat_id": "B2", "dialogue": "to me."},
    {"shot_id": "S2c", "beat_id": "B2", "dialogue": ""},
    {"shot_id": "S3", "beat_id": "B3", "dialogue": "I had to."},
]


def _bible(flag=True):
    return {"world_rules": {} if flag is None else {"cut_review_v1": flag}}


def _project(tmp_path, beats):
    (tmp_path / "beats.json").write_text(json.dumps({"beats": beats}), encoding="utf-8")
    return tmp_path


def test_flag_off_marks_nothing(tmp_path):
    project = _project(tmp_path, BEATS)
    for off in (None, False, "true", 1):
        assert FilmQCEngine.turn_tail_shot_ids(SHOTS, project, _bible(off)) == set()
    assert FilmQCEngine.turn_tail_shot_ids(SHOTS, project, None) == set()


def test_authored_turn_marks_its_last_spoken_shot(tmp_path):
    project = _project(tmp_path, BEATS)
    assert FilmQCEngine.turn_tail_shot_ids(SHOTS, project, _bible()) == {"S2b"}
    assert FilmQCEngine.turn_tail_shot_ids(SHOTS, tmp_path / "missing", _bible()) == set()


def test_pass_selected_turn_needs_a_report_of_these_beats(tmp_path):
    beats = [{k: v for k, v in b.items() if k != "scene_turn"} for b in BEATS]
    project, bible = _project(tmp_path, beats), _bible()
    report = {"source_sha256": director_wiring.beats_sha256(beats),
              "inputs_sha256": director_wiring.inputs_sha256(bible),
              "scene_turns": [{"scene": "SC1", "beat_id": "B3", "source": "peak"}]}
    path = project / director_wiring.REPORT_NAME
    path.write_text(json.dumps(report), encoding="utf-8")
    assert FilmQCEngine.turn_tail_shot_ids(SHOTS, project, bible) == {"S3"}
    path.write_text(json.dumps({**report, "source_sha256": "old"}), encoding="utf-8")
    assert FilmQCEngine.turn_tail_shot_ids(SHOTS, project, bible) == set()
