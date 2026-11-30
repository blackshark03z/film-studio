"""R0 guards of docs/production/RULE_SCOPE_AUDIT.md section 4.3 (tests 1-4, 8, 10; 11-12 as strict expected-fail).

Why: a rule that belongs to one video route (Muse: 10 s clip, 3 refs, no subtitles) must not creep into the shared
stages (ingest, preprod, director, compile, stills, QC) unnoticed. These tests change no behaviour; they only fail when
the shared modules gain a new provider-specific constant, phrase, default or import.

Allow-list: ``tests/fixtures/rule_scope_allowlist.json`` holds today's hits. Each entry names the audit WP that removes
it. A new hit fails; an entry whose hit is gone fails too (so the list only shrinks). Entries are keyed by
(file, kind, name), by (file, literal hash) for prose, never by line number.

If a guard fails in your session: either you added a provider-specific value to a shared module (read it from the
capability profile instead, RULE_SCOPE_AUDIT.md section 3), or you moved/renamed an allow-listed one. In the second
case run ``python tests/test_rule_scope_guards.py --write-allowlist`` and review the JSON diff in the same commit.

Tests 11 and 12 are R6's acceptance (astra r2-15). They are ``xfail(strict=True)``: they fail on a behaviour assertion
today and turn into a strict failure (XPASS) the moment R6 fixes the behaviour, which tells R6 to drop the marker.
"""
from __future__ import annotations

import ast
import copy
import hashlib
import importlib.util
import json
import re
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Set, Tuple

import pytest

ROOT = Path(__file__).resolve().parents[1]
ALLOWLIST_PATH = Path(__file__).resolve().parent / "fixtures" / "rule_scope_allowlist.json"
CORE = "src/muse_studio/core/"


