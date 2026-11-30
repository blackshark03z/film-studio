"""Guard (a) of docs/production/PROVIDER_BOUNDARY.md section 6: every shared-core module is tested on BOTH suites.

Shared core = code both routes run (section 1). A module counts as tested on a suite when at least one test file of
that suite imports it (``import x`` / ``from x import y`` / ``from pkg import module``). The Muse suite may not import
``film_pipeline`` (tests/test_m3_import_boundary.py), so for film_pipeline modules the Muse suite counts through the
module Muse actually calls (``muse_studio.core.broker_bridge`` for the broker).

A gap that exists today is a strict xfail with the reason. When someone adds the missing tests the xfail passes and
fails the run: delete the entry from KNOWN_GAPS then.
"""
from __future__ import annotations

import ast
import warnings
from functools import lru_cache
from pathlib import Path
from typing import Dict, FrozenSet, Tuple

import pytest

ROOT = Path(__file__).resolve().parents[1]
SUITES = {"afp": "tests", "muse": "src/muse_studio/tests"}

# shared-core module -> {suite: names that count as covering it on that suite}
_EXTRA: Dict[str, Dict[str, Tuple[str, ...]]] = {
    "film_pipeline.providers.capability": {},
    "film_pipeline.agentic.kf_check": {},
    "film_pipeline.agentic.broker": {"muse": ("muse_studio.core.broker_bridge",)},
    "muse_studio.core.film_ledger_lock": {"afp": ("film_pipeline.agentic.lane_ledger",)},
}

KNOWN_GAPS: Dict[Tuple[str, str], str] = {
    ("studio_face.backend", "afp"): "2026-11-27 face backend only tested via Muse; AFP drama/autoqc keeps its own copy (D5/M6)",
    ("studio_face.kf_drift", "afp"): "2026-11-27 keyframe drift gate tested only in the Muse suite",
    ("studio_face.wardrobe", "afp"): "2026-11-27 wardrobe tested only in the Muse suite",
    ("studio_face.speaker_lip", "muse"): "2026-11-27 speaker lip check tested only in the AFP suite",
    ("studio_face.design_exempt", "muse"): "2026-11-27 design exempt tested only in the AFP suite",
    ("studio_face.kf_insert", "muse"): "2026-11-27 insert-still clause tested only in the AFP suite (S1 group 3)",
    ("studio_face.view_gate", "afp"): "2026-11-27 view gate tested only in the Muse suite (S1 group 12)",
    ("studio_face.temporal_objects", "afp"): "2026-11-28 temporal object check (G9) wired and tested only in the Muse suite",
    ("studio_face.readable_insert", "afp"): "2026-11-30 readable insert route (WP R1) wired and tested only in the Muse suite",
}


def _shared_core() -> Dict[str, Dict[str, Tuple[str, ...]]]:
    mods = {f"studio_face.{p.stem}": {} for p in sorted((ROOT / "src/studio_face").glob("*.py"))
            if p.stem != "__init__"}
    mods.update(_EXTRA)
    return mods


def _imports(path: Path) -> FrozenSet[str]:
    out = set()
    with warnings.catch_warnings():   # other tests' invalid escape sequences are not this guard's business
        warnings.simplefilter("ignore")
        tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            out.add(node.module)
            out |= {f"{node.module}.{a.name}" for a in node.names}
    return frozenset(out)


@lru_cache(maxsize=None)
def _suite_imports(suite: str) -> Tuple[Tuple[str, FrozenSet[str]], ...]:
    return tuple((p.name, _imports(p)) for p in sorted((ROOT / SUITES[suite]).glob("*.py")))


def _covering(suite: str, names: Tuple[str, ...]) -> list:
    return [f for f, imps in _suite_imports(suite)
            if any(i == n or i.startswith(n + ".") for i in imps for n in names)]


def _cases():
    for mod, extra in sorted(_shared_core().items()):
        for suite in SUITES:
            gap = KNOWN_GAPS.get((mod, suite))
            marks = [pytest.mark.xfail(strict=True, reason=gap)] if gap else []
            yield pytest.param(mod, suite, (mod, *extra.get(suite, ())), marks=marks, id=f"{mod}-{suite}")


@pytest.mark.parametrize("module,suite,names", list(_cases()))
def test_shared_core_module_tested_on_suite(module: str, suite: str, names: Tuple[str, ...]) -> None:
    assert _covering(suite, names), (f"shared-core module {module} has no test in the {suite} suite "
                                     f"({SUITES[suite]}); add one or a dated KNOWN_GAPS entry (PROVIDER_BOUNDARY.md 6a)")


def test_known_gaps_name_real_modules() -> None:
    mods = _shared_core()
    assert all(m in mods and s in SUITES for m, s in KNOWN_GAPS), "stale KNOWN_GAPS entry"
