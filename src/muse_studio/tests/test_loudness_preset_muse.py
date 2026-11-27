"""Muse-suite coverage of the shared delivery loudness preset (PROVIDER_BOUNDARY.md 6a)."""
from muse_studio.core.master_assembler import MasterAssembler
from studio_face import loudness_preset


def test_preset_from_audio_plan_and_world_rules():
    bible = {"world_rules": {"audio_plan": {"loudness": {"integrated_lufs": -14, "true_peak_dbfs": -1.0}}}}
    assert loudness_preset.from_bible(bible) == {"integrated_lufs": -14.0, "true_peak_dbtp": -1.0}
    assert loudness_preset.from_bible({"world_rules": {"loudness": {"integrated_lufs": -18}}}) == {"integrated_lufs": -18.0}


def test_no_preset_or_bad_values_keep_mix_defaults():
    assert loudness_preset.from_bible(None) == {}
    bad = {"world_rules": {"loudness": {"integrated_lufs": float("nan"), "true_peak_dbtp": True}}}
    assert loudness_preset.from_bible(bad) == {}
    assert MasterAssembler.resolve_loudness_target(bad) == (
        loudness_preset.MUSE_MIX_DEFAULTS["integrated_lufs"], loudness_preset.MUSE_MIX_DEFAULTS["true_peak_dbtp"])
