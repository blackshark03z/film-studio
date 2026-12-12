"""Guard (b) of docs/production/PROVIDER_BOUNDARY.md section 6: no provider-specific constants in shared-core modules.

An AST scan of the provider-neutral modules (stage table rows 1-6 + studio_face) for:
  CONST    an UPPER_CASE assignment of a number / number tuple whose name reads like a provider limit
           (clip, duration, refs, batch, slots, quota, cast cap, ...);
  PROVSTR  an UPPER_CASE assignment whose value is, or holds, a provider name string ("muse", "flow", ...);
  PROVCMP  a comparison against a provider name string;
  PROVDEF  a provider name used as an ``x or "muse"`` default.

Hits that exist today are allow-listed below with the date and the doc row (move) that removes them. A new hit fails;
an allow-listed hit that is gone fails too (so the list never goes stale). Entries are keyed by (file, kind, name or
enclosing function), not by line, so unrelated edits do not break the guard.

If this fails in your session: you either added a provider limit to a neutral module (read it from the capability
registry instead, PROVIDER_BOUNDARY.md section 3) or you moved/renamed an allow-listed one. In the second case update
ALLOWED here and the matching row of PROVIDER_BOUNDARY.md in the same commit.
"""
from __future__ import annotations

import ast
import re
from functools import lru_cache
from pathlib import Path
from typing import Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]

NEUTRAL_MODULES: Tuple[str, ...] = (
    # Muse core, stages 1-6 (ingest, preprod, director pass, compile, stills, keyframe checks)
    "src/muse_studio/core/script_ingestor.py",
    "src/muse_studio/core/srt_normalizer.py",
    "src/muse_studio/core/story_fact_audit.py",
    "src/muse_studio/core/preprod.py",
    "src/muse_studio/core/preprod_review.py",
    "src/muse_studio/core/preprod_axis.py",
    "src/muse_studio/core/beat_merge.py",
    "src/muse_studio/core/dialogue_budget.py",
    "src/muse_studio/core/director_pass.py",
    "src/muse_studio/core/director_treatment.py",
    "src/muse_studio/core/director_wiring.py",
    "src/muse_studio/core/model_first_contracts.py",
    "src/muse_studio/core/continuity_forensics.py",
    "src/muse_studio/core/staging.py",
    "src/muse_studio/core/blocking.py",
    "src/muse_studio/core/location_graph.py",
    "src/muse_studio/core/addressee.py",
    "src/muse_studio/core/causal_state.py",
    "src/muse_studio/core/screenplay_compiler.py",
    "src/muse_studio/core/ref_pack.py",
    "src/muse_studio/core/keyframe_composer.py",
    "src/muse_studio/core/kf_staging.py",
    "src/muse_studio/core/kf_face_check.py",
    "src/muse_studio/core/framing_gate.py",
    "src/muse_studio/core/plate_gate.py",
    "src/muse_studio/core/film_qc_engine.py",
    # AFP neutral counterparts
    "src/film_pipeline/production/interaction.py",
    "src/film_pipeline/production/continuity.py",
    "src/film_pipeline/production/defects.py",
    "src/film_pipeline/drama/axis.py",
    "src/film_pipeline/drama/generability.py",
    "src/film_pipeline/drama/autoqc.py",
    "src/film_pipeline/director_blocking.py",
    "src/film_pipeline/action_intent.py",
    "src/film_pipeline/compiler.py",
    "src/film_pipeline/agentic/causal_repair.py",
    "src/film_pipeline/agentic/kf_check.py",
)
SHARED_GLOBS: Tuple[str, ...] = ("src/studio_face/*.py",)

LIMIT_NAME = re.compile(r"(CLIP|DURATION|REFS?\b|_REFS|BATCH|SLOTS|DAILY|PER_DAY|QUOTA|CAST_IN_FRAME|"
                        r"STILL_CHARACTERS|MAX_IMAGES|REQUEST_\w*_S\b|_10S)")
PROVIDERS = frozenset({"muse", "flow", "omni", "veo", "minimax", "vilao", "sora", "kling"})

_M1 = "2026-11-27 PROVIDER_BOUNDARY.md M1 (read from the capability registry)"
# (file, kind, name-or-enclosing-function) -> why it is allowed today and which move removes it.
ALLOWED: Dict[Tuple[str, str, str], str] = {
    ("src/muse_studio/core/screenplay_compiler.py", "CONST", "SHOT_DURATIONS_S"): _M1 + "; stage 4 clip_seconds",
    ("src/muse_studio/core/screenplay_compiler.py", "CONST", "REQUEST_DURATION_S"): _M1 + "; stage 4 clip_seconds",
    ("src/muse_studio/core/screenplay_compiler.py", "CONST", "SHORT_USE_CLIP_S"): _M1 + "; stage 10 trim of 10 s raw",
    ("src/muse_studio/core/screenplay_compiler.py", "CONST", "LONG_SILENT_DURATION_S"): _M1 + "; stage 10",
    ("src/muse_studio/core/screenplay_compiler.py", "PROVDEF", "routed_cast_cap"): _M1 + "; default route is muse",
    ("src/muse_studio/core/preprod_review.py", "CONST", "MAX_CAST_IN_FRAME"): _M1 + "; duplicate D13",
    ("src/muse_studio/core/dialogue_budget.py", "CONST", "CLIP_S"): _M1 + "; stage 2, duplicate D14",
    ("src/muse_studio/core/story_fact_audit.py", "CONST", "SCENE_CARD_MIN_CLIP_S"): _M1 + "; stage 1",
    ("src/muse_studio/core/ref_pack.py", "CONST", "MAX_STILL_REFS"): _M1 + "; max_still_refs, duplicate D12",
    ("src/muse_studio/core/ref_pack.py", "CONST", "LEGACY_STILL_CHARACTERS"): _M1 + "; stage 5 max_still_refs",
    ("src/muse_studio/core/ref_pack.py", "CONST", "GROUP_STILL_CHARACTERS"): _M1 + "; stage 5 max_still_refs",
    ("src/muse_studio/core/keyframe_composer.py", "CONST", "MAX_STILL_CHARACTERS"): _M1 + "; stage 5",
    ("src/film_pipeline/drama/generability.py", "PROVSTR", "RULES_MODEL"):
        "2026-11-27 PROVIDER_BOUNDARY.md M3 (one generability rule table keyed by provider); duplicate D2",
}