def _load_module(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


PB = _load_module("_rsg_provider_boundary_constants", Path(__file__).resolve().parent / "test_provider_boundary_constants.py")

# audit GAP-2: the nine modules the old list omitted
NINE_MODULES: Tuple[str, ...] = tuple(CORE + m + ".py" for m in (
    "preprod_director", "shot_design", "muse_io_budget", "take_chaining", "take_review", "take_verdict",
    "scene_row_review", "master_assembler", "srt_diarizer"))
SCAN_MODULES: Tuple[str, ...] = tuple(PB.NEUTRAL_MODULES) + NINE_MODULES

# audit GAP-1: names the old LIMIT_NAME missed
LIMIT_NAME = re.compile(PB.LIMIT_NAME.pattern + r"|TRIM|HOLD|WORDS_PER|WINDOW_S|FIT_\w*_S|CAST_MAX|MEMBERS|MAX_ACTIONS|"
                        r"CHAIN_MAX_S|MAX_WORDS")
LOWER_DURATION = re.compile(r"^(clip_s|clip_seconds|\w*duration\w*_s|\w*_duration_s)$")
BUDGET_NAME = re.compile(r"BUDGET")
PARAM_NAME = re.compile(r"^(clip_s|clip_seconds|duration\w*|\w+_duration_s|hold\w*)$")
STATIC_PROVIDERS = frozenset(PB.PROVIDERS | {"seedance"})   # audit GAP-5; the registry adds the rest at run time


def provider_ids() -> frozenset:
    """Every provider id the repo knows: registry entries + boundary data files + the static floor above."""
    from film_pipeline.providers import capability
    ids: Set[str] = set(STATIC_PROVIDERS)
    ids.update(str(p).lower() for p, _ in capability.load_registry())
    ids.update(p.stem.lower() for p in (capability.REGISTRY_DIR / "boundary").glob("*.json") if p.stem != "schema")
    return frozenset(ids)


def _files() -> List[str]:
    files = list(SCAN_MODULES)
    for pattern in PB.SHARED_GLOBS:
        files += sorted(p.relative_to(ROOT).as_posix() for p in ROOT.glob(pattern))
    return files


@lru_cache(maxsize=None)
def _tree(rel: str) -> ast.Module:
    return ast.parse((ROOT / rel).read_text(encoding="utf-8-sig"), filename=rel)


# ---- test 1: constants / provider strings / budgets -----------------------------------------------------------------
def _is_budget_dict(node: ast.AST) -> bool:
    return isinstance(node, ast.Dict) and bool(node.values) and all(
        PB._is_number(v) or (isinstance(v, ast.Dict) and _is_budget_dict(v)) for v in node.values)


class _ConstScanner(ast.NodeVisitor):
    def __init__(self, rel: str, providers: frozenset) -> None:
        self.rel, self.providers = rel, providers
        self.scope: List[str] = ["<module>"]
        self.hits: List[Tuple[str, str, str, int]] = []

    def _prov(self, node: ast.AST) -> Optional[str]:
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.strip().lower() in self.providers:
            return node.value.strip().lower()
        return None

    def _holds(self, node: ast.AST) -> Optional[str]:
        if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
            return next((p for e in node.elts if (p := self._prov(e))), None)
        return self._prov(node)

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
            if not name:
                continue
            if name.isupper():
                if LIMIT_NAME.search(name) and PB._is_number(value):
                    self.hits.append((self.rel, "CONST", name, line))
                elif (LIMIT_NAME.search(name) or BUDGET_NAME.search(name)) and _is_budget_dict(value):
                    self.hits.append((self.rel, "BUDGET", name, line))
                elif self._holds(value):
                    self.hits.append((self.rel, "PROVSTR", name, line))
            elif LOWER_DURATION.match(name) and PB._is_number(value):
                self.hits.append((self.rel, "CONSTLC", name, line))

    def visit_Assign(self, node: ast.Assign) -> None:
        self._assign(node.targets, node.value, node.lineno)
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self._assign([node.target], node.value, node.lineno)
        self.generic_visit(node)

    def visit_Compare(self, node: ast.Compare) -> None:
        for c in [node.left, *node.comparators]:
            if p := self._holds(c):
                self.hits.append((self.rel, "PROVCMP", f"{self.scope[-1]}|{p}", node.lineno))
        self.generic_visit(node)

    def visit_BoolOp(self, node: ast.BoolOp) -> None:
        if isinstance(node.op, ast.Or):
            for v in node.values:
                if p := self._prov(v):
                    self.hits.append((self.rel, "PROVDEF", f"{self.scope[-1]}|{p}", node.lineno))
        self.generic_visit(node)


def scan_constants(providers: Optional[frozenset] = None, files: Optional[List[str]] = None,
                   trees: Optional[Dict[str, ast.Module]] = None) -> List[Tuple[str, str, str, int]]:
    providers = providers if providers is not None else provider_ids()
    hits: List[Tuple[str, str, str, int]] = []
    for rel in files if files is not None else _files():
        sc = _ConstScanner(rel, providers)
        sc.visit(trees[rel] if trees else _tree(rel))
        hits += sc.hits
    return hits


# ---- test 2: prose scan ---------------------------------------------------------------------------------------------
_NUM = r"\d+(?:\.\d+)?"
PROSE_PATTERNS: Dict[str, re.Pattern] = {
    "seconds": re.compile(rf"\b{_NUM}(?:\s*[-–]\s*{_NUM})?\s*(?:s|sec|secs|seconds?)\b"),
    "timeline": re.compile(rf"\[\s*(?:{_NUM}|\{{\}})\s*[-–]\s*(?:{_NUM}|\{{\}})\s*s\s*\]"),
    "muse": re.compile(r"\bMuse\b"),
    "video_model": re.compile(r"image-to-video|video model", re.I),
}
PROSE_MUST_MATCH = ("shot of exactly 10 seconds", "[0.5-9s]", "fits a 10 s clip", "[0.5-{}s]",
                    "image-to-video model with 5-10 s shots", "Muse always returns 10 s", "a 4.5s trim")
PROSE_MUST_NOT_MATCH = ("Andre stands by the fence post.", "two people in frame", "sixty percent of the frame",
                        "the Museum door", "use the 3 refs")


def prose_kinds(text: str) -> List[str]:
    return [k for k, rx in PROSE_PATTERNS.items() if rx.search(text)]


def _template_hash(text: str) -> str:
    return hashlib.sha1(" ".join(text.split()).encode("utf-8")).hexdigest()[:12]


class _ProseScanner(ast.NodeVisitor):
    """String literals and f-strings (formatted values become ``{}``). Docstrings are documentation, not prompts."""

    def __init__(self) -> None:
        self.found: List[str] = []

    @staticmethod
    def _doc_nodes(tree: ast.AST) -> Set[int]:
        out: Set[int] = set()
        for n in ast.walk(tree):
            if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and n.body:
                first = n.body[0]
                if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                    out.add(id(first.value))
        return out

    def run(self, tree: ast.AST) -> List[str]:
        self.skip = self._doc_nodes(tree)
        self.visit(tree)
        return self.found

    def visit_Constant(self, node: ast.Constant) -> None:
        if isinstance(node.value, str) and id(node) not in self.skip and len(node.value) >= 6:
            self.found.append(node.value)

    def visit_JoinedStr(self, node: ast.JoinedStr) -> None:
        parts = []
        for v in node.values:
            if isinstance(v, ast.Constant) and isinstance(v.value, str):
                parts.append(v.value)
            else:
                parts.append("{}")
                if isinstance(v, ast.FormattedValue):
                    self.visit(v.value)
        text = "".join(parts)
        if len(text) >= 6:
            self.found.append(text)


def scan_prose(files: Optional[List[str]] = None) -> Dict[Tuple[str, str], Tuple[str, List[str]]]:
    """(file, template hash) -> (sample text, pattern kinds)."""
    out: Dict[Tuple[str, str], Tuple[str, List[str]]] = {}
    for rel in files if files is not None else _files():
        for text in _ProseScanner().run(_tree(rel)):
            kinds = prose_kinds(text)
            if kinds:
                out.setdefault((rel, _template_hash(text)), (" ".join(text.split())[:90], kinds))
    return out


# ---- test 3: parameter defaults -------------------------------------------------------------------------------------
def scan_param_defaults(files: Optional[List[str]] = None) -> Set[Tuple[str, str, str]]:
    out: Set[Tuple[str, str, str]] = set()
    for rel in files if files is not None else _files():
        for fn in ast.walk(_tree(rel)):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            a = fn.args
            positional = [*a.posonlyargs, *a.args]
            pairs = list(zip(positional[len(positional) - len(a.defaults):], a.defaults))
            pairs += [(arg, d) for arg, d in zip(a.kwonlyargs, a.kw_defaults) if d is not None]
            for arg, default in pairs:
                if PARAM_NAME.match(arg.arg) and PB._is_number(default):
                    out.add((rel, "PARAMDEF", f"{fn.name}.{arg.arg}"))
    return out


# ---- test 10: shared modules do not import provider-specific code -------------------------------------------------
BANNED_SEGMENTS = frozenset({"muse_io_budget", "batch_packager", "take_chaining"})


def _banned_import(module: str, level: int, alias: str) -> Optional[str]:
    full = f"{module}.{alias}" if module else alias
    segs = full.split(".")
    for seg in segs:
        if seg in BANNED_SEGMENTS:
            return seg
    if full.startswith("film_pipeline.providers") or (level > 0 and segs[0] == "providers"):
        return "film_pipeline.providers"
    return None


def scan_imports(files: Optional[List[str]] = None) -> Set[Tuple[str, str, str]]:
    out: Set[Tuple[str, str, str]] = set()

    class V(ast.NodeVisitor):
        def __init__(self, rel: str) -> None:
            self.rel, self.scope = rel, ["<module>"]

        def _func(self, node: ast.AST) -> None:
            self.scope.append(getattr(node, "name", "?"))
            self.generic_visit(node)
            self.scope.pop()

        visit_FunctionDef = visit_AsyncFunctionDef = _func

        def visit_Import(self, node: ast.Import) -> None:
            for al in node.names:
                if t := _banned_import("", 0, al.name):
                    out.add((self.rel, f"{t}@{self.scope[-1]}", "IMPORT"))

        def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
            for al in node.names:
                if t := _banned_import(node.module or "", node.level, al.name):
                    out.add((self.rel, f"{t}@{self.scope[-1]}", "IMPORT"))

    for rel in files if files is not None else _files():
        V(rel).visit(_tree(rel))
    return {(f, "IMPORT", n) for f, n, _ in out}


# ---- allow-list -----------------------------------------------------------------------------------------------------
@lru_cache(maxsize=1)
def allowlist() -> Dict[str, List[Dict[str, Any]]]:
    return json.loads(ALLOWLIST_PATH.read_text(encoding="utf-8"))


def _keys(section: str, *fields: str) -> Set[Tuple[str, ...]]:
    return {tuple(e[f] for f in fields) for e in allowlist()[section]}


def _generate() -> Dict[str, List[Dict[str, Any]]]:
    """Today's hits as allow-list entries. Reviewed ``wp``/``why`` of entries already on disk are kept."""
    old: Dict[Tuple[str, ...], Dict[str, Any]] = {}
    if ALLOWLIST_PATH.is_file():
        for section, rows in json.loads(ALLOWLIST_PATH.read_text(encoding="utf-8")).items():
            for e in rows:
                old[(section, *(e.get(k, "") for k in ("file", "kind", "name", "hash")))] = e
    today = "2026-11-30 RULE_SCOPE_AUDIT.md section 4.3"

    def default_wp(section: str, e: Dict[str, Any]) -> str:
        """The audit WP expected to remove the hit (a first estimate; a reviewer may change it in the JSON)."""
        f, n = e["file"], e.get("name", "")
        if section == "imports":
            return "R6" if n.startswith("take_chaining") else "R3"     # chaining across routes is R6 / test 9
        if section == "prose":
            if f.endswith(("preprod.py", "preprod_review.py", "preprod_director.py", "shot_design.py")):
                return "R5"                                           # preprod simplification + keyed rater
            return "R4" if f.endswith("beat_merge.py") else "R3"
        if section == "constants" and re.search(r"TRIM|HOLD|MAX_ACTIONS|CHAIN_MAX|WORDS_PER|MAX_WORDS|WINDOW", n):
            return "R4"                                               # hold_s / max_actions by shot type
        return "R3"                                                   # capability profile as data
    out: Dict[str, List[Dict[str, Any]]] = {"constants": [], "prose": [], "param_defaults": [], "imports": []}

    def entry(section: str, e: Dict[str, Any], test: int) -> None:
        prev = old.get((section, e["file"], e.get("kind", ""), e.get("name", ""), e.get("hash", "")))
        e["wp"] = prev["wp"] if prev else default_wp(section, e)
        e["why"] = prev["why"] if prev else f"{today} test {test}; today's hit, removed by {e['wp']}"
        out[section].append(e)

    for f, kind, name in sorted({(f, k, n) for f, k, n, _ in scan_constants()}):
        entry("constants", {"file": f, "kind": kind, "name": name}, 1)
    for (f, h), (sample, kinds) in sorted(scan_prose().items()):
        entry("prose", {"file": f, "kind": "+".join(kinds), "hash": h, "sample": sample}, 2)
    for f, kind, name in sorted(scan_param_defaults()):
        entry("param_defaults", {"file": f, "kind": kind, "name": name}, 3)
    for f, kind, name in sorted(scan_imports()):
        entry("imports", {"file": f, "kind": kind, "name": name}, 10)
    return out


# ---- tests: scanners prove themselves on fixtures --------------------------------------------------------------------
@pytest.mark.parametrize("text", PROSE_MUST_MATCH)
def test_prose_regex_catches_known_phrases(text: str) -> None:
    assert prose_kinds(text), text


@pytest.mark.parametrize("text", PROSE_MUST_NOT_MATCH)
def test_prose_regex_ignores_plain_text(text: str) -> None:
    assert not prose_kinds(text), text


def test_prose_scanner_rebuilds_fstrings_and_skips_docstrings() -> None:
    tree = ast.parse('"""doc: 10 s clip"""\ndef f(dur):\n    """doc: Muse"""\n    return f"timeline [0.5-{dur - 0.5}s] and " "fits a 10 s clip"\n')
    found = _ProseScanner().run(tree)
    assert found == ["timeline [0.5-{}s] and fits a 10 s clip"]   # implicit concatenation is one literal; docstrings skipped
    assert {"timeline", "seconds"} <= set(prose_kinds(found[0]))


def test_constant_scanner_fixture_cases() -> None:
    src = ('SILENT_CHAIN_MAX_S = 6.0\nWIDE_DIALOGUE_MAX_WORDS = 22\nshot_duration_s = 10.0\n'
           'BEAT_TRIM_BUDGET = {"WS": 5.0, "MS": 4.0}\nROUTE = ("seedance", "x")\n'
           'def f(clip_s: float = 10.0, hold_s=None, duration=4):\n    return x or "seedance"\n')
    tree = ast.parse(src)
    got = {(k, n) for _, k, n, _ in scan_constants(frozenset({"seedance"}), ["x.py"], {"x.py": tree})}
    assert {("CONST", "SILENT_CHAIN_MAX_S"), ("CONST", "WIDE_DIALOGUE_MAX_WORDS"), ("CONSTLC", "shot_duration_s"),
            ("BUDGET", "BEAT_TRIM_BUDGET"), ("PROVSTR", "ROUTE"), ("PROVDEF", "f|seedance")} <= got


def test_import_scanner_fixture_cases() -> None:
    for module, level, alias, want in (
        ("muse_studio.core.muse_io_budget", 0, "BUDGETS", "muse_io_budget"),
        ("", 1, "take_chaining", "take_chaining"),
        ("core", 0, "batch_packager", "batch_packager"),
        ("film_pipeline.providers.capability", 0, "get_capability", "film_pipeline.providers"),
        ("film_pipeline", 0, "providers", "film_pipeline.providers"),
        ("film_pipeline", 0, "compiler", None),
        ("providers.capability", 1, "x", "film_pipeline.providers"),
        ("muse_studio.core.beat_merge", 0, "merge", None),
    ):
        assert _banned_import(module, level, alias) == want, (module, level, alias)


def test_provider_ids_follow_the_registry() -> None:
    ids = provider_ids()
    assert {"muse", "flow", "minimax", "vilao", "seedance"} <= ids   # registry entries + boundary file + GAP-5 floor


def test_scanned_modules_exist() -> None:
    missing = [m for m in SCAN_MODULES if not (ROOT / m).is_file()]
    assert not missing, f"moved or renamed shared module, update NEUTRAL_MODULES / NINE_MODULES: {missing}"


# ---- test 1 -----------------------------------------------------------------------------------------------------------
def test_rule_scope_constants_ext() -> None:
    allowed = _keys("constants", "file", "kind", "name")
    hits = scan_constants()
    new = sorted({f"{f}:{line} {kind} {name}" for f, kind, name, line in hits if (f, kind, name) not in allowed})
    assert not new, ("provider-specific value in a shared module (RULE_SCOPE_AUDIT.md section 4.3 test 1). Read it from "
                     "the capability profile, or allow-list it with a removing WP:\n" + "\n".join(new))
    found = {(f, k, n) for f, k, n, _ in hits}
    stale = sorted(f"{k}" for k in allowed - found)
    assert not stale, "allow-listed constant is gone, remove it from rule_scope_allowlist.json:\n" + "\n".join(map(str, stale))


# ---- test 2 -----------------------------------------------------------------------------------------------------------
def test_rule_scope_prose_scan() -> None:
    allowed = _keys("prose", "file", "hash")
    hits = scan_prose()
    new = sorted(f"{f} [{'+'.join(kinds)}] {sample!r}" for (f, h), (sample, kinds) in hits.items() if (f, h) not in allowed)
    assert not new, ("provider/seconds phrase in a prompt string of a shared module (test 2). Move it behind the profile "
                     "or allow-list it:\n" + "\n".join(new))
    stale = sorted(map(str, allowed - set(hits)))
    assert not stale, "allow-listed prose is gone or reworded, update rule_scope_allowlist.json:\n" + "\n".join(stale)


# ---- test 3 -----------------------------------------------------------------------------------------------------------
def test_rule_scope_param_defaults() -> None:
    allowed = _keys("param_defaults", "file", "kind", "name")
    hits = scan_param_defaults()
    new = sorted(map(str, hits - allowed))
    assert not new, "numeric default on a clip/duration/hold parameter of a shared module (test 3):\n" + "\n".join(new)
    stale = sorted(map(str, allowed - hits))
    assert not stale, "allow-listed default is gone:\n" + "\n".join(stale)


# ---- test 10 ----------------------------------------------------------------------------------------------------------
def test_shared_no_provider_import() -> None:
    allowed = _keys("imports", "file", "kind", "name")
    hits = scan_imports()
    new = sorted(map(str, hits - allowed))
    assert not new, ("shared module imports provider-specific code (muse_io_budget, batch_packager, take_chaining, "
                     "film_pipeline.providers.*) (test 10):\n" + "\n".join(new))
    stale = sorted(map(str, allowed - hits))
    assert not stale, "allow-listed import is gone:\n" + "\n".join(stale)


def test_allow_list_entries_name_a_removing_wp_and_cite_the_audit() -> None:
    bad: List[str] = []
    for section, rows in allowlist().items():
        for e in rows:
            if not re.fullmatch(r"R[1-6]|stage-opt", e.get("wp", "")):
                bad.append(f"{section}: {e.get('file')} {e.get('name') or e.get('hash')}: wp={e.get('wp')!r}")
            if not re.match(r"\d{4}-\d{2}-\d{2} (RULE_SCOPE_AUDIT|PROVIDER_BOUNDARY)\.md ", e.get("why", "")):
                bad.append(f"{section}: {e.get('file')}: why must start with a date and the doc name")
    assert not bad, "\n".join(bad[:20])


def test_allow_list_matches_generator_inputs() -> None:
    """The JSON is exactly what the generator would write for today's code (no hand-added rows that hide a hit)."""
    gen = _generate()
    for section in gen:
        have = sorted(json.dumps({k: e[k] for k in e if k not in ("wp", "why")}, sort_keys=True) for e in allowlist()[section])
        want = sorted(json.dumps({k: e[k] for k in e if k not in ("wp", "why")}, sort_keys=True) for e in gen[section])
        assert have == want, f"{section}: rerun `python tests/test_rule_scope_guards.py --write-allowlist` and review the diff"


# ---- test 4: capability consistency ---------------------------------------------------------------------------------
def _const(rel: str, name: str, cls: Optional[str] = None) -> Any:
    body: List[ast.stmt] = _tree(rel).body
    if cls is not None:
        body = next(n for n in body if isinstance(n, ast.ClassDef) and n.name == cls).body
    for node in body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == name for t in node.targets):
            return ast.literal_eval(node.value)
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", None) == name and node.value is not None:
            return ast.literal_eval(node.value)
    raise AssertionError(f"{rel}: no literal assignment {cls + '.' if cls else ''}{name}")


