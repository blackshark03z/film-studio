"""Tests enforcing repository hygiene & agent-contract invariants."""
from __future__ import annotations

from pathlib import Path

from tools.repo_hygiene_lint import (
    ROOT,
    check_gitignore_secrets,
    check_hooks_and_skills_wiring,
    check_no_stale_directives,
    check_off_flags_in_code,
    check_status_budget,
)


def test_status_md_under_80_lines():
    assert check_status_budget(ROOT) == []


def test_must_stay_off_flags_default_off(tmp_path: Path):
    assert check_off_flags_in_code(ROOT) == []
    bad_src = tmp_path / "src" / "muse_studio" / "core"
    bad_src.mkdir(parents=True)
    (bad_src / "bad.py").write_text('RULES = {"spec_takes_v1": True}\n', encoding="utf-8")
    errs = check_off_flags_in_code(tmp_path)
    assert any("spec_takes_v1 must stay OFF" in e for e in errs)


def test_no_stale_directives_in_active_agent_docs(tmp_path: Path):
    assert check_no_stale_directives(ROOT) == []
    hook_dir = tmp_path / ".claude" / "hooks"
    hook_dir.mkdir(parents=True)
    (hook_dir / "h.py").write_text('MSG = "See CLAUDE.md and references/preprod.md"\n', encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text("Do not pass --approve-storyboard on live runs.\n", encoding="utf-8")
    errs = check_no_stale_directives(tmp_path)
    assert any("deleted CLAUDE.md" in e for e in errs)
    assert any("deleted muse-director reference" in e for e in errs)
    assert not any("approve-storyboard" in e for e in errs)


def test_hooks_and_skills_wiring_valid(tmp_path: Path):
    assert check_hooks_and_skills_wiring(ROOT) == []
    hook_dir = tmp_path / ".claude" / "hooks"
    hook_dir.mkdir(parents=True)
    (hook_dir / "stage_skills_muse.py").write_text(
        'STAGES = {"1": ("s", "p", ["missing-skill"])}\nCLI_STAGE = {"compile": "1"}\n',
        encoding="utf-8",
    )
    errs = check_hooks_and_skills_wiring(tmp_path)
    assert any("missing repo skill 'missing-skill'" in e for e in errs)


def test_gitignore_protects_secrets():
    assert check_gitignore_secrets(ROOT) == []
