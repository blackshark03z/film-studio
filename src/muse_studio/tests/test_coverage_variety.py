"""world_rules.coverage_variety_v1: setup repetition per scene (numbers only; the director model decides the fix).
Offline: tmp_path only, fake model callables."""

import json
import re

import pytest

from muse_studio.core import coverage_variety as cv
from muse_studio.core import preprod as pp
from muse_studio.core import preprod_director as pd
from muse_studio.core import preprod_review as rv
from muse_studio.tests import test_wp_mf_preprod_director as td


def _bible(flag=True):
    return {"world_rules": {} if flag is None else {cv.FLAG: flag}}


def _b(bid, framing="Medium Shot", who=("CHAR_A",), t0=0.0, t1=5.0, speaker=None, angle=None, scene="S1",
       loc="LOC_A"):
    return {"beat_id": bid, "framing": framing, "characters_present": list(who), "source_start_s": t0,
            "source_end_s": t1, "speaker": speaker, "camera_angle": angle, "scene_id": scene, "location": loc}


def _seq(specs, **kw):
    """Beats of 5 s each from (framing, who) pairs."""
    return [_b(f"B{i + 1}", f, w, i * 5.0, i * 5.0 + 5.0, **kw) for i, (f, w) in enumerate(specs)]


def _classes(beats, flag=True):
    return [(r["class"], r["beat_id"]) for r in cv.review_rows(beats, _bible(flag))]


A, B, C = ("CHAR_A",), ("CHAR_B",), ("CHAR_A", "CHAR_B")


@pytest.mark.parametrize("flag", [None, False, "true", 1])
def test_flag_off_gives_nothing(flag):
    beats = _seq([("Medium Shot", A)] * 6)
    assert not cv.enabled(_bible(flag))
    assert cv.review_rows(beats, _bible(flag)) == []
    assert rv._cv_rows(_bible(flag), beats) == []
    assert rv._checks_version(_bible(flag)) == rv._checks_version({"world_rules": {}})


def test_same_run_of_three_or_more_with_one_setup():
    got = _classes(_seq([("Medium Shot", A)] * 3 + [("Wide Shot", A)]))
    assert (cv.SAME_RUN, "B1") in got
    assert (cv.SAME_RUN, "B1") not in _classes(_seq([("Medium Shot", A)] * 2 + [("Wide Shot", A)]))


def test_same_run_needs_same_size_angle_and_subjects():
    beats = _seq([("Medium Shot", A), ("Medium Shot", B), ("Medium Shot", A)])
    assert cv.SAME_RUN not in [c for c, _ in _classes(beats)]
    beats = _seq([("Medium Shot", A)] * 3)
    beats[1]["camera_angle"] = "low"
    assert cv.SAME_RUN not in [c for c, _ in _classes(beats)]
    beats = _seq([("Medium Shot", A), ("Medium Shot", C), ("Medium Shot", A)])
    assert cv.SAME_RUN not in [c for c, _ in _classes(beats)]


def test_setup_overuse_more_than_three_in_a_scene():
    beats = _seq([("Medium Shot", A), ("Wide Shot", A), ("Medium Shot", A), ("Close-up", A), ("Medium Shot", A),
                  ("Wide Shot", B), ("Medium Shot", A)])
    got = [r for r in cv.review_rows(beats, _bible()) if r["class"] == cv.SETUP_OVERUSE]
    assert [(r["beat_id"]) for r in got] == ["B7"] and "4 times" in got[0]["text"]
    assert not [r for r in cv.review_rows(beats[:5], _bible()) if r["class"] == cv.SETUP_OVERUSE]  # 3 uses are fine


def test_setup_overuse_is_counted_per_scene():
    beats = _seq([("Medium Shot", A)] * 2, scene="S1") + _seq([("Medium Shot", A)] * 2, scene="S2")
    for i, b in enumerate(beats):
        b["beat_id"] = f"B{i}"
    assert [c for c, _ in _classes(beats) if c == cv.SETUP_OVERUSE] == []


def test_two_setup_exchange_of_four_or_more_shots_with_dialogue():
    beats = _seq([("Medium Two-Shot", C), ("Medium Close-up over-the-shoulder", C)] * 2)
    beats[1]["speaker"] = beats[3]["speaker"] = "Ann"
    assert (cv.TWO_SETUP_EXCHANGE, "B1") in _classes(beats)
    assert (cv.TWO_SETUP_EXCHANGE, "B1") not in _classes(beats[:3])       # three shots: not yet
    silent = _seq([("Medium Two-Shot", C), ("Medium Close-up over-the-shoulder", C)] * 2)
    assert cv.TWO_SETUP_EXCHANGE not in [c for c, _ in _classes(silent)]   # no spoken shot: not an exchange


def test_third_setup_breaks_the_exchange():
    beats = _seq([("Medium Two-Shot", C), ("Medium Close-up over-the-shoulder", C), ("Insert", ()),
                  ("Medium Two-Shot", C), ("Medium Close-up over-the-shoulder", C)])
    for b in beats:
        b["speaker"] = "Ann"
    assert cv.TWO_SETUP_EXCHANGE not in [c for c, _ in _classes(beats)]


def test_no_new_setup_for_twenty_seconds():
    beats = _seq([("Wide Shot", A), ("Medium Shot", A), ("Wide Shot", A), ("Medium Shot", A), ("Wide Shot", A),
                  ("Medium Shot", A)])   # 5 s each: B3..B6 repeat setups already seen = 20 s
    got = [r for r in cv.review_rows(beats, _bible()) if r["class"] == cv.NO_NEW_SETUP]
    assert [r["beat_id"] for r in got] == ["B3"] and "20 s" in got[0]["text"]
    assert not [r for r in cv.review_rows(beats[:5], _bible()) if r["class"] == cv.NO_NEW_SETUP]   # 15 s