_SC, _BP = CORE + "screenplay_compiler.py", CORE + "batch_packager.py"

# muse.json field -> code constants that carry the same fact. Each must equal the field (after ``adapt``) or sit in
# DIVERGENCES below with its pinned current value and the reason; a value that moves without the list fails.
EQUAL_TO_MUSE_FIELD: List[Tuple[str, Any, Any]] = [
    ("clip_seconds", lambda: _const(_SC, "REQUEST_DURATION_S", "ScreenplayCompiler"), lambda v: v[0]),
    ("clip_seconds", lambda: _const(CORE + "dialogue_budget.py", "CLIP_S"), lambda v: v[0]),
    ("clip_seconds", lambda: _const(_SC, "LONG_SILENT_DURATION_S", "ScreenplayCompiler"), lambda v: v[0]),
    ("max_still_refs", lambda: _const(CORE + "ref_pack.py", "MAX_STILL_REFS"), lambda v: v),
    ("max_video_refs", lambda: _const(CORE + "take_chaining.py", "VIDEO_MAX_IMAGES") - 1, lambda v: v),
    ("video_batch_size", lambda: _const(_BP, "MAX_BATCH_SIZE", "BatchPackager"), lambda v: v),
    ("still_batch_size", lambda: _const(_BP, "MAX_KEYFRAME_BATCH_SIZE", "BatchPackager"), lambda v: v),
]
# (file, constant) -> (pinned value, why it is not the muse.json value). Cast is compared per meaning (audit r2-17):
# several values answer different questions, so cast is not one divergence.
DIVERGENCES: Dict[Tuple[str, str], Tuple[Any, str]] = {
    (_SC, "SHOT_DURATIONS_S"): ((5.0, 10.0), "allowed shot lengths; muse.json clip_seconds is the request length"),
    (_SC, "SHORT_USE_CLIP_S"): (5.0, "authored short use: a 5 s clip trimmed to 4.5 s"),
    (CORE + "preprod_review.py", "MAX_CAST_IN_FRAME"): (3, "non_wide_warn: warn above 3 in a non-wide; muse.json max_cast_in_frame is unverified"),
    (CORE + "keyframe_composer.py", "MAX_STILL_CHARACTERS"): (2, "people per still on the single-still path, not the ref slot count"),
    (CORE + "ref_pack.py", "LEGACY_STILL_CHARACTERS"): (2, "people per legacy still"),
    (CORE + "ref_pack.py", "GROUP_STILL_CHARACTERS"): (3, "people per group still"),
}