Hit = Tuple[str, str, str, int]   # (file, kind, name, line)


def _module_files() -> List[str]:
    files = list(NEUTRAL_MODULES)
    for pattern in SHARED_GLOBS:
        files += sorted(p.relative_to(ROOT).as_posix() for p in ROOT.glob(pattern))
    return files


def _is_number(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant):
        return isinstance(node.value, (int, float)) and not isinstance(node.value, bool)
    if isinstance(node, (ast.Tuple, ast.List)):
        return bool(node.elts) and all(_is_number(e) for e in node.elts)
    if isinstance(node, ast.UnaryOp):
        return _is_number(node.operand)
    return False


def _provider_str(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.strip().lower() in PROVIDERS


def _holds_provider_str(node: ast.AST) -> bool:
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return any(_provider_str(e) for e in node.elts)
    return _provider_str(node)


class _Scanner(ast.NodeVisitor):
    def __init__(self, rel: str) -> None:
        self.rel = rel
        self.scope: List[str] = ["<module>"]
        self.hits: List[Hit] = []

    def _func(self, node: ast.AST) -> None:
        self.scope.append(getattr(node, "name", "?"))
        self.generic_visit(node)
        self.scope.pop()

    visit_FunctionDef = visit_AsyncFunctionDef = _func

    def _assign(self, targets: List[ast.AST], value: Optional[ast.AST], line: int) -> None:
        if value is None:
            return
        for t in targets:
            name = getattr(t, "id", None) or getattr(t, "attr", None)
            if not name or not name.isupper():
                continue
            if LIMIT_NAME.search(name) and _is_number(value):
                self.hits.append((self.rel, "CONST", name, line))
            elif _holds_provider_str(value):
                self.hits.append((self.rel, "PROVSTR", name, line))

    def visit_Assign(self, node: ast.Assign) -> None:
        self._assign(node.targets, node.value, node.lineno)
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self._assign([node.target], node.value, node.lineno)
        self.generic_visit(node)

    def visit_Compare(self, node: ast.Compare) -> None:
        if any(_holds_provider_str(c) for c in [node.left, *node.comparators]):
            self.hits.append((self.rel, "PROVCMP", self.scope[-1], node.lineno))
        self.generic_visit(node)

    def visit_BoolOp(self, node: ast.BoolOp) -> None:
        if isinstance(node.op, ast.Or) and any(_provider_str(v) for v in node.values):
            self.hits.append((self.rel, "PROVDEF", self.scope[-1], node.lineno))
        self.generic_visit(node)


@lru_cache(maxsize=1)
def scan() -> Tuple[Hit, ...]:
    hits: List[Hit] = []
    for rel in _module_files():
        path = ROOT / rel
        scanner = _Scanner(rel)
        scanner.visit(ast.parse(path.read_text(encoding="utf-8-sig"), filename=rel))
        hits += scanner.hits
    return tuple(hits)


def test_neutral_modules_exist() -> None:
    missing = [rel for rel in NEUTRAL_MODULES if not (ROOT / rel).is_file()]
    assert not missing, f"neutral module moved or renamed, update NEUTRAL_MODULES + PROVIDER_BOUNDARY.md: {missing}"


def test_no_new_provider_constants_in_neutral_modules() -> None:
    new = sorted({f"{f}:{line} {kind} {name}" for f, kind, name, line in scan() if (f, kind, name) not in ALLOWED})
    assert not new, ("provider-specific value in a provider-neutral module (PROVIDER_BOUNDARY.md section 6b). Read it "
                     "from the capability registry, or allow-list it with a date + doc row:\n" + "\n".join(new))


def test_allow_list_not_stale() -> None:
    found = {(f, kind, name) for f, kind, name, _ in scan()}
    stale = sorted(f"{k} ({why})" for k, why in ALLOWED.items() if k not in found)
    assert not stale, ("allow-listed constant is gone: remove it from ALLOWED and mark the PROVIDER_BOUNDARY.md row "
                       "done:\n" + "\n".join(stale))


def test_allow_list_entries_are_dated_and_cite_the_doc() -> None:
    bad = [k for k, why in ALLOWED.items() if not re.match(r"\d{4}-\d{2}-\d{2} PROVIDER_BOUNDARY\.md ", why)]
    assert not bad, bad
