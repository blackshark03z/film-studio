"""T5-B: director pass wiring (3B). Offline: tmp_path only, no provider, no browser, never a real project."""

import copy
import json
from pathlib import Path

import pytest

from muse_studio.core import director_pass as dp
from muse_studio.core import preprod as pp
from muse_studio.core.director_pass import DirectorPassConfig, run_director_pass, size_class
from muse_studio.core.screenplay_compiler import ScreenplayCompiler

# ------------------------------------------------------------------------------------------------ fixtures


def _bible(**world):
    return {
        "project_title": "T",
        "world_rules": dict(world),
        "characters": [
            {"id": "CHAR_ANNA", "name": "Captain Anna Reyes", "look_verbatim": "Anna wears a navy uniform.",
             "anchor_image": "a.png", "axis_gaze": "looking screen-right"},
            {"id": "CHAR_IVAN", "name": "Officer Ivan Petrov", "look_verbatim": "Ivan wears a gray jacket.",
             "anchor_image": "i.png", "axis_gaze": "looking screen-left"},
        ],
        "locations": [
            {"id": "LOC_OFFICE", "name": "Office", "look_verbatim": "A small office with a walnut desk. Blinds.",
             "lighting_mood": "flat noon light"},
            {"id": "LOC_KITCHEN", "name": "Kitchen", "look_verbatim": "A narrow kitchen with a steel sink."},
        ],
        "props_ledger": [],
    }


_ROOMY = DirectorPassConfig(max_fill_ratio=1.0)    # a two-beat fixture would otherwise hit the fill cap first


def _beat(i, action, *, loc="LOC_OFFICE", scene="chunk_001::S1", framing="Medium Shot", chars=("CHAR_ANNA",),
          speaker=None, line=None, chapter="CH01", **extra):
    b = {"beat_id": f"B{i:03d}", "shot_id": f"S{i:03d}", "chapter_id": chapter, "scene_id": scene, "location": loc,
         "characters_present": list(chars), "framing": framing, "action_summary": action,
         "opening_state": "Anna stands, hands empty, mouth closed.", "source_start_s": float(i),
         "source_end_s": float(i) + 1}
    if line:
        b.update(speaker=speaker, dialogue=line, addressee="CHAR_IVAN", listener_anchor="VISIBLE",
                 contract=f"{speaker} -> Ivan; listener VISIBLE; gaze axis")
    b.update(extra)
    return b


# ------------------------------------------------------------------------------------------------ schema (HIGH 1)


def test_pass_accepts_the_string_contract_preprod_writes():
    """merge_answers writes `contract` as a STRING and addressee/listener_anchor at beat level; the pass must not crash
    when a character joins mid-run (it read `(b.get("contract") or {}).get("mode")`)."""
    beats = [
        _beat(1, "Anna studies the report.", chars=("CHAR_ANNA",)),
        _beat(2, "Anna looks up.", chars=("CHAR_ANNA", "CHAR_IVAN"), speaker="Anna Reyes", line="Sit down."),
    ]
    assert isinstance(beats[1]["contract"], str)
    report = run_director_pass(beats, _bible(), _ROOMY)          # AttributeError before the fix
    assert any(a["class"] == "arrival" for a in report["added"])


def test_string_contract_phone_mode_is_not_an_arrival():
    beats = [
        _beat(1, "Anna studies the report.", chars=("CHAR_ANNA",)),
        _beat(2, "Anna looks up.", chars=("CHAR_ANNA", "CHAR_IVAN"), speaker="Anna Reyes", line="Sit down.",
              contract="Anna Reyes -> Ivan; on the phone; listener OFF_FRAME screen-right; gaze axis"),
    ]
    report = run_director_pass(beats, _bible(), _ROOMY)
    assert not [a for a in report["added"] if a["class"] == "arrival"]


def test_pass_runs_on_merge_answers_output(tmp_path):
    """Fixture built from preprod.merge_answers (not P0, whose dict contracts hide the crash)."""
    from muse_studio.tests.test_preprod_fast import _prepared, _fake_answers, _good_beats

    project, man, segs = _prepared(tmp_path)
    _fake_answers(project, segs, man, _good_beats(segs))
    bible, beats, _ = pp.merge_answers(project, man, segs)
    assert any(isinstance(b.get("contract"), str) for b in beats)
    report = run_director_pass(beats, bible, _ROOMY)
    assert report["beats"] and report["stats_after"]["shots"] >= len(beats)


# ------------------------------------------------------------------------------------------------ scene identity (HIGH 4)


def test_no_movement_fill_across_scenes_with_a_shared_prefix():
    """`chunk_001::S1` and `chunk_001::S2` are two scenes: Alice in Office, then Kitchen, is two states, not a walk."""
    beats = [
        _beat(1, "Anna files a report.", scene="chunk_001::S1"),
        _beat(2, "Anna rinses a cup.", scene="chunk_001::S2", loc="LOC_KITCHEN", framing="Wide Shot"),
    ]
    report = run_director_pass(beats, _bible(), _ROOMY)
    assert not [a for a in report["added"] if a["class"] == "movement"]
    assert not any("walks into" in b["action_summary"] for b in report["beats"])


def test_movement_fill_inside_one_real_scene_with_a_location_change():
    beats = [
        _beat(1, "Anna files a report.", scene="chunk_001::S1"),
        _beat(2, "Anna rinses a cup.", scene="chunk_001::S1", loc="LOC_KITCHEN"),
    ]
    report = run_director_pass(beats, _bible(), _ROOMY)
    assert [a["class"] for a in report["added"] if a["class"] == "movement"] == ["movement"]