def test_capability_consistency() -> None:
    fields = json.loads((ROOT / "src/film_pipeline/providers/registry/boundary/muse.json").read_text(encoding="utf-8"))["fields"]
    bad: List[str] = []
    for field, getter, adapt in EQUAL_TO_MUSE_FIELD:
        code = getter()
        if adapt(fields[field]["value"]) != code:
            bad.append(f"{field}: muse.json {fields[field]['value']!r} vs code {code!r}")
    for (rel, name), (pinned, why) in DIVERGENCES.items():
        cls = "ScreenplayCompiler" if rel == _SC else None
        now = _const(rel, name, cls)
        if now != pinned:
            bad.append(f"{rel}:{name} moved from {pinned!r} to {now!r}; it is a named divergence ({why}), update the "
                       "list and say whether muse.json changes too")
    assert not bad, "muse.json and the shared code disagree:\n" + "\n".join(bad)


# ---- test 8: the Muse subtitle ban survives -------------------------------------------------------------------------
def _fixture() -> Any:
    return _load_module("_rsg_blocking_fixture", ROOT / "src/muse_studio/tests/blocking_fixture.py")


@pytest.mark.parametrize("rules", [
    {}, {"video_provider": "muse"},
    {"text": {"diegetic_text": True}},                         # future capability: a readable-text route must not drop the ban
    {"video_provider": "muse", "text": {"diegetic_text": False}},
], ids=["default", "muse", "diegetic_on", "muse_diegetic_off"])
def test_subtitle_ban_survives_in_every_prompt(rules: Dict[str, Any]) -> None:
    from muse_studio.core.screenplay_compiler import ScreenplayCompiler
    fx = _fixture()
    shots = ScreenplayCompiler.compile_shots(fx.bible(blocking=False, extra_rules=rules), copy.deepcopy(fx.beats()),
                                             strict_bible=False)["shots"]
    assert shots, "fixture compiled no shots"
    dialogue = [s for s in shots if (s.get("dialogue") or "").strip()]
    silent = [s for s in shots if not (s.get("dialogue") or "").strip()]
    assert dialogue and silent, "the fixture must hold both dialogue and silent shots"
    missing = [s["shot_id"] for s in shots if "subtitles" not in (s.get("compiled_prompt") or "").lower()]
    assert not missing, f"compiled prompt lost the no-subtitles ban: {missing}"