def test_new_setup_resets_the_no_new_clock():
    beats = _seq([("Wide Shot", A), ("Medium Shot", A), ("Wide Shot", A), ("Medium Shot", A), ("Close-up", A),
                  ("Wide Shot", A), ("Medium Shot", A), ("Wide Shot", A)])
    assert cv.NO_NEW_SETUP not in [c for c, _ in _classes(beats)]


def test_rows_are_warn_code_findings_with_unique_fact_refs():
    beats = _seq([("Medium Shot", A)] * 5)
    rows = rv._cv_rows(_bible(), beats)
    assert rows and all(r["source"] == "code" and r["severity"] == "WARN" for r in rows)
    refs = [r["fact_ref"] for r in rows]
    assert len(refs) == len(set(refs))


def test_missing_fields_never_raise():
    rows = cv.review_rows([{"beat_id": "B1"}, {"beat_id": "B2", "characters_present": None, "source_start_s": "x"},
                           "junk", {"beat_id": "B3"}], _bible())
    assert isinstance(rows, list)


def test_task_lines_state_the_rules():
    text = "\n".join(cv.task_lines(_bible()))
    assert all(c in text for c in cv.CODES) and "Never change the words" in text and "waive" in text


# ------------------------------------------------------------------------------------------ director round
def _row_on_first_beat(bible_, beats):
    return [{"class": cv.SAME_RUN, "severity": "WARN", "beat_id": beats[0]["beat_id"], "ref": "x:1",
             "text": "3 consecutive shots repeat one setup: test"}]


def _fix(P, rnd, prompt, waive=True):
    """The seeded-defect director; a coverage finding (its key carries a fact ref) is waived, or left open."""
    own = [k for k in re.findall(r"^- `([^`]+)` \| S\d", prompt, re.M) if "COVERAGE" in k]
    rest = chr(10).join(ln for ln in prompt.splitlines() if not any(f"`{k}`" in ln for k in own))
    out = td._director_fix(P, rnd, rest)
    if waive:
        out["ops"] += [{"op": "waive", "finding": k, "reason": "the repetition is the point of the scene"} for k in own]
    elif not out["ops"]:   # an empty answer is rejected: a harmless note keeps the round valid
        b = td._load(P, "beats.json")[0]
        out["ops"] = [{"op": "set", "beat_id": b["beat_id"], "fields": {"subtext": f"r{rnd}"}}]
    return out


def _run(tmp_path, monkeypatch, on, director=None):
    if on:
        monkeypatch.setattr(cv, "enabled", lambda bible: True)
        monkeypatch.setattr(cv, "review_rows", lambda beats, bible: _row_on_first_beat(bible, beats))
    monkeypatch.setattr(rv, "story_fact_findings", lambda project_dir, **kw: [])
    tmp_path.mkdir(parents=True, exist_ok=True)
    P, segs, man = td._prepared(tmp_path)
    prompts = []

    def wrap(P, rnd, prompt):
        prompts.append(prompt)
        return (director or _fix)(P, rnd, prompt)

    code, info = pd.auto_run(P, td._fake_model(P, segs, man, director=wrap))
    rep = json.loads((P / "preprod/director/MODEL_FIRST_REPORT.json").read_text(encoding="utf-8"))
    return code, rep, prompts, P


def test_coverage_finding_reaches_the_director_and_the_round_count_is_unchanged(tmp_path, monkeypatch):
    code0, rep0, prompts0, _ = _run(tmp_path / "off", monkeypatch, on=False)
    code1, rep1, prompts1, _ = _run(tmp_path / "on", monkeypatch, on=True)
    assert rep1["rounds"] == rep0["rounds"] <= pd.MAX_ROUNDS and len(prompts1) == len(prompts0)
    assert any("coverage_variety_v1: setup repetition" in p for p in prompts1)
    assert any("COVERAGE_SAME_RUN" in k for k in rep1["reviews"][0]["keys"])
    assert not any("COVERAGE" in p for p in prompts0)
    assert code1 in (pd.EXIT_PASS, pd.EXIT_WARN)     # the fixture director waives it: never BLOCKED


def test_flag_off_report_has_no_coverage_rows(tmp_path, monkeypatch):
    _, rep, prompts, _ = _run(tmp_path, monkeypatch, on=False)
    assert not any("COVERAGE" in json.dumps(rep) for _ in [0]) and not any("COVERAGE" in p for p in prompts)


def test_findings_left_open_after_the_last_round_are_a_warn(tmp_path, monkeypatch):
    def leaves_coverage(P, rnd, prompt):
        return _fix(P, rnd, prompt, waive=False)

    code, rep, prompts, _ = _run(tmp_path, monkeypatch, on=True, director=leaves_coverage)
    assert rep["rounds"] <= pd.MAX_ROUNDS and len(prompts) <= pd.MAX_ROUNDS
    assert code == pd.EXIT_WARN and rep["verdict"] == "WARN"
    left = [f for f in rep["open"] if f["class"] == cv.SAME_RUN]
    assert left and all(f["s"] == "S2" for f in left)


def test_works_with_preprod_patch_per_beat_on(tmp_path, monkeypatch):
    monkeypatch.setattr(pp, "patch_per_beat_enabled", lambda bible: True)
    code, rep, prompts, _ = _run(tmp_path, monkeypatch, on=True)
    assert any("COVERAGE_SAME_RUN" in k for k in rep["reviews"][0]["keys"])
    assert rep["rounds"] <= pd.MAX_ROUNDS and code != pd.EXIT_BLOCKED, rep.get("reason")
