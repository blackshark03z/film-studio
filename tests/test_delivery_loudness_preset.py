"""NOW item 8: one delivery loudness preset for the mix and for the AFP master gate, measured on the encoded MP4."""
import json
from types import SimpleNamespace

import pytest

from film_pipeline.production import master_qc as Q
from muse_studio.core.master_assembler import MasterAssembler
from studio_face import loudness_preset
from test_production_master_qc import findings, master, needs_ffmpeg, results


def bible_with(loudness, *, key="audio_plan"):
    rules = {"audio_plan": {"loudness": loudness}} if key == "audio_plan" else {"loudness": loudness}
    return {"film_id": "f", "world_rules": rules}


def muse_project(root, bible):
    (root / "MASTER_OUTPUT").mkdir(parents=True)
    (root / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    return root / "MASTER_OUTPUT" / "final_master_1080p.mp4"


def afp_package(root, plan=None):
    if plan is not None:
        (root / "audio").mkdir(parents=True, exist_ok=True)
        (root / "audio" / "mix_plan.json").write_text(json.dumps(plan), encoding="utf-8")
    return SimpleNamespace(root=root, header=SimpleNamespace(resolution="1920x1080", fps=24, film_id="f"))


def loud(spec):
    return spec.target_lufs, spec.lufs_tol, spec.true_peak_max


def test_the_preset_reader_returns_only_what_is_set():
    both = {"integrated_lufs": -14, "true_peak_dbtp": -1}
    assert loudness_preset.from_bible(bible_with(both)) == {"integrated_lufs": -14.0, "true_peak_dbtp": -1.0}
    assert loudness_preset.from_bible(bible_with({"true_peak_dbfs": -2}, key="world")) == {"true_peak_dbtp": -2.0}
    for unset in (None, {}, {"world_rules": []}, bible_with("loud"), bible_with({}),
                  bible_with({"integrated_lufs": "-14", "true_peak_dbtp": True}),
                  bible_with({"integrated_lufs": float("nan"), "true_peak_dbtp": float("-inf")})):
        assert loudness_preset.from_bible(unset) == {}


def test_muse_defaults_are_unchanged_and_non_finite_numbers_are_unset():
    assert MasterAssembler.resolve_loudness_target(None) == (-16.0, -1.5)
    assert MasterAssembler.resolve_loudness_target(bible_with({"integrated_lufs": -14})) == (-14.0, -1.5)
    assert MasterAssembler.resolve_loudness_target(bible_with({"integrated_lufs": float("nan")})) == (-16.0, -1.5)


@pytest.mark.parametrize("preset", [{"integrated_lufs": -18, "true_peak_dbtp": -2}, {"integrated_lufs": -18},
                                    {"true_peak_dbtp": -2}])
def test_the_gate_reads_the_preset_the_muse_master_was_mixed_with(tmp_path, preset):
    bible = bible_with(preset)
    video = muse_project(tmp_path / "muse", bible)
    # beside MASTER_OUTPUT, in a folder under it, and a master kept beside the bible
    for path in (video, video.parent / "v2" / video.name, video.parent.parent / video.name):
        for pkg in (None, afp_package(tmp_path / "lane")):
            spec = Q.spec_for(pkg, path)
            assert (spec.target_lufs, spec.true_peak_max) == MasterAssembler.resolve_loudness_target(bible)
            assert spec.lufs_tol == 1.5
        assert Q.delivery_loudness(None, path)[1].endswith("story_bible.json")
    lower = video.parent.parent / "master_output" / "v2" / video.name       # Windows paths ignore case
    assert Q.muse_bible_of(lower) == video.parent.parent / "story_bible.json"


def test_the_shared_muse_defaults_are_the_assembler_defaults():
    assert loudness_preset.MUSE_MIX_DEFAULTS == {"integrated_lufs": MasterAssembler.LOUDNESS_TARGET_LUFS,
                                                 "true_peak_dbtp": MasterAssembler.TRUE_PEAK_MAX_DBFS}


def test_without_a_preset_the_gate_default_is_unchanged(tmp_path):
    default = (-14.0, 1.5, -1.0)
    assert loud(Q.spec_for(None)) == default
    assert loud(Q.spec_for(None, tmp_path / "cut.mp4")) == default
    assert loud(Q.spec_for(afp_package(tmp_path / "plain"), tmp_path / "cut.mp4")) == default
    assert loud(Q.spec_for(afp_package(tmp_path / "other", {"ambience_lufs": -38}), tmp_path / "cut.mp4")) == default
    unset = muse_project(tmp_path / "muse", {"film_id": "f", "world_rules": {}})
    assert loud(Q.spec_for(None, unset)) == default and Q.delivery_loudness(None, unset)[1] == "default"
    sized = Q.spec_for(afp_package(tmp_path / "size"), tmp_path / "cut.mp4")
    assert (sized.width, sized.height, sized.fps) == (1920, 1080, 24.0)


def test_an_afp_mix_is_gated_at_what_its_mix_plan_sets(tmp_path):
    pkg = afp_package(tmp_path / "film", {"target_lufs": -16, "true_peak_db": -1.5})
    cut = pkg.root / "media" / "cut" / "mixed.mp4"
    assert loud(Q.spec_for(pkg, cut)) == (-16.0, 1.5, -1.5)
    assert Q.delivery_loudness(pkg, cut)[1] == "audio/mix_plan.json"
    broken = afp_package(tmp_path / "nan", {"target_lufs": "NaN", "true_peak_db": "-inf"})
    assert loud(Q.spec_for(broken, cut)) == (-14.0, 1.5, -1.0)
    # a Muse master was not mixed by the AFP plan: its own project decides
    video = muse_project(tmp_path / "muse", {"film_id": "f"})
    assert loud(Q.spec_for(pkg, video)) == (-14.0, 1.5, -1.0)


def test_an_unreadable_bible_is_an_error_not_the_default(tmp_path):
    video = muse_project(tmp_path / "muse", {})
    (tmp_path / "muse" / "story_bible.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError, match="loudness preset"):
        Q.check_master(video)


@needs_ffmpeg
def test_the_encoded_mp4_is_measured_against_the_preset(tmp_path):
    video = muse_project(tmp_path / "muse", bible_with({"integrated_lufs": -19}))
    master(video, audio_vol=1.39)                      # about -19 LUFS, 5 LU under the default target
    record = Q.check_master(video)
    assert findings(record) == [] and results(record)["audio"] == "PASS"
    assert record.spec.target_lufs == -19.0 and record.metrics["loudness_target_source"].endswith("story_bible.json")
    plain = master(tmp_path / "plain.mp4", audio_vol=1.39)
    default = Q.check_master(plain)
    assert ("LOUDNESS", "BLOCK") in findings(default) and default.metrics["loudness_target_source"] == "default"
    assert Q.check_master(video, spec=Q.MasterSpec()).metrics["loudness_target_source"] == "spec"
