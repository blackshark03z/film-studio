"""The delivery loudness preset of a film: ``story_bible.world_rules.audio_plan.loudness`` (or ``world_rules.loudness``),
``{"integrated_lufs": ..., "true_peak_dbtp": ...}`` (``true_peak_dbfs`` is accepted for the peak).

One preset for every side that mixes or gates a master: the Muse mix and its encoded-MP4 gate, and the AFP master gate
(``film.py mastercheck``). Only the values the bible sets are returned, and a film without a preset behaves as before:
each side keeps its own default. A master mixed with half a preset is gated with the mix's value for the other half
(``MUSE_MIX_DEFAULTS``).

Neutral module (no ``film_pipeline`` / ``muse_studio`` imports).
"""
from __future__ import annotations

import math
from typing import Any, Dict, Mapping

# What the Muse mix uses for the half of a preset the bible leaves unset (``MasterAssembler``'s defaults; a test pins them).
MUSE_MIX_DEFAULTS = {"integrated_lufs": -16.0, "true_peak_dbtp": -1.5}


def from_bible(bible: Any) -> Dict[str, float]:
    """``{"integrated_lufs"?, "true_peak_dbtp"?}``: the finite numbers the bible's preset sets (``{}`` when none)."""
    rules = bible.get("world_rules") if isinstance(bible, Mapping) else None
    if not isinstance(rules, Mapping):
        return {}
    plan = rules.get("audio_plan")
    preset = plan.get("loudness") if isinstance(plan, Mapping) else None
    if not isinstance(preset, Mapping):
        preset = rules.get("loudness")
    if not isinstance(preset, Mapping):
        return {}
    raw = {"integrated_lufs": preset.get("integrated_lufs"),
           "true_peak_dbtp": preset.get("true_peak_dbtp", preset.get("true_peak_dbfs"))}
    return {key: float(value) for key, value in raw.items()
            if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)}
