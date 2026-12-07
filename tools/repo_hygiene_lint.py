#!/usr/bin/env python3
"""Executable repository-hygiene & agent-contract linter.

Replaces prose policy checks in AGENTS.md / skills / hooks with deterministic assertions:
1. `docs/drama/STATUS.md` stays <= 80 lines.
2. Safety-critical OFF flags (`STALE_LIVE_CLOSE_ENABLED`, `shot_design_merge_v1`,
   `qc_parallel_v1`, `spec_takes_v1`, `wave_min_fill`) remain OFF by default across `src/`.
3. Active agent entrypoints, skills, and hooks contain no stale/contradictory directives
   (old `OWNER_GO_LIVE: NO`, old `D:\\AI FILM MAKER\\` paths, old `stage_skills.py`,
   deleted `CLAUDE.md`, deleted `muse-director/references/{commands,lessons,preprod}.md`).
4. `.agents/skills.json`, `.agents/hooks.json`, `.claude/settings.json`, and
   `.claude/hooks/stage_skills_muse.py` (including every skill listed in `STAGES`) resolve cleanly.
5. `.gitignore` protects secrets, browser profiles, leases, halts, and sqlite stores.
"""
from __future__ import annotations

import ast
import json
import re
import sys
from pathlib import Path
from typing import List

ROOT = Path(__file__).resolve().parents[1]

ACTIVE_AGENT_FILES_GLOBS = (
    "AGENTS.md",
    ".claude/agents/*.md",
    ".claude/hooks/*.py",
    ".claude/skills/**/*.md",
    ".agents/skills/**/*.md",
    ".opencode/skills/**/*.md",
)


def _iter_active_agent_files(repo: Path) -> List[Path]:
    found: List[Path] = []
    seen = set()
    for pat in ACTIVE_AGENT_FILES_GLOBS:
        for p in sorted(repo.glob(pat)):
            if p.is_file() and p not in seen:
                seen.add(p)
                found.append(p)
    return found


def check_status_budget(repo: Path = ROOT) -> List[str]:
    status_path = repo / "docs" / "drama" / "STATUS.md"
    if not status_path.exists():
        return ["missing docs/drama/STATUS.md"]
    lines = status_path.read_text(encoding="utf-8").splitlines()
    if len(lines) > 80:
        return [f"docs/drama/STATUS.md has {len(lines)} lines (> 80 limit)"]
    return []


def check_off_flags_in_code(repo: Path = ROOT) -> List[str]:
    errors: List[str] = []

    lane_intake = repo / "src" / "film_pipeline" / "agentic" / "lane_intake.py"
    if lane_intake.exists():
        text = lane_intake.read_text(encoding="utf-8")
        if not re.search(r"^\s*STALE_LIVE_CLOSE_ENABLED\s*=\s*False\b", text, re.M):
            errors.append("lane_intake.py: STALE_LIVE_CLOSE_ENABLED must default to False")

    src_root = repo / "src"
    off_flags = {"shot_design_merge_v1", "qc_parallel_v1", "spec_takes_v1"}
    if src_root.exists():
        for py in sorted(src_root.rglob("*.py")):
            if "/tests/" in py.as_posix():
                continue
            text = py.read_text(encoding="utf-8", errors="replace")
            if not any(f in text for f in off_flags):
                continue
            rel = py.relative_to(repo).as_posix()
            try:
                tree = ast.parse(text, filename=str(py))
            except SyntaxError:
                continue
            # Collect dict nodes nested inside conditional `if ...:` bodies (opt-in flag forwarding, not defaults)
            guarded_dicts: set[int] = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.If):
                    for sub in ast.walk(node):
                        if isinstance(sub, ast.Dict):
                            guarded_dicts.add(id(sub))
            for node in ast.walk(tree):
                if isinstance(node, ast.Dict) and id(node) not in guarded_dicts:
                    for k_node, v_node in zip(node.keys, node.values):
                        if (
                            isinstance(k_node, ast.Constant)
                            and k_node.value in off_flags
                            and isinstance(v_node, ast.Constant)
                            and v_node.value is True
                        ):
                            errors.append(f"{rel}: {k_node.value} must stay OFF by default")
                elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    if node.func.attr in ("get", "setdefault") and len(node.args) >= 2:
                        k0, v1 = node.args[0], node.args[1]
                        if (
                            isinstance(k0, ast.Constant)
                            and k0.value in off_flags
                            and isinstance(v1, ast.Constant)
                            and v1.value is True
                        ):
                            errors.append(f"{rel}: {k0.value} must stay OFF by default")

    autopilot = repo / "src" / "film_pipeline" / "agentic" / "lane_autopilot.py"
    if autopilot.exists():
        text = autopilot.read_text(encoding="utf-8")
        if re.search(r'num\(\s*["\']wave_min_fill["\']\s*,\s*1\b', text):
            errors.append("lane_autopilot.py: wave_min_fill must not default to 1")

    return errors


