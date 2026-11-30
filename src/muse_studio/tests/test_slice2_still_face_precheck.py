"""WP slice2 fixes, defect 1: ``world_rules.still_face_precheck_v1`` (default OFF) runs the video spec's lead-face
precheck (``kf_face_check``, KF_LEAD_FACE_WEAK) when a scene keyframe is promoted (``lane_plan.promote``: both the
autopilot's own PASS and an agent ``approve`` go through it), so an approved still is never unsendable (slice 2 S052b).

Fakes only (injected detector / embedder), everything under tmp_path: no models, no sends."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from muse_studio.core import kf_face_check as K
from muse_studio.core import lane_plan as lp
from muse_studio.core.design_stills import DESIGN_STILLS_NAME
from muse_studio.tests.test_kf_face_check import GOOD, MID, OFF, _face
from muse_studio.tests.test_p1_lane_design import _image, _make_project

KF = "KF_S001"
TARGET = "assets/setups/KF_S001.png"


def _json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _setup(tmp_path: Path, monkeypatch, faces, *, rule=True, strict=True, shot_extra=None, design_kind="plate",
           target=TARGET, first_frame=TARGET):
    proj = _make_project(tmp_path)
    _image(proj / "assets" / "anchors" / "CHAR_ANDRE.png")
    mp = proj / "shots_manifest.json"
    manifest = _json(mp)
    manifest["shots"][0].update(characters_present=["ANDRE"], first_frame_path=first_frame, **(shot_extra or {}))
    mp.write_text(json.dumps(manifest), encoding="utf-8")
    bp = proj / "story_bible.json"
    bible = _json(bp)
    if rule:
        bible["world_rules"]["still_face_precheck_v1"] = True
    if strict is not None:
        bible["face_gate"] = {"strict": strict}
    bp.write_text(json.dumps(bible), encoding="utf-8")
    item = {"shot_id": KF if design_kind == "plate" else "CHAR_ANDRE", "design_kind": design_kind, "kf_id": "kf1",
            "compiled_prompt": "p", "aspect_ratio": "16:9", "extra_refs": [], "design_target": target}
    (proj / DESIGN_STILLS_NAME).write_text(json.dumps({"version": 1, "items": [item]}), encoding="utf-8")
    real = K.check_shots
    seen = []

    def fake(shots, bible_, project, **kw):
        seen.append({s["shot_id"]: s["first_frame_path"] for s in shots})
        return real(shots, bible_, project, faces_fn=lambda p: faces, refs_fn=lambda paths: {"ANDRE": [GOOD]}, **kw)
    monkeypatch.setattr(K, "check_shots", fake)
    return proj, item["shot_id"], _image(tmp_path / "takes" / "kf.png", seed=3), seen


def _code(fn, *a, **kw) -> str:
    with pytest.raises(lp.LanePlanError) as ei:
        fn(*a, **kw)
    return ei.value.code


def test_flag_off_promote_is_unchanged_and_never_measures(tmp_path, monkeypatch):
    proj, sid, take, seen = _setup(tmp_path, monkeypatch, [_face(0.04)], rule=False)
    out = lp.promote(proj, sid, take)
    assert out["status"] == "PROMOTED" and "face_precheck" not in out and seen == []


def test_flag_on_strict_refuses_a_weak_lead_face_and_writes_nothing(tmp_path, monkeypatch):
    proj, sid, take, seen = _setup(tmp_path, monkeypatch, [_face(0.04)])
    assert _code(lp.promote, proj, sid, take) == "KF_LEAD_FACE_WEAK"
    assert not (proj / TARGET).exists()
    measured = Path(seen[0]["S001"])                           # the CANDIDATE bytes are measured, not the old design image
    assert measured != take and not measured.exists() and measured.name != "KF_S001.png"
    r = lp.main_json("promote", proj, shot_id=sid, take=take)
    assert r["ok"] is False and r["code"] == "KF_LEAD_FACE_WEAK" and "S001" in r["reason"]


def test_flag_on_strict_promotes_a_good_face_and_reports_the_check(tmp_path, monkeypatch):
    proj, sid, take, _ = _setup(tmp_path, monkeypatch, [_face(0.2)])
    out = lp.promote(proj, sid, take)
    assert out["status"] == "PROMOTED" and (proj / TARGET).is_file()
    assert out["face_precheck"]["checked"] == 1 and out["face_precheck"]["weak"] == 0


def test_flag_on_legacy_film_without_strict_warns_but_promotes(tmp_path, monkeypatch):
    proj, sid, take, _ = _setup(tmp_path, monkeypatch, [_face(0.04)], strict=None)   # no face_gate block: not strict
    out = lp.promote(proj, sid, take)
    assert out["status"] == "PROMOTED" and out["face_precheck"]["weak"] == 1


def test_s052b_not_required_wide_shot_still_refuses_a_large_off_identity_face(tmp_path, monkeypatch):
    """Slice 2 S052b: lead_face_required false, but the lead face was 12.4 % of the frame at cos 0.31: the video spec
    refused it, so approval must too (same rule, same exemption)."""
    proj, sid, take, _ = _setup(tmp_path, monkeypatch, [_face(0.124, OFF)], shot_extra={"lead_face_required": False})
    assert _code(lp.promote, proj, sid, take) == "KF_LEAD_FACE_WEAK"


def test_not_required_shot_with_a_small_or_turned_face_is_exempt(tmp_path, monkeypatch):
    proj, sid, take, _ = _setup(tmp_path, monkeypatch, [_face(0.05, MID)], shot_extra={"lead_face_required": False})
    out = lp.promote(proj, sid, take)
    assert out["status"] == "PROMOTED" and out["face_precheck"]["not_required"] == ["S001"] and out["face_precheck"]["weak"] == 0


def test_only_scene_keyframes_are_measured_not_anchors_or_plates(tmp_path, monkeypatch):
    proj, sid, take, seen = _setup(tmp_path, monkeypatch, [_face(0.04)], design_kind="anchor",
                                   target="assets/anchors/CHAR_ANDRE.png", first_frame="assets/keyframes/S001.png")
    (proj / "assets" / "anchors" / "CHAR_ANDRE.png").unlink()
    out = lp.promote(proj, sid, take)
    assert out["status"] == "PROMOTED" and "face_precheck" not in out and seen == []


def test_a_crashing_measurement_never_blocks_the_promote(tmp_path, monkeypatch):
    proj, sid, take, _ = _setup(tmp_path, monkeypatch, [_face(0.04)])
    monkeypatch.setattr(K, "check_shots", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    out = lp.promote(proj, sid, take)
    assert out["status"] == "PROMOTED" and out["face_precheck"]["skipped"].startswith("ERROR")


def test_a_keyframe_no_manifest_shot_uses_is_not_measured(tmp_path, monkeypatch):
    proj, sid, take, seen = _setup(tmp_path, monkeypatch, [_face(0.04)], first_frame="assets/keyframes/S001.png")
    out = lp.promote(proj, sid, take)
    assert out["status"] == "PROMOTED" and seen == [] and out["face_precheck"]["skipped"] == "NO_SHOT_USES_THIS_STILL"


def test_replace_rekey_is_measured_too(tmp_path, monkeypatch):
    proj, sid, take, _ = _setup(tmp_path, monkeypatch, [_face(0.2)])
    lp.promote(proj, sid, take)
    other = _image(tmp_path / "takes" / "kf2.png", seed=9)
    monkeypatch.setattr(K, "check_shots", lambda *a, **k: ([{"class": K.CODE, "severity": "HARD", "shot_id": "S001",
                                                              "finding": "weak"}], {"checked": 1, "weak": 1}))
    assert _code(lp.promote, proj, sid, other, replace=True) == "KF_LEAD_FACE_WEAK"
    assert (proj / TARGET).read_bytes() == take.read_bytes()      # the approved image is untouched


def test_the_written_bytes_are_the_measured_bytes_not_a_reopened_candidate_file(tmp_path, monkeypatch):
    proj, sid, take, _ = _setup(tmp_path, monkeypatch, [_face(0.2)])
    got = {}

    def fake(shots, bible_, project, **kw):
        ff = Path(shots[0]["first_frame_path"]) if shots[0]["shot_id"] == "S001" else None
        got["bytes"], got["inside"] = ff.read_bytes(), str(ff).startswith(str(proj))
        return [], {"checked": 1, "weak": 0}
    monkeypatch.setattr(K, "check_shots", fake)
    expected = take.read_bytes()
    lp.promote(proj, sid, take)
    assert got["bytes"] == expected and got["inside"] is False     # a temp copy of `data`, outside the project


def test_a_shot_bound_by_keyframe_key_is_measured_before_binding(tmp_path, monkeypatch):
    """The compiler can still hold the character anchor as first_frame_path when the keyframe is approved."""
    proj, sid, take, seen = _setup(tmp_path, monkeypatch, [_face(0.04)], first_frame="assets/anchors/CHAR_ANDRE.png",
                                   shot_extra={"keyframe_key": "kf1"})
    assert _code(lp.promote, proj, sid, take) == "KF_LEAD_FACE_WEAK" and "S001" in seen[0]
    assert not (proj / TARGET).exists()


def test_a_relative_project_path_still_matches_the_shot(tmp_path, monkeypatch):
    proj, sid, take, seen = _setup(tmp_path, monkeypatch, [_face(0.04)])
    monkeypatch.chdir(tmp_path)
    assert _code(lp.promote, Path(proj.name), sid, take) == "KF_LEAD_FACE_WEAK" and seen


def test_a_legacy_prefix_relative_first_frame_matches_the_shot(tmp_path, monkeypatch):
    proj, sid, take, seen = _setup(tmp_path, monkeypatch, [_face(0.04)], first_frame=f"p1/{TARGET}")
    assert _code(lp.promote, proj, sid, take) == "KF_LEAD_FACE_WEAK" and seen


def test_a_candidate_in_the_chain_folder_gets_no_chain_exemption(tmp_path, monkeypatch):
    proj, sid, take, _ = _setup(tmp_path, monkeypatch, [_face(0.04)])
    chain = proj / "assets" / "chain" / "S000__abcdef123456__t100.png"
    chain.parent.mkdir(parents=True, exist_ok=True)
    chain.write_bytes(take.read_bytes())
    assert _code(lp.promote, proj, sid, chain) == "KF_LEAD_FACE_WEAK"      # judged as the promoted setup still, not a chain frame
