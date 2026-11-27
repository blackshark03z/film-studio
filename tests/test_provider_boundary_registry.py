"""Registry data guard for docs/production/PROVIDER_BOUNDARY.md section 3.

``src/film_pipeline/providers/registry/boundary/`` holds DATA ONLY: ``schema.json`` (the capability fields every
provider declares) and one ``<provider>.json`` per provider. Nothing loads it at runtime yet. This file checks:
- the schema is a valid draft 2020-12 schema and every boundary file validates;
- every file:line the data cites exists;
- every ``"status": "code"`` value equals the constant it cites (so the data cannot drift from the code);
- ``load_registry`` does not see the boundary folder (no Muse entry, the routed key set is unchanged);
- flag-off byte-identical compile: compile output with the shipped registry wired into
  ``ScreenplayCompiler.capability_lookup`` equals output with no lookup (the default) and with a registry copy that has
  no boundary folder at all.
"""
from __future__ import annotations

import ast
import copy
import hashlib
import importlib.util
import json
import re
import shutil
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Dict, List

import pytest
from jsonschema import Draft202012Validator

from film_pipeline.providers import capability
from muse_studio.core.screenplay_compiler import ScreenplayCompiler

ROOT = Path(__file__).resolve().parents[1]
BOUNDARY = ROOT / "src/film_pipeline/providers/registry/boundary"
SCHEMA = BOUNDARY / "schema.json"
BOUNDARY_FILES = ("muse.json",)   # add <provider>.json here (PROVIDER_BOUNDARY.md section 7 step 1)
CITE = re.compile(r"((?:src|docs|tests|tools)/[\w./-]+?\.(?:py|md|json))(?::(\d+)(?:-(\d+))?)?")


def _load(name: str) -> Dict[str, Any]:
    return json.loads((BOUNDARY / name).read_text(encoding="utf-8"))


@lru_cache(maxsize=None)
def _tree(rel: str) -> ast.Module:
    return ast.parse((ROOT / rel).read_text(encoding="utf-8-sig"), filename=rel)


def _const(rel: str, name: str, cls: str | None = None) -> Any:
    """Literal value of a module-level (or class-level, when ``cls``) assignment ``name = <literal>``."""
    body: List[ast.stmt] = _tree(rel).body
    if cls is not None:
        body = next(n for n in body if isinstance(n, ast.ClassDef) and n.name == cls).body
    for node in body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == name for t in node.targets):
            return ast.literal_eval(node.value)
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", None) == name and node.value is not None:
            return ast.literal_eval(node.value)
    raise AssertionError(f"{rel}: no literal assignment {cls + '.' if cls else ''}{name}")


def _defines(rel: str, func: str) -> bool:
    return any(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == func for n in ast.walk(_tree(rel)))


BP = "src/muse_studio/core/batch_packager.py"
SC = "src/muse_studio/core/screenplay_compiler.py"
HMC = "src/muse_studio/core/headless_muse_client.py"

# One pin per "code"-status field of muse.json: value -> True when the cited code agrees.
MUSE_CODE_PINS: Dict[str, Callable[[Any], bool]] = {
    "clip_seconds": lambda v: v == [_const(BP, "duration_s", "ShotItem")] * 2
    == [_const(SC, "REQUEST_DURATION_S", "ScreenplayCompiler")] * 2,
    "max_still_refs": lambda v: v == _const("src/muse_studio/core/job_dir.py", "STILL_MAX_REFS")
    == _const("src/film_pipeline/agentic/lane_jobs.py", "STILL_MAX_REFS")
    == _const("src/muse_studio/core/ref_pack.py", "MAX_STILL_REFS"),
    # VIDEO_MAX_IMAGES counts the first frame; the field counts extra refs only
    "max_video_refs": lambda v: v == _const("src/muse_studio/core/take_chaining.py", "VIDEO_MAX_IMAGES") - 1,
    "needs_first_frame": lambda v: v is True and "first_frame = Path(shot.first_frame_path)" in (ROOT / BP).read_text(
        encoding="utf-8") and "raise FileNotFoundError" in (ROOT / BP).read_text(encoding="utf-8"),
    "supports_last_frame": lambda v: v is False and '"last_frame": None' in (ROOT / BP).read_text(encoding="utf-8"),
    "native_dialogue_audio": lambda v: v is (_const(BP, "audio_mode", "ShotItem") == "NATIVE_DIALOGUE"),
    "video_batch_size": lambda v: v == _const(BP, "MAX_BATCH_SIZE", "BatchPackager"),
    "still_batch_size": lambda v: v == _const(BP, "MAX_KEYFRAME_BATCH_SIZE", "BatchPackager"),
    "prompt_dialect": lambda v: v == "muse_screenplay"
    and any(isinstance(n, ast.ClassDef) and n.name == "ScreenplayCompiler" for n in _tree(SC).body),
    "send_transport": lambda v: v == "browser_cookie_batch_zip"
    and _defines(HMC, "generate_videos_batch") and _defines(HMC, "recover_result_zip"),
    "quota_lease_owner": lambda v: v.startswith("film_pipeline.agentic.broker")
    and _defines("src/film_pipeline/agentic/broker.py", "quota_out_backoff_s")
    and (ROOT / "src/muse_studio/core/broker_bridge.py").is_file(),
}


