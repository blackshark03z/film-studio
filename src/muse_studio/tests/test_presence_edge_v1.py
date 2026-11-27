"""presence_edge_v1 (default OFF, needs blocking_v1): a medium single keeps the same-depth-band neighbour partly in
frame at the screen edge instead of naming them off-frame (the model drew an empty mark: people "pop in and out").
Offline: no provider, no browser, tmp projects only."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

import pytest

import blocking_fixture as bf
import causal_fixture as cf
from film_pipeline.agentic import kf_check as KC
from film_pipeline.agentic import take_judge as TJ
from muse_studio.core import blocking
from muse_studio.core import preprod_review as rv
from muse_studio.core.keyframe_composer import KeyframeComposer
from muse_studio.core.screenplay_compiler import ScreenplayCompiler
from test_causal_state_v1 import GOLDEN_OFF, GOLDEN_OFF_BLOCKING

A, B, D, K = "CHAR_ANDRE", "CHAR_BRYCE", "CHAR_DEB", "CHAR_KID"


# ----------------------------------------------------------------------------------------------------- fixture
def _beat(bid: str, framing: str, chars: List[str], speaker: str | None = None, line: str | None = None,
          **extra: Any) -> Dict[str, Any]:
    b: Dict[str, Any] = {"beat_id": bid, "chapter_id": "CH01", "location": "LOC_YARD", "characters_present": chars,
                         "framing": framing, "action_summary": f"{bid} holds still."}
    if speaker:
        b["speaker"], b["dialogue"] = speaker, line or "Say it again."
    b.update(extra)
    return b


def _porch(tmp: Path, *, edge: Any = True, blocking_on: bool = True, marks: Dict[str, Dict[str, str]] | None = None,
           beats: List[Dict[str, Any]] | None = None, name: str = "p") -> Path:
    """Two people on the porch (both ``front``: Andre screen-right, Bryce screen-left) unless ``marks`` says otherwise."""
    rules: Dict[str, Any] = {}
    if edge is not None:
        rules["presence_edge_v1"] = edge
    root = bf.make_project(tmp / name, blocking=blocking_on, extra_rules=rules)
    marks = marks or {A: {"side": "right", "depth": "front", "at": "the porch steps"},
                      B: {"side": "left", "depth": "front", "at": "the truck"}}
    doc = json.loads((root / "story_bible.json").read_text(encoding="utf-8"))
    doc["scene_blocking"] = {"P1": {"present": list(marks), "marks": marks}}
    (root / "story_bible.json").write_text(json.dumps(doc), encoding="utf-8")
    beats = beats if beats is not None else [
        _beat("P1", "Wide Establishing Shot", [A, B]),
        _beat("P2", "Medium Shot", [A], A, "It is my farm."),
        _beat("P3", "Medium Close-up", [A]),
        _beat("P4", "Medium Shot", [B], B, "You call this a farm?"),
        _beat("P5", "Wide Shot", [A, B]),
    ]
    (root / "beats.json").write_text(json.dumps(beats), encoding="utf-8")
    return root


def _manifest(project: Path) -> Dict[str, Any]:
    return ScreenplayCompiler.compile_project_dir(project)[2]


def _shots(project: Path) -> Dict[str, Dict[str, Any]]:
    return {s["beat_id"]: s for s in _manifest(project)["shots"]}


def _kf(project: Path):
    manifest = _manifest(project)
    bible = json.loads((project / "story_bible.json").read_text(encoding="utf-8"))
    return {k.kf_id: k for k in KeyframeComposer.plan_missing_scene_keyframes(bible, manifest, project)}


# ----------------------------------------------------------------------------------------------------- flag off
def test_flag_off_blocking_golden_is_byte_identical(tmp_path):
    h, _ = cf.digest(cf.make_project(tmp_path / "p", blocking=True))
    assert h == GOLDEN_OFF_BLOCKING


@pytest.mark.parametrize("value", ["true", 1, "yes", False, None])
def test_only_json_true_turns_the_edge_on(tmp_path, value):
    p = cf.make_project(tmp_path / "p", blocking=True, extra_rules={"presence_edge_v1": value})
    assert cf.digest(p)[0] == GOLDEN_OFF_BLOCKING


def test_edge_without_blocking_is_ignored(tmp_path):
    p = cf.make_project(tmp_path / "p", blocking=False, extra_rules={"presence_edge_v1": True})
    assert cf.digest(p)[0] == GOLDEN_OFF


def test_flag_off_has_no_edge_key_and_the_old_clause(tmp_path):
    off = _shots(_porch(tmp_path, edge=None, name="off"))
    for s in off.values():
        assert not {"edge", "edge_side", "edge_clause"} & set(s["blocking"])
    assert "stay off-frame on their marks" in off["P2"]["blocking"]["cast_clause"]
    assert off["P2"]["blocking"]["off_frame"] == [B]


def test_flag_on_changes_only_the_edge_shots(tmp_path):
    off = _shots(_porch(tmp_path, edge=None, name="off"))
    on = _shots(_porch(tmp_path, edge=True, name="on"))
    assert {k for k in on if "edge" in on[k]["blocking"]} == {"P2", "P4"}
    for sid in ("P1", "P3", "P5"):   # wide / MCU: unchanged, same kf-key fingerprint
        assert on[sid]["blocking"] == off[sid]["blocking"]
        assert on[sid]["compiled_prompt"] == off[sid]["compiled_prompt"]


# ----------------------------------------------------------------------------------------------------- tiers
def test_medium_single_gets_the_neighbour_at_the_edge(tmp_path):
    s = _shots(_porch(tmp_path))
    blk = s["P2"]["blocking"]
    assert blk["tier"] == "medium" and blk["in_frame"] == [A]
    assert blk["edge"] == [B] and blk["edge_side"] == {B: "left"} and blk["off_frame"] == []
    assert "stays partly in frame at the screen-left edge on their mark" in blk["cast_clause"]
    assert "nobody walks into frame" in blk["cast_clause"]
    assert "stay off-frame" not in blk["cast_clause"]
    assert s["P2"]["characters_present"] == [A]   # axis / pair / addressee gates unchanged
    assert s["P4"]["blocking"]["edge"] == [A] and s["P4"]["blocking"]["edge_side"] == {A: "right"}
    assert s["P4"]["characters_present"] == [B]


def test_video_prompt_carries_the_clause(tmp_path):
    s = _shots(_porch(tmp_path))
    assert "stays partly in frame at the screen-left edge" in s["P2"]["compiled_prompt"]
    assert "stays partly in frame at the screen-right edge" in s["P4"]["compiled_prompt"]


def test_mcu_single_has_no_edge(tmp_path):
    p3 = _shots(_porch(tmp_path))["P3"]["blocking"]
    assert p3["tier"] == "tight" and "edge" not in p3
    assert p3["cast_clause"] is None or "partly in frame" not in str(p3["cast_clause"])


def test_wide_is_unchanged(tmp_path):
    p1 = _shots(_porch(tmp_path))["P1"]["blocking"]
    assert p1["tier"] == "wide" and "edge" not in p1 and set(p1["in_frame"]) == {A, B}


def test_deeper_character_stays_off_frame(tmp_path):
    marks = {A: {"side": "right", "depth": "front", "at": "the porch steps"},
             K: {"side": "left", "depth": "back", "at": "the truck"}}
    blk = _shots(_porch(tmp_path, marks=marks, beats=[
        _beat("P1", "Wide Establishing Shot", [A, K]), _beat("P2", "Medium Shot", [A], A)]))["P2"]["blocking"]
    assert "edge" not in blk and blk["off_frame"] == [K]
    assert "stay off-frame on their marks" in blk["cast_clause"]


def test_same_depth_band_or_nearer_both_count(tmp_path):
    marks = {A: {"side": "right", "depth": "mid", "at": "the steps"}, B: {"side": "left", "depth": "front", "at": "x"}}
    blk = _shots(_porch(tmp_path, marks=marks, beats=[
        _beat("P1", "Wide Establishing Shot", [A, B]), _beat("P2", "Medium Shot", [A], A)]))["P2"]["blocking"]
    assert blk["edge"] == [B]   # nearer the camera than the subject


def test_max_two_edge_people_nearest_first(tmp_path):
    marks = {K: {"side": "right", "depth": "back", "at": "the fence"},
             A: {"side": "right", "depth": "back", "at": "the steps"},
             D: {"side": "left", "depth": "mid", "at": "the porch"},
             B: {"side": "left", "depth": "front", "at": "the truck"}}
    blk = _shots(_porch(tmp_path, marks=marks, beats=[
        _beat("P1", "Wide Establishing Shot", [K, A, D, B]), _beat("P2", "Medium Shot", [K], K)]))["P2"]["blocking"]
    assert blk["edge"] == [B, D]   # front before mid; the third candidate (back, scene order) is dropped
    assert blk["off_frame"] == [A]
    assert blk["edge_side"] == {B: "left", D: "left"}
    assert blk["cast_clause"].count("stays partly in frame") == 2


def test_two_in_frame_or_insert_or_reverse_are_not_staged():
    marks = {A: {"side": "right", "depth": "front"}, B: {"side": "left", "depth": "front"}}
    base = dict(tier_="medium", off=[B], marks=marks, primary_cid=A)
    assert blocking.edge_candidates(in_frame=[A], **base) == [B]
    assert blocking.edge_candidates(in_frame=[A, D], **base) == []
    assert blocking.edge_candidates(in_frame=[A], insert=True, **base) == []
    assert blocking.edge_candidates(in_frame=[A], reverse=True, **base) == []
    assert blocking.edge_candidates(**{**base, "tier_": "tight"}, in_frame=[A]) == []
    assert blocking.edge_candidates(**{**base, "marks": {A: marks[A]}}, in_frame=[A]) == []   # no mark: not staged


def test_listener_fill_gets_the_speaker_at_the_edge(tmp_path):
    fill = _beat("P2__dp_turn_listener1", "Medium Shot", [B], director_pass={"inserted": True, "kind": "listener"})
    beats = [_beat("P1", "Wide Establishing Shot", [A, B]), _beat("P2", "Medium Shot", [A], A, "It is my farm."), fill]
    s = _shots(_porch(tmp_path, beats=beats))
    assert s["P2__dp_turn_listener1"]["blocking"]["edge"] == [A]
    assert s["P2__dp_turn_listener1"]["characters_present"] == [B]


# ----------------------------------------------------------------------------------------------------- KF + refs
def test_kf_prompt_names_the_edge_partner_and_refs_order(tmp_path):
    plans = _kf(_porch(tmp_path))
    kf = next(k for kid, k in plans.items() if "__medium_shot__CHAR_ANDRE__" in kid)
    assert "stays partly in frame at the screen-left edge" in kf.prompt
    names = [Path(r).name for r in kf.reference_images]
    assert names[:2] == ["andre.png", "bryce.png"]   # subject first (lead), the edge partner as a secondary ref
    mcu = next(k for kid, k in plans.items() if "__medium_close_up__" in kid)
    assert "partly in frame" not in mcu.prompt and "bryce.png" not in [Path(r).name for r in mcu.reference_images]
    other = next(k for kid, k in plans.items() if "__medium_shot__CHAR_BRYCE__" in kid)
    assert [Path(r).name for r in other.reference_images][:2] == ["bryce.png", "andre.png"]


def test_kf_key_differs_only_where_the_edge_is_staged(tmp_path):
    off = _kf(_porch(tmp_path, edge=None, name="off"))
    on = _kf(_porch(tmp_path, edge=True, name="on"))
    assert len(off) == len(on) == 5
    for kid in off:
        staged = "__medium_shot__" in kid
        assert (kid in on) is (not staged), kid   # the wide / MCU stills keep their key; the edge shots draw anew


# ----------------------------------------------------------------------------------------------------- gates
_KF_CHARS = [{"id": A, "name": "Andre"}, {"id": B, "name": "Bryce"}]


def _face(cx: float, cid: str, hr: float = 0.3) -> Dict[str, Any]:
    other = B if cid == A else A
    return {"cx": cx, "hr": hr, "score": 0.9, "cos": {cid: 0.7, other: 0.2}}


def test_kf_check_edge_person_is_not_unexpected():
    shot = {"shot_id": "S1", "characters_present": [A]}
    faces = [_face(0.65, A), _face(0.12, B, hr=0.2)]
    assert KC.judge_kf(shot, _KF_CHARS, faces)["items"]["identity"]["reasons"] == ["IDENTITY_UNEXPECTED:" + B]
    edged = {**shot, "blocking": {"edge": [B], "edge_side": {B: "left"}}}
    res = KC.judge_kf(edged, _KF_CHARS, faces)
    assert res["items"]["identity"]["status"] == KC.PASS and res["items"]["identity"]["confirmed"] == [A]
    assert not any("COUNT_DUPLICATE" in r for r in res["items"]["count"]["reasons"])


def test_kf_check_edge_person_twice_is_not_a_clone_failure():
    edged = {"shot_id": "S1", "characters_present": [A], "blocking": {"edge": [B]}}
    res = KC.judge_kf(edged, _KF_CHARS, [_face(0.7, A), _face(0.1, B, hr=0.2), _face(0.2, B, hr=0.2)])
    assert res["items"]["count"]["status"] == KC.PASS
    assert res["items"]["identity"]["status"] == KC.PASS


def test_kf_check_a_listed_character_twice_still_fails():
    edged = {"shot_id": "S1", "characters_present": [A], "blocking": {"edge": [B]}}
    res = KC.judge_kf(edged, _KF_CHARS, [_face(0.7, A), _face(0.2, A)])
    assert res["items"]["count"]["status"] == KC.FAIL


def test_take_judge_prompt_only_mentions_the_edge_when_staged():
    plain = TJ.build_prompt({"shot_id": "S1", "characters_present": [A]}, has_previous=False)
    edged = TJ.build_prompt({"shot_id": "S1", "blocking": {"edge": [B]}}, has_previous=False)
    assert "blocking.edge" not in plain and "blocking.edge" in edged
    assert edged.replace(edged[edged.index("The spec's blocking.edge"):edged.index("For INTENT or ADDRESS")], "") \
        .split("SHOT SPEC:")[0] == plain.split("SHOT SPEC:")[0]


# ----------------------------------------------------------------------------------------------------- preprod
def _warn_ids(project: Path, cls: str = "PRESENCE_HIDDEN") -> List[str]:
    manifest = _manifest(project)
    beats = json.loads((project / "beats.json").read_text(encoding="utf-8"))
    bible = json.loads((project / "story_bible.json").read_text(encoding="utf-8"))
    return sorted(f["beat_id"] for f in rv.code_checks(beats, bible, manifest) if f["class"] == cls)


def test_presence_hidden_warns_with_blocking_on_and_edge_off(tmp_path):
    p = _porch(tmp_path, edge=None)
    assert _warn_ids(p) == ["P2", "P4"]
    findings = [f for f in rv.code_checks(json.loads((p / "beats.json").read_text(encoding="utf-8")),
                                          json.loads((p / "story_bible.json").read_text(encoding="utf-8")),
                                          _manifest(p)) if f["class"] == "PRESENCE_HIDDEN"]
    assert {f["severity"] for f in findings} == {"WARN"} and "presence_edge_v1" in findings[0]["finding"]


def test_presence_hidden_silent_when_edge_on_or_blocking_off(tmp_path):
    assert _warn_ids(_porch(tmp_path, edge=True, name="on")) == []
    assert _warn_ids(_porch(tmp_path, edge=None, blocking_on=False, name="noblk")) == []


def test_presence_hidden_ignores_deeper_neighbours(tmp_path):
    marks = {A: {"side": "right", "depth": "front"}, K: {"side": "left", "depth": "back"}}
    p = _porch(tmp_path, edge=None, marks=marks, beats=[
        _beat("P1", "Wide Establishing Shot", [A, K]), _beat("P2", "Medium Shot", [A], A)])
    assert _warn_ids(p) == []


def test_presence_cut_hidden_flags_tight_singles_next_to_a_shot_that_shows_both(tmp_path):
    """S521/S524 class: an MCU single (tight tier, no edge rule) whose partner stands in the two-shot one cut away."""
    marks = {A: {"side": "right", "depth": "back", "at": "the steps"}, B: {"side": "left", "depth": "mid", "at": "x"}}
    beats = [_beat("P1", "Wide Shot", [A, B]),
             _beat("P2", "Medium Close-up", [B], B, "You call this a farm?"),
             _beat("P3", "Medium Two-Shot", [A, B]),
             _beat("P4", "Medium Close-up", [B]),
             _beat("P5", "Medium Close-up", [B]),
             _beat("P6", "Medium Close-up", [B])]
    p = _porch(tmp_path, edge=True, marks=marks, beats=beats)
    shots = _shots(p)
    assert all("edge" not in shots[b]["blocking"] for b in shots)   # deeper neighbour / tight: no edge staging
    assert _warn_ids(p, "PRESENCE_CUT_HIDDEN") == ["P2", "P4", "P5"]   # within 2 cuts of P1 / P3; P6 is 3 away
    assert _warn_ids(p) == []
    assert _cut_severities(p) == {"HARD"}   # presence_edge_v1 on: a pop-in blocks keyframes
    off = _porch(tmp_path, edge=None, marks=marks, beats=beats, name="off")
    assert _cut_severities(off) == {"WARN"}


def _cut_severities(p):
    return {f["severity"] for f in rv.code_checks(
        json.loads((p / "beats.json").read_text(encoding="utf-8")),
        json.loads((p / "story_bible.json").read_text(encoding="utf-8")), _manifest(p))
        if f["class"] == "PRESENCE_CUT_HIDDEN"}


def test_presence_cut_hidden_is_silent_without_blocking_and_for_edge_staged_shots(tmp_path):
    assert _warn_ids(_porch(tmp_path, edge=None, blocking_on=False, name="noblk"), "PRESENCE_CUT_HIDDEN") == []
    # edge-staged mediums (P2, P4) have nobody off-frame; only the MCU P3 (tight tier, no edge rule) is flagged
    assert _warn_ids(_porch(tmp_path, edge=True, name="on"), "PRESENCE_CUT_HIDDEN") == ["P3"]


# ----------------------------------------------------------------------------------------------------- review fixes
def test_kf_check_edge_face_cannot_pass_the_lead_check():
    shot = {"shot_id": "S1", "characters_present": [A], "blocking": {"edge": [B]}}
    subject = {"cx": 0.65, "hr": 0.3, "score": 0.9, "cos": {A: 0.40, B: 0.2}}
    edge_face = {"cx": 0.1, "hr": 0.2, "score": 0.9, "cos": {A: 0.51, B: 0.80}}
    alone = KC.judge_kf(shot, _KF_CHARS, [subject], lead=A)["items"]["lead"]
    both = KC.judge_kf(shot, _KF_CHARS, [subject, edge_face], lead=A)["items"]["lead"]
    assert alone["status"] == KC.FAIL and both["status"] == KC.FAIL and both["cos"] == 0.4


def test_edge_ref_is_never_the_first_ref_when_the_subject_image_is_missing(tmp_path):
    root = _porch(tmp_path)
    (root / "assets" / "anchors" / "andre.png").unlink()
    for kf in _kf(root).values():
        names = [Path(r).name for r in kf.reference_images]
        if "__medium_shot__CHAR_ANDRE__" in kf.kf_id:
            assert "bryce.png" not in names, names


def test_edge_clause_keeps_the_walkers_exception():
    cm = {A: {"id": A, "name": "Andre"}, B: {"id": B, "name": "Bryce"}}
    plain = blocking._edge_sentence([B], {B: "left"}, "Andre", cm)
    walk = blocking._edge_sentence([B], {B: "left"}, "Andre", cm, True)
    assert plain.endswith("nobody walks into frame.") and walk.endswith("nobody else walks into frame.")


def test_composer_survives_a_blocking_block_without_edge_clause(tmp_path):
    root = _porch(tmp_path)
    manifest = _manifest(root)
    for s in manifest["shots"]:
        (s.get("blocking") or {}).pop("edge_clause", None)
    bible = json.loads((root / "story_bible.json").read_text(encoding="utf-8"))
    assert KeyframeComposer.plan_missing_scene_keyframes(bible, manifest, root)
