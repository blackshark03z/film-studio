#!/usr/bin/env python3
"""Executable repository-hygiene & agent-contract linter.

Replaces prose policy checks in AGENTS.md / CLAUDE.md / skills with deterministic assertions:
1. `docs/drama/STATUS.md` stays <= 80 lines.
2. Safety-critical OFF flags (`STALE_LIVE_CLOSE_ENABLED`, `shot_design_merge_v1`,
   `qc_parallel_v1`, `spec_takes_v1`, `wave_min_fill`) remain OFF by default in code.
3. Active agent entrypoints & skills contain no stale/contradictory directives
   (old `OWNER_GO_LIVE: NO`, old `D:\\AI FILM MAKER\\` paths, old `stage_skills.py`).
4. `.agents/skills.json`, `.agents/hooks.json`, `.claude/settings.json`, and
   `.claude/hooks/stage_skills_muse.py` point to existing files/skills.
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
    "CLAUDE.md",
    ".claude/agents/*.md",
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

    importer = repo / "src" / "muse_studio" / "core" / "cs_handoff_importer.py"
    if importer.exists():
        text = importer.read_text(encoding="utf-8")
        for flag in ("shot_design_merge_v1", "qc_parallel_v1", "spec_takes_v1"):
            if re.search(rf'["\']{re.escape(flag)}["\']\s*:\s*True', text):
                errors.append(f"cs_handoff_importer.py: {flag} must stay OFF in default world_rules")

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
    )
    for path in _iter_active_agent_files(repo):
        rel = path.relative_to(repo).as_posix()
        text = path.read_text(encoding="utf-8", errors="replace")
        for idx, line in enumerate(text.splitlines(), 1):
            for rx, msg in banned:
                if rx.search(line):
                    errors.append(f"{rel}:{idx}: {msg}")
            if "--approve-storyboard" in line:
                lower = line.lower()
                if not any(w in lower for w in ("never", "forbid", "must not", "ban", "disallowed")):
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
        # Ensure module parses cleanly and defines STAGES & CLI_STAGE
        names = {n.targets[0].id for n in tree.body if isinstance(n, ast.Assign) and n.targets and isinstance(n.targets[0], ast.Name)}
        for req in ("STAGES", "CLI_STAGE"):
            if req not in names:
                errors.append(f".claude/hooks/stage_skills_muse.py: missing {req}")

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