def test_schema_is_valid_draft_2020_12() -> None:
    Draft202012Validator.check_schema(json.loads(SCHEMA.read_text(encoding="utf-8")))


@pytest.mark.parametrize("name", BOUNDARY_FILES)
def test_boundary_file_validates(name: str) -> None:
    validator = Draft202012Validator(json.loads(SCHEMA.read_text(encoding="utf-8")))
    errors = sorted(f"{list(e.path)}: {e.message}" for e in validator.iter_errors(_load(name)))
    assert not errors, errors


def test_every_boundary_file_is_listed() -> None:
    on_disk = {p.name for p in BOUNDARY.glob("*.json")} - {SCHEMA.name}
    assert on_disk == set(BOUNDARY_FILES), "add the new provider file to BOUNDARY_FILES"


@pytest.mark.parametrize("name", BOUNDARY_FILES)
def test_cited_sources_exist(name: str) -> None:
    bad: List[str] = []
    for field, entry in _load(name)["fields"].items():
        for rel, start, end in CITE.findall(entry["source"]):
            path = ROOT / rel
            if not path.is_file():
                bad.append(f"{field}: {rel} missing")
                continue
            last = int(end or start or 0)
            if last and last > len(path.read_text(encoding="utf-8-sig").splitlines()):
                bad.append(f"{field}: {rel}:{last} past end of file")
    assert not bad, bad


def test_muse_code_values_match_the_code() -> None:
    fields = _load("muse.json")["fields"]
    code = {k for k, e in fields.items() if e["status"] == "code"}
    assert code == set(MUSE_CODE_PINS), f"every code-status field needs a pin: {sorted(code ^ set(MUSE_CODE_PINS))}"
    wrong = [k for k in sorted(code) if not MUSE_CODE_PINS[k](fields[k]["value"])]
    assert not wrong, f"muse.json disagrees with the code it cites: {wrong}"


def test_muse_daily_quota_matches_owner_decision() -> None:
    # Owner 2026-11-24 (STATUS.md): no fixed Muse daily cap; the broker carries none either
    assert _load("muse.json")["fields"]["daily_video_quota"]["value"] is None
    assert "muse" not in _const("src/film_pipeline/agentic/broker.py", "DEFAULT_DAILY_VIDEO_CAP")


def test_boundary_folder_is_not_loaded_by_the_registry() -> None:
    capability.load_registry.cache_clear()
    keys = set(capability.load_registry())
    assert all(provider != "muse" for provider, _ in keys)
    assert all(p.parent == capability.REGISTRY_DIR for p in capability.REGISTRY_DIR.glob("*.json"))
    with pytest.raises(KeyError):
        capability.get_capability("muse", None)
    assert ScreenplayCompiler.capability_lookup is None, "the compiler hook must stay off (PROVIDER_BOUNDARY.md M1)"


# ---- flag-off byte-identical compile ------------------------------------------------------------------------------

def _fixture():
    spec = importlib.util.spec_from_file_location("_pb_blocking_fixture",
                                                  ROOT / "src/muse_studio/tests/blocking_fixture.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def _digest(fx: Any, blocking: bool, rules: Dict[str, Any]) -> str:
    out = ScreenplayCompiler.compile_shots(fx.bible(blocking=blocking, extra_rules=rules), copy.deepcopy(fx.beats()),
                                           strict_bible=False)
    return hashlib.sha256(json.dumps(out, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()


@pytest.mark.parametrize("blocking", [False, True])
@pytest.mark.parametrize("rules", [{}, {"video_provider": "muse"}], ids=["default_route", "muse_route"])
def test_flag_off_compile_byte_identical(blocking: bool, rules: Dict[str, Any], tmp_path: Path,
                                         monkeypatch: pytest.MonkeyPatch) -> None:
    fx = _fixture()
    assert ScreenplayCompiler.capability_lookup is None
    baseline = _digest(fx, blocking, rules)
    assert _digest(fx, blocking, rules) == baseline, "compile is not deterministic; the byte-identical pin needs it"

    monkeypatch.setattr(ScreenplayCompiler, "capability_lookup", staticmethod(capability.get_capability))
    capability.load_registry.cache_clear()
    try:
        assert _digest(fx, blocking, rules) == baseline, "shipped registry (boundary data present) changed compile"
        bare = tmp_path / "registry"
        bare.mkdir()
        for p in capability.REGISTRY_DIR.glob("*.json"):
            shutil.copy2(p, bare / p.name)
        monkeypatch.setattr(capability, "REGISTRY_DIR", bare)
        capability.load_registry.cache_clear()
        assert _digest(fx, blocking, rules) == baseline, "registry without the boundary folder changed compile"
    finally:
        monkeypatch.undo()
        capability.load_registry.cache_clear()
