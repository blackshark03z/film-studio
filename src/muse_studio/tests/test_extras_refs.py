"""Crowds as ``kind: extra`` in Muse reference selection: a crowd listed first never takes a person's identity
reference, never becomes the shot's primary and is never attached as the second anchor (offline compile only)."""
from __future__ import annotations

from pathlib import Path

import blocking_fixture as fx
from muse_studio.core import ref_pack
from muse_studio.core.screenplay_compiler import ScreenplayCompiler

CROWD = {"id": "CHAR_CROWD", "name": "Andre's supporters", "anchor_image": "crowd.png", "kind": "extra",
         "axis_gaze": "looking screen-right", "look_verbatim": "A loose group of neighbors in work clothes."}
LISTED = ["CHAR_CROWD", "CHAR_ANDRE", "CHAR_BRYCE"]


def _bible(**rules):
    bible = fx.bible(extra_rules=rules or None)
    bible["characters"].insert(0, dict(CROWD))
    return bible


def _shot(ids, **extra):
    return {"characters_present": list(ids), **extra}


def test_the_still_references_the_people_not_the_crowd():
    assert ref_pack.still_ref_ids(_bible(), _shot(LISTED), LISTED)[:2] == (["CHAR_ANDRE", "CHAR_BRYCE"], [])


def test_a_crowd_only_still_keeps_the_crowd_reference():
    assert ref_pack.still_ref_ids(_bible(), _shot(["CHAR_CROWD"]), ["CHAR_CROWD"])[:2] == (["CHAR_CROWD"], [])


def test_a_wide_group_still_counts_only_people():
    in_frame = ["CHAR_CROWD", "CHAR_ANDRE", "CHAR_BRYCE", "CHAR_DEB"]
    shot = _shot(in_frame, blocking={"tier": "wide", "in_frame": in_frame})
    assert ref_pack.still_ref_ids(_bible(blocking_v1=True), shot, in_frame) == (
        ["CHAR_ANDRE", "CHAR_BRYCE", "CHAR_DEB"], [], 3)


def test_a_wide_still_never_reports_the_crowd_as_dropped():
    shot = _shot(["CHAR_CROWD"], blocking={"tier": "wide", "in_frame": ["CHAR_ANDRE", "CHAR_BRYCE", "CHAR_DEB"]})
    kept, dropped, _ = ref_pack.still_ref_ids(_bible(blocking_v1=True), shot, ["CHAR_CROWD"])
    assert "CHAR_CROWD" not in kept and dropped == []


def test_the_video_pack_ids_leave_the_crowd_out():
    chars = {c["id"]: c for c in _bible()["characters"]}
    shot = _shot(LISTED, primary_character_id="CHAR_BRYCE")
    assert ref_pack._shot_ids(shot, chars) == ["CHAR_BRYCE", "CHAR_ANDRE"]
    assert ref_pack._shot_ids(shot, chars, ["CHAR_CROWD", "CHAR_ANDRE"]) == ["CHAR_ANDRE"]
    assert ref_pack._shot_ids(_shot(["CHAR_CROWD"]), chars) == ["CHAR_CROWD"]


def _compile(tmp_path: Path, present, **beat):
    for i, name in enumerate(("andre.png", "bryce.png", "crowd.png")):
        fx._noise_png(tmp_path / name, 200 + i)
    row = {"beat_id": "B1", "chapter_id": "CH01", "location": "LOC_YARD", "scene_id": "S1",
           "characters_present": list(present), "framing": "Medium Two-Shot",
           "action_summary": "Andre faces the group.", **beat}
    manifest = ScreenplayCompiler.compile_shots(_bible(), [row], anchors_dir=tmp_path, strict_bible=False)
    return manifest["shots"][0]


def _names(paths):
    return [Path(p).name for p in paths]


def test_the_speaker_label_picks_the_person_over_the_crowd(tmp_path):
    shot = _compile(tmp_path, LISTED[:2], speaker="Andre", dialogue="It is my farm.")
    assert shot["primary_character_id"] == "CHAR_ANDRE"
    assert shot["characters_present"] == ["CHAR_ANDRE", "CHAR_CROWD"]
    assert "crowd.png" not in _names(shot["extra_refs"])


def test_the_second_anchor_is_the_second_person(tmp_path):
    shot = _compile(tmp_path, LISTED)
    assert shot["primary_character_id"] == "CHAR_ANDRE"
    assert "bryce.png" in _names(shot["extra_refs"]) and "crowd.png" not in _names(shot["extra_refs"])