def _frame(text_y: Optional[int]) -> Any:
    import cv2
    import numpy as np
    f = np.full((720, 1280, 3), (58, 42, 28), np.uint8)
    if text_y is not None:
        for thick, col in ((7, (10, 10, 10)), (2, (255, 255, 255))):
            cv2.putText(f, "Your honor, Msr. Quinna accepted a public challenge", (180, text_y),
                        cv2.FONT_HERSHEY_SIMPLEX, 1.2, col, thick, cv2.LINE_AA)
    return f


def test_burned_subtitle_is_detected_but_a_prop_letter_is_not() -> None:
    from muse_studio.core import film_qc_engine as E
    assert E.detect_caption_rows(_frame(664)), "a lower-third subtitle must still be detected (DEFECT_BURNED_TEXT)"
    assert E.detect_caption_rows(_frame(300)) == [], "a prop letter / sign above the bottom third must pass"
    assert E.detect_caption_rows(_frame(None)) == []
    assert "DEFECT_BURNED_TEXT" in (ROOT / (CORE + "film_qc_engine.py")).read_text(encoding="utf-8")


# ---- tests 11-12: R6 acceptance, expected-fail until R6 --------------------------------------------------------------
@pytest.mark.xfail(strict=True, raises=AssertionError,
                   reason="R6 acceptance (audit test 11): the route is not part of render_fingerprint or keyframe_key yet")
