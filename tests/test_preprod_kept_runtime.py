"""GATE_WP finding 7: preprod plans runtime from expected KEPT seconds per shot, not clip length."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from muse_studio.core import preprod  # noqa: E402


def _shot(chapter="C1", dur=10.0, dialogue=None, trim=None):
    s = {"chapter_id": chapter, "duration_s": dur}
    if dialogue is not None:
        s["dialogue"] = dialogue
    if trim is not None:
        s["target_trim_duration_s"] = trim
    return s


def test_spoken_shot_keeps_lead_line_and_hold_not_the_clip():
    # 12 words / 2.4 = 5.0 s + 0.25 lead + 0.60 hold
    assert preprod.kept_seconds(_shot(dialogue="one two three four five six seven eight nine ten eleven twelve")) == 5.85


def test_spoken_shot_is_floored_and_capped_at_clip():
    assert preprod.kept_seconds(_shot(dialogue="Yes.")) == 1.5
    assert preprod.kept_seconds(_shot(dur=3.0, dialogue=" ".join(["w"] * 30))) == 3.0


def test_silent_shot_uses_authored_trim_else_fallback():
    assert preprod.kept_seconds(_shot(trim=4.0)) == 4.0
    assert preprod.kept_seconds(_shot(dur=5.0)) == 3.5
    assert preprod.kept_seconds(_shot(dur=10.0)) == 7.5
    assert preprod.kept_seconds(_shot(dur=3.0, trim=6.0)) == 3.0  # never more than the clip


@pytest.mark.parametrize("key", ["staging", "staging_plan"])
def test_source_action_keeps_the_whole_clip_or_its_short_use_hold(key):
    shot = {**_shot(trim=5.0), key: {"kind": "source_action"}}
    assert preprod.kept_seconds(shot) == 10.0                                          # authored trim is not used
    assert preprod.kept_seconds({**shot, "dialogue": "Yes."}) == 10.0                  # checked before the line
    assert preprod.kept_seconds({**shot, "short_use": True}) == 5.0
    assert preprod.kept_seconds({**shot, "short_use": True, "duration_s": 5.5}) == 5.5   # hold + 0.5: not cut


def test_business_before_the_line_stays_in_the_kept_window():
    line = "one two three four five six"                                               # 2.5 s
    assert preprod.kept_seconds({**_shot(dialogue=line), "pre_action_s": 3.5}) == 7.1  # 0.5 + 3.5 + 2.5 + 0.6
    assert preprod.kept_seconds({**_shot(dialogue=line), "pre_action_s": 6.0, "duration_s": 8.0}) == 8.0
    for ignored in (0, True, "3.5", None):
        assert preprod.kept_seconds({**_shot(dialogue=line), "pre_action_s": ignored}) == 3.35
    assert preprod.kept_seconds({**_shot(trim=4.0), "pre_action_s": 3.5}) == 4.0       # silent shot: no effect


def test_per_scene_numbers_and_clip_contrast():
    shots = [_shot("A", trim=4.0), _shot("A", trim=4.0), _shot("B", dialogue="Yes.")]
    r = preprod.kept_runtime_estimate(shots)
    assert r["estimate_s"] == 9.5 and r["clip_s"] == 30.0 and r["warning"] == ""
    assert {x["scene"]: x["kept_s"] for x in r["per_scene"]} == {"A": 8.0, "B": 1.5}


def test_warns_beyond_ten_percent_with_scene_gaps():
    shots = [_shot("A", trim=4.0)] * 5 + [_shot("B", trim=4.0)] * 5
    ok = preprod.kept_runtime_estimate(shots, target_s=40.0 * 1.0)  # 40 s vs 40 s
    assert ok["warning"] == "" and ok["delta_pct"] == 0.0
    miss = preprod.kept_runtime_estimate(shots, target_s=60.0, chapter_budgets={"A": 30.0, "B": 30.0})
    assert miss["warning"].startswith("RUNTIME_MISS") and miss["delta_pct"] == pytest.approx(-33.3, abs=0.1)
    assert "A 20s vs 30s (-33%)" in miss["warning"]
    edge = preprod.kept_runtime_estimate(shots, target_s=44.0)  # 9.1% under: inside tolerance
    assert edge["warning"] == ""


def test_clip_length_alone_would_have_hidden_the_miss():
    shots = [_shot("A", dur=10.0) for _ in range(12)]  # 12 x 10 s clips = 120 s of clip, ~90 s kept
    r = preprod.kept_runtime_estimate(shots, target_s=120.0)
    assert r["clip_s"] == 120.0 and r["estimate_s"] == 90.0 and "RUNTIME_MISS" in r["warning"]


# Read-only acceptance on the two finished films; skipped where the project files are not on this machine.
FILMS = [
    ("AP1", Path("D:/FilmStudio/projects/farmer25_ap1/beats.directed.json"), 209.7),
    ("agy", Path("E:/film-work/_wt_agy_3min/projects/farmer_agy_3min/beats.directed.json"), 139.6),
]


@pytest.mark.parametrize("name,path,master", FILMS)
def test_estimate_lands_within_ten_percent_of_the_real_master(name, path, master):
    if not path.exists():
        pytest.skip(f"{path} not present")
    doc = json.loads(path.read_text(encoding="utf-8"))
    rows = doc["beats"] if isinstance(doc, dict) else doc
    est = preprod.kept_runtime_estimate(rows)["estimate_s"]
    assert abs(est - master) <= 0.10 * master, (name, est, master)
