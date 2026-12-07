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


def test_must_stay_off_flags_default_off():
    assert check_off_flags_in_code(ROOT) == []


def test_no_stale_directives_in_active_agent_docs():
    assert check_no_stale_directives(ROOT) == []


def test_hooks_and_skills_wiring_valid():
    assert check_hooks_and_skills_wiring(ROOT) == []


def test_gitignore_protects_secrets():
    assert check_gitignore_secrets(ROOT) == []