def test_route_reuse_keys() -> None:
    from muse_studio.core.design_check import render_fingerprint
    from muse_studio.core.screenplay_compiler import ScreenplayCompiler
    fx = _fixture()

    def compiled(route: str) -> List[Dict[str, Any]]:
        rules = {"video_provider": route}
        return ScreenplayCompiler.compile_shots(fx.bible(blocking=False, extra_rules=rules), copy.deepcopy(fx.beats()),
                                                strict_bible=False)["shots"]

    a, b = compiled("muse"), compiled("flow")
    assert [s["keyframe_key"] for s in a] != [s["keyframe_key"] for s in b], "keyframe_key ignores the route"
    assert [render_fingerprint(s, False) for s in a] != [render_fingerprint(s, False) for s in b], \
        "render_fingerprint ignores the route"


@pytest.mark.xfail(strict=True, raises=AssertionError,
                   reason="R6 acceptance (audit test 12): preflight demands Muse prompt boilerplate, not the request's aspect")
def test_preflight_per_renderer() -> None:
    from muse_studio.core.film_qc_engine import FilmQCEngine
    shot = {"shot_id": "S1", "order": 1, "aspect_ratio": "16:9", "allow_camera_motion": True,
            "compiled_prompt": "A woman walks across a quiet kitchen and sets a cup on the table, steam rising."}
    ok, errors = FilmQCEngine.validate_shot_preflight(shot)
    assert ok, f"a valid prompt with the aspect in the request was rejected: {errors}"


if __name__ == "__main__":
    if "--write-allowlist" in sys.argv:
        ALLOWLIST_PATH.parent.mkdir(parents=True, exist_ok=True)
        gen = _generate()
        ALLOWLIST_PATH.write_text(json.dumps(gen, indent=1, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
        print({k: len(v) for k, v in gen.items()})
    else:
        print(__doc__)
