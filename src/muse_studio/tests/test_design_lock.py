"""WS-B D6 (design lock while a wave is in flight) and the KF_STAGING_BLOCKED gate of ``lane-design plan``.
Fakes only: every project lives under tmp_path."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from muse_studio.core import design_check as dc
from muse_studio.core import lane_plan as lp
from muse_studio.core import lane_producer as lprod
from muse_studio.core.screenplay_compiler import ScreenplayCompiler
from muse_studio.tests.test_kf_staging import _bible, _beat
from muse_studio.tests.test_p1_lane_design import _make_project


def _ledger(proj: Path, job: str, entries: list) -> None:
    d = proj / "jobs" / job
    d.mkdir(parents=True, exist_ok=True)
    (d / dc.LEDGER_NAME).write_text(json.dumps({"entries": entries}), encoding="utf-8")


def _fp(proj: Path, shot_id: str) -> str:
    return dc.render_fingerprint(dc.load_shots(proj)[shot_id], False)


def test_constants_match_the_lane_producer():
    assert tuple(dc.OUTSTANDING_STATUSES) == tuple(lprod._OUTSTANDING)
    assert dc.INELIGIBLE_KEY == lprod.INELIGIBLE_KEY


# ---------------------------------------------------------------------------------------------- compile
def _compile_project(tmp_path: Path, action: str) -> Path:
    proj = tmp_path / "film"
    proj.mkdir(exist_ok=True)
    bible = _bible()
    for c in bible["characters"]:
        c["wardrobe_by_chapter"] = {}
    (proj / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    beats = [_beat("B01", action_summary=action), _beat("B02", action_summary="They talk.")]
    (proj / "beats.json").write_text(json.dumps(beats), encoding="utf-8")
    return proj


def _compile(proj: Path, **kw):
    return ScreenplayCompiler.compile_project_dir(proj, strict_bible=False, **kw)


def test_compile_refuses_to_re_fingerprint_an_outstanding_slot_and_writes_nothing(tmp_path):
    proj = _compile_project(tmp_path, "They stand and talk.")
    _compile(proj)
    manifest = proj / "shots_manifest.json"
    sid = json.loads(manifest.read_text(encoding="utf-8"))["shots"][0]["shot_id"]
    _ledger(proj, "job1", [{"status": "UNCONFIRMED", "slot_id": "s1", "shot_id": sid, "fingerprint": _fp(proj, sid)}])
    before = manifest.read_bytes()
    (proj / "beats.json").write_text(json.dumps([_beat("B01", action_summary="Andre crosses to the ropes."),
                                                 _beat("B02", action_summary="They talk.")]), encoding="utf-8")
    with pytest.raises(dc.WaveInFlightError) as ei:
        _compile(proj)
    assert "WAVE_IN_FLIGHT" in str(ei.value) and ei.value.conflicts[0]["shot_id"] == sid
    assert manifest.read_bytes() == before                      # nothing written
    _compile(proj, allow_wave_conflict=True)                    # explicit override
    assert manifest.read_bytes() != before


def test_compile_is_free_when_the_wave_settled_or_the_slot_is_marked_or_the_design_is_unchanged(tmp_path):
    proj = _compile_project(tmp_path, "They stand and talk.")
    _compile(proj)
    sid = json.loads((proj / "shots_manifest.json").read_text(encoding="utf-8"))["shots"][0]["shot_id"]
    fp = _fp(proj, sid)
    # same design recompiled: no new fingerprint, so no conflict even with an outstanding slot
    _ledger(proj, "job1", [{"status": "UNCONFIRMED", "slot_id": "s1", "shot_id": sid, "fingerprint": fp}])
    _compile(proj)
    # settled / already-marked slots never block
    _ledger(proj, "job1", [{"status": "RESOLVED", "slot_id": "s1", "shot_id": sid, "fingerprint": fp},
                           {"status": "UNCONFIRMED", "slot_id": "s2", "shot_id": sid, "fingerprint": fp,
                            dc.INELIGIBLE_KEY: "DESIGN_CHANGED"}])
    (proj / "beats.json").write_text(json.dumps([_beat("B01", action_summary="Andre crosses to the ropes."),
                                                 _beat("B02", action_summary="They talk.")]), encoding="utf-8")
    _compile(proj)


def test_compile_without_a_jobs_dir_is_unchanged(tmp_path):
    proj = _compile_project(tmp_path, "They stand and talk.")
    _compile(proj)
    _compile(proj)  # second compile, no jobs/: no refusal


# ---------------------------------------------------------------------------------------------- lane-design plan
def test_plan_refuses_when_it_would_re_fingerprint_an_outstanding_design_item(tmp_path):
    proj = _make_project(tmp_path)
    lp.plan(proj, ["anchors"])
    sid = "CHAR_ANDRE"
    _ledger(proj, "job1", [{"status": "UNCONFIRMED", "slot_id": "s1", "shot_id": sid, "fingerprint": _fp(proj, sid)}])
    assert lp.plan(proj, ["anchors"])["ok"]                     # same prompt: not a conflict
    bible_p = proj / "story_bible.json"
    bible = json.loads(bible_p.read_text(encoding="utf-8"))
    bible["characters"][0]["look_verbatim"] = "a short farmer in a straw hat"
    bible_p.write_text(json.dumps(bible), encoding="utf-8")
    stills = proj / lp.DESIGN_STILLS_NAME
    before = stills.read_bytes()
    with pytest.raises(lp.LanePlanError) as ei:
        lp.plan(proj, ["anchors"])
    assert ei.value.code == "WAVE_IN_FLIGHT" and sid in str(ei.value)
    assert stills.read_bytes() == before
    out = lp.plan(proj, ["anchors"], allow_wave_conflict=True)
    assert out["overrides"] == ["allow_wave_conflict"] and stills.read_bytes() != before


# ---------------------------------------------------------------------------------------------- staging gate
def _staged_project(tmp_path: Path, action: str) -> Path:
    proj = _make_project(tmp_path)
    bible = {"world_rules": {"visual_style": "illustrated"},
             "characters": _bible()["characters"], "locations": [{"id": "LOC_FARM", "name": "Farm", "look_verbatim": "x"}]}
    (proj / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    m = json.loads((proj / "shots_manifest.json").read_text(encoding="utf-8"))
    m["shots"][0].update({"beat_id": "B01", "chapter_id": "CH01", "characters_present": ["CHAR_ANDRE", "CHAR_BRYCE"],
                          "framing": "Medium Shot", "action_summary": action, "opening_state": "Both standing."})
    (proj / "shots_manifest.json").write_text(json.dumps(m), encoding="utf-8")
    return proj


def test_scenes_plan_is_blocked_by_a_hard_staging_finding_with_a_fix_hint(tmp_path):
    proj = _staged_project(tmp_path, "Andre's shoulder fills the foreground left")
    assert [f["class"] for f in lp.staging_gate(proj)] == ["AXIS_TEXT_CONFLICT"]
    with pytest.raises(lp.LanePlanError) as ei:
        lp.plan(proj, ["scenes"])
    assert ei.value.code == "KF_STAGING_BLOCKED" and "AXIS_TEXT_CONFLICT" in str(ei.value) and "right" in str(ei.value)
    assert not (proj / lp.DESIGN_STILLS_NAME).exists()
    try:
        out = lp.plan(proj, ["scenes"], allow_staging=True)
        assert out["overrides"] == ["allow_staging"]
    except lp.LanePlanError as exc:                             # the fake manifest may not suit the planner itself
        assert exc.code != "KF_STAGING_BLOCKED"


def test_clean_staging_and_non_scene_groups_are_not_gated(tmp_path):
    clean = _staged_project(tmp_path, "Andre's shoulder fills the foreground right")
    assert lp.staging_gate(clean) == []
    dirty = _staged_project(tmp_path / "d", "Andre's shoulder fills the foreground left")
    assert lp.plan(dirty, ["anchors"])["ok"]                    # anchors never wait on scene staging
