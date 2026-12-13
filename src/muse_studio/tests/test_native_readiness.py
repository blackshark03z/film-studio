"""Host-native pre-send gates and model-first preproduction regression cases."""
import json

import pytest

from muse_studio.core import continuity_forensics, host_images, native_readiness as ready
from muse_studio.core import preprod, preprod_review


def test_missing_native_bible_and_unreadable_route_refuse_video(tmp_path):
    (tmp_path / "route_init.json").write_text('{"route":"muse_native"}', encoding="utf8")
    with pytest.raises(ValueError, match="story bible"):
        ready.require_native_inputs(tmp_path)
    (tmp_path / "route_init.json").write_text("{", encoding="utf8")
    with pytest.raises(ValueError, match="project route"):
        ready.require_native_inputs(tmp_path)


def test_preflight_resolves_declared_anchor_without_repeating_prefix(tmp_path):
    from muse_studio.core.screenplay_compiler import ScreenplayCompiler
    anchors = tmp_path / "assets/anchors"
    anchors.mkdir(parents=True)
    (anchors / "a.png").write_bytes(b"anchor")
    bible = {"characters": [{"id": "A", "anchor_image": "assets/anchors/a.png", "look_verbatim": "coat"}]}
    validate = ScreenplayCompiler.validate_story_bible
    assert not any("MISSING_ANCHOR_FILE" in e for e in validate(bible, anchors, strict_files=True))
    bible["characters"][0]["anchor_image"] = "assets/anchors/other/a.png"
    assert any("MISSING_ANCHOR_FILE" in e for e in validate(bible, anchors, strict_files=True))


def test_authored_runtime_includes_reaction_but_cannot_shorten_speech():
    row = dict(dialogue="One two three four five six", duration_s=10, target_trim_duration_s=5)
    assert preprod.kept_seconds(row) == 3.35
    row["model_first_authored"] = True
    assert preprod.kept_seconds(row) == 5
    for trim in (0.1, 11, True, None, float("nan")):
        assert preprod.kept_seconds(dict(row, target_trim_duration_s=trim)) == 3.35


@pytest.mark.parametrize("wrapped", [False, True])
def test_lens_input_formats(tmp_path, wrapped):
    beats = [{"beat_id": "B001"}]
    path = tmp_path / "beats.json"
    path.write_text(json.dumps({"beats": beats} if wrapped else beats), encoding="utf8")
    assert preprod_review._read_review_beats(path) == beats
    path.write_text('{"beats": {}}', encoding="utf8")
    with pytest.raises(ValueError):
        preprod_review._read_review_beats(path)


def test_board_rejects_portrait_missing_and_unreviewed_frame(tmp_path, monkeypatch):
    anchor = tmp_path / "assets/anchors/a.png"
    anchor.parent.mkdir(parents=True)
    anchor.write_bytes(b"portrait")
    target = tmp_path / "frame.png"
    shot = dict(shot_id="S1", first_frame_path=str(anchor), keyframe_key="shared")
    design = dict(shot_id="KF_shared", kf_id="shared", design_target=target.name)
    monkeypatch.setattr(ready, "load_design_items", lambda p: {"KF_shared": design})
    assert ready.board_issues(tmp_path, [shot], host=True)["S1"] == "ANCHOR_INSTEAD_OF_KEYFRAME"
    shot["first_frame_path"] = target.name
    assert ready.board_issues(tmp_path, [shot], host=True)["S1"] == "FIRST_FRAME_MISSING"
    target.write_bytes(b"board")
    assert ready.board_issues(tmp_path, [shot], host=True)["S1"] == "KEYFRAME_REVIEW_MISSING_OR_STALE"
    monkeypatch.setattr(host_images, "review_receipt", lambda p, sid, sha: sha == ready.file_digest(target))
    assert not ready.board_issues(tmp_path, [shot, dict(shot, shot_id="S2")], host=True)


def test_video_requires_current_preflight_continuity_and_preview(tmp_path, monkeypatch):
    p = tmp_path
    assert ready.next_native_step(p, {})[0] == "compile_contracts"
    (p / "story_bible.json").write_text('{"world_rules":{"host_images_v1":true}}', encoding="utf8")
    frame = p / "frame.png"
    frame.write_bytes(b"frame")
    manifest = {"shots": [{"shot_id": "A", "first_frame_path": frame.name}]}
    (p / "shots_manifest.json").write_text(json.dumps(manifest), encoding="utf8")
    monkeypatch.setattr(preprod_review, "keyframes_block", lambda _: "lens missing")
    with pytest.raises(ValueError, match="preprod_review"):
        ready.require_native_inputs(p)
    monkeypatch.setattr(preprod_review, "keyframes_block", lambda _: "")
    monkeypatch.setattr(ready, "board_issues", lambda *a, **kw: {})
    digest = ready.input_digest(p, manifest)
    assert ready.next_native_step(p, manifest)[0] == "preflight"
    (p / "preflight_report.json").write_text(json.dumps(dict(passed=True, inputs_sha256=digest)), encoding="utf8")
    assert ready.next_native_step(p, manifest)[0] == "continuity"
    monkeypatch.setattr(continuity_forensics, "check_cold_audience_gate", lambda *a, **kw: {"ok": True})
    assert ready.next_native_step(p, manifest)[0] == "animatic"
    preview = p / "ANIMATIC/animatic_preview.mp4"
    preview.parent.mkdir()
    preview.write_bytes(b"verified preview")
    report = dict(animatic_verdict_tier="CREATIVE_ANIMATIC_ELIGIBLE", preview_sha256=ready.file_digest(preview),
                  scratch_audio_enabled=True, speech_clipping_shots=[], shots_count=1, real_boards_count=1,
                  placeholder_slates_count=0, inputs_sha256=digest)
    preview.with_name("animatic_report.json").write_text(json.dumps(report), encoding="utf8")
    ready.require_native_inputs(p)
    preview.write_bytes(b"changed")
    with pytest.raises(ValueError, match="animatic"):
        ready.require_native_inputs(p)
    frame.write_bytes(b"changed")
    with pytest.raises(ValueError, match="preflight"):
        ready.require_native_inputs(p)