def check_no_stale_directives(repo: Path = ROOT) -> List[str]:
    errors: List[str] = []
    banned = (
        (re.compile(r"OWNER_GO_LIVE\s*:\s*NO", re.I), "stale OWNER_GO_LIVE: NO"),
        (re.compile(r"D:\\AI FILM MAKER\\", re.I), "stale pre-merge path D:\\AI FILM MAKER\\"),
        (re.compile(r"(?<![A-Za-z0-9_])stage_skills\.py\b"), "stale hook filename stage_skills.py (expected stage_skills_muse.py)"),
        (re.compile(r"(?<![A-Za-z0-9_/-])CLAUDE\.md\b"), "dangling reference to deleted CLAUDE.md"),
        (
            re.compile(r"references/(?:commands|lessons|preprod)\.md\b"),
            "dangling reference to deleted muse-director reference doc",
        ),
    )
    neg_words = ("never", "forbid", "must not", "ban", "disallowed", "do not", "don't", "avoid")
    for path in _iter_active_agent_files(repo):
        rel = path.relative_to(repo).as_posix()
        text = path.read_text(encoding="utf-8", errors="replace")
        for idx, line in enumerate(text.splitlines(), 1):
            for rx, msg in banned:
                if rx.search(line):
                    errors.append(f"{rel}:{idx}: {msg}")
            if "--approve-storyboard" in line:
                lower = line.lower()
                if not any(w in lower for w in neg_words):
                    errors.append(f"{rel}:{idx}: recommends forbidden flag --approve-storyboard")
    return errors


def check_hooks_and_skills_wiring(repo: Path = ROOT) -> List[str]:
    errors: List[str] = []

    skills_json = repo / ".agents" / "skills.json"
    if skills_json.exists():
        data = json.loads(skills_json.read_text(encoding="utf-8"))
        for entry in data.get("entries", []):
            p = entry.get("path")
            if p and not (repo / p).exists():
                errors.append(f".agents/skills.json: missing entry path {p}")

    for cfg_rel in (".agents/hooks.json", ".claude/settings.json"):
        cfg_path = repo / cfg_rel
        if not cfg_path.exists():
            continue
        raw = cfg_path.read_text(encoding="utf-8")
        for m in re.finditer(r"(\.claude/hooks/[A-Za-z0-9_.-]+\.py)", raw):
            target = repo / m.group(1)
            if not target.exists():
                errors.append(f"{cfg_rel}: missing hook script {m.group(1)}")

    hook_py = repo / ".claude" / "hooks" / "stage_skills_muse.py"
    if hook_py.exists():
        tree = ast.parse(hook_py.read_text(encoding="utf-8"), filename=str(hook_py))
        assigns = {
            n.targets[0].id: n.value
            for n in tree.body
            if isinstance(n, ast.Assign) and n.targets and isinstance(n.targets[0], ast.Name)
        }
        for req in ("STAGES", "CLI_STAGE"):
            if req not in assigns:
                errors.append(f".claude/hooks/stage_skills_muse.py: missing {req}")
        stages_node = assigns.get("STAGES")
        if isinstance(stages_node, ast.Dict):
            referenced_skills = set()
            for val in stages_node.values:
                if isinstance(val, ast.Tuple) and len(val.elts) >= 3 and isinstance(val.elts[2], ast.List):
                    for elt in val.elts[2].elts:
                        if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                            referenced_skills.add(elt.value)
            for sname in sorted(referenced_skills):
                in_claude = (repo / ".claude" / "skills" / sname / "SKILL.md").is_file()
                in_agents = (repo / ".agents" / "skills" / sname / "SKILL.md").is_file()
                if not (in_claude or in_agents):
                    errors.append(f".claude/hooks/stage_skills_muse.py: STAGES references missing repo skill '{sname}'")

    return errors


def check_gitignore_secrets(repo: Path = ROOT) -> List[str]:
    gi = repo / ".gitignore"
    if not gi.exists():
        return ["missing .gitignore"]
    lines = {ln.strip() for ln in gi.read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.strip().startswith("#")}
    required = {
        ".env",
        "*.sqlite3",
        "accounts.json*",
        "lane_leases.json*",
        "muse_halt.json*",
        "src/muse_studio/data/profiles/",
    }
    missing = sorted(required - lines)
    return [f".gitignore missing required protection: {item}" for item in missing]


def run_all(repo: Path = ROOT) -> List[str]:
    return (
        check_status_budget(repo)
        + check_off_flags_in_code(repo)
        + check_no_stale_directives(repo)
        + check_hooks_and_skills_wiring(repo)
        + check_gitignore_secrets(repo)
    )


def main() -> int:
    errors = run_all(ROOT)
    if errors:
        for e in errors:
            print(f"HYGIENE_FAIL: {e}", file=sys.stderr)
        return 1
    print("repo_hygiene_lint: OK (0 violations)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
