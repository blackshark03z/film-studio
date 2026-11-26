"""M3 plan section 4: the AFP / Muse import boundary is a property of the code, not only of the launch command.

(1) AST: no `film_pipeline` or `film_studio` module imports `muse_studio` or `core`; no `muse_studio` module
    (tests included) imports `film_pipeline`, except the named cross-package contract tests (`_CROSS_PACKAGE_TESTS`),
    which check both sides of the AFP/Muse lane contract in one process. Production Muse code has no exception.
(2) Runtime: with `sys.path` holding `src` only (never `src/muse_studio`), our AFP-side packages import cleanly and
    `core` never enters `sys.modules`.
"""
from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
_DYNAMIC_IMPORTERS = {"import_module", "__import__"}


def _py_files(package: str):
    return sorted(p for p in (SRC / package).rglob("*.py") if "__pycache__" not in p.parts)


def _imported_top_levels(path: Path) -> set[str]:
    """Top-level names imported by absolute `import`/`from`, plus string literals given to import_module/__import__."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                names.add(node.module.split(".")[0])
        elif isinstance(node, ast.Call):
            func = node.func
            fname = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if fname in _DYNAMIC_IMPORTERS and node.args and isinstance(node.args[0], ast.Constant) \
                    and isinstance(node.args[0].value, str):
                names.add(node.args[0].value.split(".")[0])
    return names


# B7 (2026-11-23): Round A/B lane-contract tests that need both packages in one process. Test code only; adding a file
# here is a reviewed decision. A file that stops importing `film_pipeline` must be removed (checked below).
_CROSS_PACKAGE_TESTS = {
    "muse_studio/tests/test_round_a_lane_muse.py",
    "muse_studio/tests/test_round_b_contract_muse.py",
    "muse_studio/tests/test_round_b_halt_muse.py",
    # 2026-11-27: the registry's max_cast_in_frame field reaches the compiler's injected capability_lookup
    "muse_studio/tests/test_wp_o_prompt_consistency.py",
    # 2026-11-27: presence_edge_v1 - the AFP kf_check / take_judge face gates accept the staged edge person
    "muse_studio/tests/test_presence_edge_v1.py",
    # 2026-11-27: take_drift_gate_v1 - AFP kf_check drift codes, autoqc and lane_autopilot re-route contract
    "muse_studio/tests/test_take_drift_gate_v1.py",
    "muse_studio/tests/test_take_drift_take_v1.py",
}


def _violations(package: str, forbidden: set[str], allowed: frozenset[str] = frozenset()) -> list[str]:
    out = []
    for path in _py_files(package):
        if path.relative_to(SRC).as_posix() in allowed:
            continue
        bad = _imported_top_levels(path) & forbidden
        if bad:
            out.append(f"{path.relative_to(SRC.parent).as_posix()}: {sorted(bad)}")
    return out


def test_scan_covers_the_packages():
    assert len(_py_files("film_pipeline")) > 50
    assert _py_files("film_studio")
    assert len(_py_files("muse_studio")) > 30


def test_afp_packages_never_import_muse_or_core():
    assert _violations("film_pipeline", {"muse_studio", "core"}) == []
    assert _violations("film_studio", {"muse_studio", "core"}) == []


def test_muse_never_imports_film_pipeline():
    assert _violations("muse_studio", {"film_pipeline"}, frozenset(_CROSS_PACKAGE_TESTS)) == []


def test_the_cross_package_allow_list_is_tests_only_and_still_needed():
    assert all(name.startswith("muse_studio/tests/") for name in _CROSS_PACKAGE_TESTS)
    for name in _CROSS_PACKAGE_TESTS:
        assert "film_pipeline" in _imported_top_levels(SRC / name), f"{name} no longer imports it: drop it from the list"


# Round B (A1): `core/broker_bridge.py` is the ONLY muse_studio file whose text names the AFP package, even as a string.
# PRE-EXISTING mentions that predate the bridge (not touched in A1; the TL decides whether to rewrite them): the
# runtime import guard's origin-name tuple and the bootstrap test's scratch-package fixtures.
_BRIDGE = "muse_studio/core/broker_bridge.py"
_PRE_EXISTING_MENTIONS = {
    "muse_studio/_runtime_bootstrap.py",
    "muse_studio/tests/test_m3_runtime_bootstrap.py",
    # asserts the lock helper never imports the AFP package, so it must name it
    "muse_studio/tests/test_film_ledger_lock_muse.py",
} | _CROSS_PACKAGE_TESTS


def _files_naming(package: str, needle: str) -> set[str]:
    return {p.relative_to(SRC).as_posix() for p in _py_files(package) if needle in p.read_text(encoding="utf-8")}


def test_only_broker_bridge_names_film_pipeline():
    named = _files_naming("muse_studio", "film_pipeline")
    assert _BRIDGE in named, "the bridge must name the AFP package it runs"
    assert named - {_BRIDGE} <= _PRE_EXISTING_MENTIONS, sorted(named - {_BRIDGE} - _PRE_EXISTING_MENTIONS)


def test_no_new_muse_file_names_film_pipeline_beyond_the_bridge():
    """Narrow the allow-list: a pre-existing mention that disappears must be removed from `_PRE_EXISTING_MENTIONS`."""
    named = _files_naming("muse_studio", "film_pipeline")
    assert _PRE_EXISTING_MENTIONS <= named, sorted(_PRE_EXISTING_MENTIONS - named)


def test_afp_packages_import_with_src_only_and_no_core():
    code = """
import importlib.util, sys
src = sys.argv[1]
norm = lambda p: p.replace(chr(92), "/").rstrip("/")
# `src` first; stdlib and site-packages stay, but never `src/muse_studio` (Muse's own fallback path) or the cwd.
sys.path[:] = [src] + [p for p in sys.path if p and not norm(p).endswith("muse_studio")]
assert not any(norm(p).endswith("muse_studio") for p in sys.path), sys.path
import film_pipeline, film_studio, film_studio.cli, film_studio.paths, film_studio.runtime
assert "core" not in sys.modules, "core was imported"
assert importlib.util.find_spec("core") is None, "core resolves on sys.path"
print("OK")
"""
    r = subprocess.run([sys.executable, "-c", code, str(SRC)], cwd=str(SRC.parent), capture_output=True, text=True,
                       timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.strip() == "OK"