# ------------------------------------------------------------------------------------------------ fills for 10 s (MEDIUM 6)


_OPT_IN_TRIMS = {"establish": 6, "movement": 7, "arrival": 6, "time": 5, "chain_step": 4, "listener": 3.5,
                 "onlooker": 3.5, "prop_insert": 3}


def test_config_fill_trims_for_a_10s_project():
    cfg = DirectorPassConfig.for_request_10s()
    assert cfg.request_10s is True
    assert {k: cfg.fill_trim_s[k] for k in _OPT_IN_TRIMS} == _OPT_IN_TRIMS
    legacy = DirectorPassConfig()
    assert legacy.request_10s is False and legacy.fill_trim_s["movement"] == 4.5   # flag-off project unchanged


def test_legacy_fill_keeps_5s_duration_and_4_5_clamp():
    beats = [_beat(1, "Anna studies the report.", framing="Close-up"),
             _beat(2, "Anna sets it down.", scene="chunk_001::S1")]
    cfg = DirectorPassConfig(fill_trim_s={**DirectorPassConfig().fill_trim_s, "establish": 7.0})
    fill = run_director_pass(beats, _bible(), cfg)["beats"][0]
    assert fill["duration_s"] == 5 and fill["target_trim_duration_s"] == 4.5


def _compile_fills(beats, **world):
    bible = _bible(muse_request_10s=True, **world)
    cfg = DirectorPassConfig.for_request_10s(max_fill_ratio=1.0)
    report = run_director_pass(beats, bible, cfg)
    manifest = ScreenplayCompiler.compile_shots(bible, report["beats"], strict_bible=False)
    return report, {s["shot_id"]: s for s in manifest["shots"]}, manifest


def test_fills_request_10s_and_keep_the_configured_trim_after_compile():
    beats = [
        _beat(1, "Anna files a report.", scene="chunk_001::S1", framing="Close-up"),
        _beat(2, "Anna rinses a cup.", scene="chunk_001::S1", loc="LOC_KITCHEN", framing="Medium Shot"),
        _beat(3, "Three hours later, Anna is back at her desk.", scene="chunk_001::S1", framing="Close-up"),
    ]
    report, shots, manifest = _compile_fills(beats)
    by_cls = {a["class"]: a["beat_id"] for a in report["added"]}
    assert {"movement", "time"} <= set(by_cls) or {"movement", "establish"} <= set(by_cls)
    for a in report["added"]:
        shot = next(s for s in manifest["shots"] if s["beat_id"] == a["beat_id"])
        assert shot["duration_s"] == 10.0, a
        assert shot["target_trim_duration_s"] == _OPT_IN_TRIMS[a["class"]], (a["class"], shot["target_trim_duration_s"])
        assert shot["audio_mode"] == "SILENT_ACTION"
        assert shot["dialogue"] is None and shot["speaker"] is None
    fills = [b for b in report["beats"] if (b.get("director_pass") or {}).get("inserted")]
    assert all(b["source_start_s"] == b["source_end_s"] for b in fills)          # zero source time
    assert all(b["target_trim_duration_s"] for b in fills)
    assert not [w for w in manifest["coverage_warnings"] if "BEAT_DURATION" in w]


def test_listener_and_prop_insert_fills_stay_short_uses_of_the_10s_clip():
    beats = [_beat(1, "Anna talks.", chars=("CHAR_ANNA", "CHAR_IVAN"), speaker="Anna Reyes", line="One."),
             _beat(2, "Anna talks.", chars=("CHAR_ANNA", "CHAR_IVAN"), speaker="Anna Reyes", line="Two."),
             _beat(3, "Anna talks.", chars=("CHAR_ANNA", "CHAR_IVAN"), speaker="Anna Reyes", line="Three.",
                   framing="Medium Two-Shot")]
    report, _, manifest = _compile_fills(beats)
    listener = [a for a in report["added"] if a["class"] == "listener"]
    assert listener
    shot = next(s for s in manifest["shots"] if s["beat_id"] == listener[0]["beat_id"])
    assert shot["duration_s"] == 10.0 and shot["target_trim_duration_s"] == 3.5 and shot.get("short_use") is True
    assert not [w for w in manifest["coverage_warnings"] if "BEAT_DURATION_CLAMPED" in w]


# ------------------------------------------------------------------------------------------------ never tighten


_RANK = {"EWS": 0, "WS": 1, "MWS": 2, "TWO": 3, "OTS": 3, "INSERT": 3, "MS": 4, "UNKNOWN": 4, "MCU": 5, "CU": 6, "ECU": 7}


def test_rebalance_never_tightens_a_beat():
    beats = []
    for i, f in enumerate(["Close-up", "Close-up", "Close-up", "Medium Close-up", "Medium Close-up", "Medium Shot",
                           "Wide Shot", "Medium Close-up", "Close-up", "Medium Close-up"], 1):
        beats.append(_beat(i, f"Anna tears up and the room goes silent {i}.", framing=f,
                           speaker="Anna Reyes" if i % 2 else "Ivan Petrov", line=f"Line number {i}.",
                           chars=("CHAR_ANNA", "CHAR_IVAN")))
    report = run_director_pass(beats, _bible(), _ROOMY)
    before = {b["beat_id"]: _RANK[size_class(b["framing"])] for b in beats}
    for b in report["beats"]:
        if (b.get("director_pass") or {}).get("inserted"):
            continue
        assert _RANK[size_class(b["framing"])] <= before[b["beat_id"]], (b["beat_id"], b["framing"])
    assert report["adjusted"], "fixture must exercise the rebalance"
