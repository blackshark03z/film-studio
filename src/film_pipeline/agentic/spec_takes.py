"""SPEC_TAKES_V1 (docs/production/WAVE_SCHEDULER_V1.md section 7): speculative 2nd takes on idle video slots.

Pure helpers; the autopilot calls them only when the film's story_bible ``world_rules.spec_takes_v1`` is JSON
``true`` AND ``wave_scheduler_v1`` is on AND the run is in pull mode. Code measures and schedules: which shot gets a
spare is ranked by the measured first-take pass rate of its shot type; which take is kept is the review model's
best-of-N choice (unchanged), never this module.
"""
from __future__ import annotations

import re
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

FLAG = "spec_takes_v1"
OVERRIDE_KEY = "spec_take_pass_rates"   # optional world_rules override: {"<mode>:<class>": rate in [0, 1]}
MAX_RATE_KEY = "spec_take_max_pass_rate"
DEFAULT_MAX_RATE = 0.8   # a shot type that passes its first take this often gets no spare
OTHER = "*"              # the film-wide rate, for a type with too few samples or an unknown framing
MIN_SAMPLES = 5

# Same classes as muse_studio.core.muse_io_budget (the M3 import boundary forbids importing it here), plus the two
# framings the farmer manifests use that it has no budget for.
_CLASS_BY_FRAMING = {
    "wide establishing shot": "wide", "wide shot": "wide", "medium wide shot": "wide",
    "medium shot": "ms", "medium two-shot": "two", "two-shot": "two",
    "medium close-up": "mcu", "close-up": "mcu", "extreme close-up": "mcu",
    "medium close-up over-the-shoulder": "ots", "insert": "insert", "close-up insert": "insert",
}

# Measured 2026-11-28 (tools/wave_replay.py --pass-rates): first take = the shot's only take-1 wave and it PASSed, over
# the settled shots of farmer25 s2_b1a (46), ap1_r2 (47) and s3_b1a2 (67); 32 of 160 first takes passed.
# Types with fewer than MIN_SAMPLES samples are left to OTHER.
DEFAULT_PASS_RATES: Dict[str, float] = {
    OTHER: 0.20,
    "silent:wide": 0.32, "silent:ms": 0.21, "silent:mcu": 0.08, "silent:two": 0.20, "silent:insert": 0.14,
    "dialogue:mcu": 0.08, "dialogue:ms": 0.14, "dialogue:ots": 0.12, "dialogue:two": 0.25,
}


def enabled(bible: Any) -> bool:
    rules = bible.get("world_rules") if isinstance(bible, Mapping) else None
    return isinstance(rules, Mapping) and rules.get(FLAG) is True


def _words(text: Any) -> int:
    return len(re.findall(r"[^\W_]+(?:'[^\W_]+)*", text if isinstance(text, str) else ""))


def shot_class(shot: Mapping[str, Any]) -> str:
    """``<mode>:<class>`` of a manifest shot (dialogue when it carries a line); OTHER for an unknown framing."""
    cls = _CLASS_BY_FRAMING.get(str((shot or {}).get("framing") or "").strip().lower())
    if cls is None:
        return OTHER
    return ("dialogue:" if _words((shot or {}).get("dialogue")) else "silent:") + cls


def _rate(v: Any) -> Optional[float]:
    if isinstance(v, (int, float)) and not isinstance(v, bool) and 0.0 <= float(v) <= 1.0:
        return float(v)
    return None


def pass_rates(bible: Any) -> Dict[str, float]:
    """The measured table, with valid ``world_rules.spec_take_pass_rates`` entries on top."""
    out = dict(DEFAULT_PASS_RATES)
    rules = bible.get("world_rules") if isinstance(bible, Mapping) else None
    over = rules.get(OVERRIDE_KEY) if isinstance(rules, Mapping) else None
    if isinstance(over, Mapping):
        for k, v in over.items():
            r = _rate(v)
            if isinstance(k, str) and r is not None:
                out[k] = r
    return out


def max_rate(bible: Any) -> float:
    rules = bible.get("world_rules") if isinstance(bible, Mapping) else None
    r = _rate(rules.get(MAX_RATE_KEY)) if isinstance(rules, Mapping) else None
    return DEFAULT_MAX_RATE if r is None else r


def rate_of(shot: Mapping[str, Any], rates: Mapping[str, float]) -> float:
    return float(rates.get(shot_class(shot), rates.get(OTHER, DEFAULT_PASS_RATES[OTHER])))


def rank(ids: Sequence[str], rate: Callable[[str], float], ceiling: float) -> List[str]:
    """Spare candidates, lowest first-take pass rate first (ties keep the input order); a rate >= ``ceiling`` drops."""
    keyed = [(rate(i), n, i) for n, i in enumerate(ids)]
    return [i for r, _, i in sorted(keyed) if r < ceiling]


def measure(samples: Iterable[Tuple[str, bool]]) -> Dict[str, Tuple[int, int, float]]:
    """``{class: (first takes, passed, rate)}`` from ``(class, first take passed)`` pairs, plus OTHER = all of them."""
    acc: Dict[str, List[int]] = {}
    for cls, ok in samples:
        for k in {cls, OTHER}:   # an OTHER sample counts once
            a = acc.setdefault(k, [0, 0])
            a[0] += 1
            a[1] += int(bool(ok))
    return {k: (n, p, round(p / n, 2)) for k, (n, p) in sorted(acc.items())}
