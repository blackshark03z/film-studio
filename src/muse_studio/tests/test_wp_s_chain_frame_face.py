"""WP S (ii): the strict face gate treats a chained shot's first frame (the previous take's extracted frame under
``assets/chain/``) as continuity: a small / turned lead face there is advisory. A designed keyframe stays strict, and a
large off-identity face (a wrong person) is a finding either way."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from muse_studio.core import kf_face_check as K
from muse_studio.core import lane_plan as lp
from muse_studio.tests.test_kf_face_check import GOOD, OFF, _face, _spec, _video_project
from muse_studio.tests.test_p1_lane_design import _image


def _use_first_frame(proj: Path, rel: str) -> Path:
    path = proj / rel
    _image(path)
    mp = proj / "shots_manifest.json"
    manifest = json.loads(mp.read_text(encoding="utf-8"))
    manifest["shots"][0]["first_frame_path"] = str(path)
    mp.write_text(json.dumps(manifest), encoding="utf-8")
    return path


CHAIN = "assets/chain/S000__0123456789ab__tlast.png"


def test_a_weak_lead_face_on_a_chain_frame_is_advisory_under_strict_face(tmp_path, monkeypatch):
    proj = _video_project(tmp_path, monkeypatch, [_face(0.119, [0.37, 0.929, 0.0])])   # CH_2: 11.9 %, cos 0.37
    _use_first_frame(proj, CHAIN)
    out = _spec(proj, strict_face=True)
    assert out["ok"] and out["face_warnings"] == [] and out["face_check"]["weak"] == 0 and out["strict_face"] is True


def test_the_same_face_on_a_designed_keyframe_is_still_refused(tmp_path, monkeypatch):
    proj = _video_project(tmp_path, monkeypatch, [_face(0.119, [0.37, 0.929, 0.0])])
    _use_first_frame(proj, "assets/setups/KF_S001.png")
    with pytest.raises(lp.LanePlanError) as e:
        _spec(proj, strict_face=True)
    assert e.value.code == "KF_LEAD_FACE_WEAK"


def test_a_large_wrong_face_on_a_chain_frame_is_still_a_finding(tmp_path, monkeypatch):
    proj = _video_project(tmp_path, monkeypatch, [_face(0.3, OFF)])
    _use_first_frame(proj, CHAIN)
    with pytest.raises(lp.LanePlanError) as e:
        _spec(proj, strict_face=True)
    assert e.value.code == "KF_LEAD_FACE_WEAK"


def test_chain_frame_is_recognised_by_location_only(tmp_path):
    proj = tmp_path / "p"
    (proj / "assets" / "chain").mkdir(parents=True)
    assert K.is_chain_frame(proj, str(proj / "assets" / "chain" / "a.png"))
    assert not K.is_chain_frame(proj, str(proj / "assets" / "setups" / "a.png"))
    assert not K.is_chain_frame(proj, str(proj / "assets" / "chain" / ".." / "setups" / "a.png"))
    assert not K.is_chain_frame(proj, str(tmp_path / "assets" / "chain" / "a.png"))   # another project's chain dir


def test_a_differently_cased_directory_is_not_the_chain_directory(tmp_path):
    """A case-sensitive directory can hold ``assets/CHAIN`` next to ``assets/chain``: only the exact name is chain."""
    proj = tmp_path / "p"
    (proj / "assets" / "CHAIN").mkdir(parents=True)
    (proj / "assets" / "CHAIN" / "KF.png").write_bytes(b"x")
    assert not K.is_chain_frame(proj, str(proj / "assets" / "CHAIN" / "KF.png"))
    assert not K.is_chain_frame(proj, str(proj / "assets" / "chain"))   # the directory itself is not a frame


def test_the_summary_records_which_shot_was_judged_as_a_chain_frame(tmp_path, monkeypatch):
    proj = _video_project(tmp_path, monkeypatch, [_face(0.119, [0.37, 0.929, 0.0])])
    _use_first_frame(proj, CHAIN)
    captured = {}
    real = K.check_shots

    def spy(*a, **k):
        findings, summary = real(*a, **k)
        captured.update(summary)
        return findings, summary
    monkeypatch.setattr(K, "check_shots", spy)
    _spec(proj, strict_face=True)
    assert captured["chain_frame"] == ["S001"]
    assert [r for r in captured["rows"] if r["shot_id"] == "S001"][0].get("chain_frame") is True
