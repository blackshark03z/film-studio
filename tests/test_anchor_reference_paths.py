"""The anchor and views declared in a story bible are shared by intake and QC."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from film_pipeline.agentic import kf_check
from film_pipeline.drama import autoqc
from muse_studio.core import ref_pack
from muse_studio.core.keyframe_composer import KeyframeComposer
from studio_face import face_identity
from studio_face.characters import anchor_reference_path


@pytest.mark.parametrize(
    ("raw", "target"),
    [
        ("NAME.png", "NAME.png"),
        ("cast/NAME.png", "cast/NAME.png"),
        ("assets/anchors/cast/NAME.png", "cast/NAME.png"),
        (r"assets\anchors\cast\NAME.png", "cast/NAME.png"),
        ("assets/anchors", None),
        ("../NAME.png", None),
        ("C:NAME.png", None),
    ],
)
def test_declared_anchor_paths_map_without_a_filesystem_search(tmp_path, raw, target):
    anchors = tmp_path / "assets" / "anchors"
    expected = anchors / target if target is not None else None
    assert anchor_reference_path(raw, anchors) == expected
    absolute_ref = tmp_path / "external" / "NAME.png"
    assert anchor_reference_path(str(absolute_ref), anchors) == absolute_ref


@pytest.mark.parametrize("pack_enabled", [False, True])
def test_intake_and_take_qc_read_existing_project_relative_references(
    tmp_path, monkeypatch, pack_enabled,
):
    cv2 = pytest.importorskip("cv2")
    anchors = tmp_path / "assets" / "anchors"
    anchor = anchors / "cast" / "NAME.png"
    view = anchors / "cast" / "view.png"
    distractors = [anchors / "NAME.png", anchors / "assets" / "anchors" / "cast" / "NAME.png"]
    for path in [anchor, view, *distractors]:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    char = {
        "id": "CHAR_NAME",
        "anchor_image": "assets/anchors/cast/NAME.png",
        "turnaround_images": {"three_quarter": "assets/anchors/cast/view.png"},
    }
    bible = {"characters": [char], "world_rules": {"ref_pack_v2": pack_enabled}}
    shot = {"shot_id": "S01", "characters_present": [char["id"]], "framing": "three-quarter close-up"}
    (tmp_path / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    (tmp_path / "shots_manifest.json").write_text(json.dumps({"shots": [shot]}), encoding="utf-8")

    reads = []

    def imread(path):
        reads.append(Path(path))
        return object() if Path(path).is_file() else None

    monkeypatch.setattr(cv2, "imread", imread)
    monkeypatch.setattr(autoqc, "models_available", lambda: True)
    monkeypatch.setattr(autoqc, "detect_faces", lambda image, min_score: [SimpleNamespace(score=0.9)])
    monkeypatch.setattr(autoqc, "face_embedding", lambda image, face: [1.0])
    monkeypatch.setattr(
        kf_check, "face_features",
        lambda path, refs: [{"cx": 0.5, "hr": 0.3, "score": 0.9, "cos": {char["id"]: 0.9}}],
    )
    items = [{"slot_id": "KF_S01", "shot_id": "S01", "path": str(tmp_path / "kf.png")}]
    verdict = kf_check.check_keyframes(tmp_path, items)
    assert verdict["results"][0]["verdict"] == "PASS"
    assert reads == [anchor, view]

    context = face_identity.build_context(shot, [char], anchors, ref_pack_v2=pack_enabled)
    assert [Path(path) for path, _ in context["anchors"][char["id"]]] == [anchor, view]
    assert KeyframeComposer._resolve_character_ref(char, "", anchors) == anchor
    assert KeyframeComposer._resolve_character_ref(char, shot["framing"], anchors) == view
    pack_refs = ref_pack.select_refs(bible, shot, anchors, tmp_path / "assets" / "setups")
    assert [ref.path for ref in pack_refs] == [view]

    anchor.unlink()
    view.unlink()
    verdict = kf_check.check_keyframes(tmp_path, items)
    assert (verdict["status"], verdict["reason"]) == ("NOT_RUN", "NO_REFERENCES")


def test_missing_exact_anchor_never_uses_a_same_name_portrait(tmp_path):
    anchors = tmp_path / "assets" / "anchors"
    for folder in [anchors, anchors / "other_cast"]:
        folder.mkdir(parents=True)
        (folder / "NAME.png").touch()
    char = {"id": "CHAR_NAME", "anchor_image": "cast/NAME.png"}
    shot = {"characters_present": [char["id"]]}
    bible = {"characters": [char]}
    assert KeyframeComposer._resolve_character_ref(char, "", anchors) is None
    assert ref_pack.select_refs(bible, shot, anchors, tmp_path / "assets" / "setups") == []
    assert not face_identity.build_context(shot, [char], anchors)["anchors"]
    assert not face_identity.build_context(shot, [char], anchors, ref_pack_v2=True)["anchors"]


def test_profile_qc_respects_a_project_relative_configured_view(tmp_path):
    anchors = tmp_path / "assets" / "anchors"
    profile = anchors / "cast" / "profile.png"
    profile.parent.mkdir(parents=True)
    profile.touch()
    (anchors / "NAME.png").touch()
    char = {
        "id": "CHAR_NAME",
        "anchor_image": "NAME.png",
        "turnaround_images": {"profile": "assets/anchors/cast/profile.png"},
    }
    shot = {"characters_present": [char["id"]]}
    context = face_identity.build_context(shot, [char], anchors, ref_pack_v2=True, gap_g4_v1=True)
    assert [Path(path) for path, _ in context["profile_anchors"][char["id"]]] == [profile]
