"""WP SO5 (world_rules.takes_policy_v1 + wave_mix_v1): takes policy, wave mixing and the G-TAKES guard tests.

Fakes only (no Muse, no model, no account, no send). The flag-OFF golden (tests/fixtures/so5_flag_off_golden.json) was
captured at the commit before the change; see tests/so5_scenario.py."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import so5_scenario as S  # noqa: E402


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("AFP_AUTOPILOT_NO_PROBE_CHECK", "1")
    monkeypatch.setenv("AFP_MIN_FREE_GB", "1")


@pytest.mark.parametrize("flags", S.OFF_FLAGS, ids=lambda f: json.dumps(f, sort_keys=True))
@pytest.mark.parametrize("name", sorted(S.SCENARIOS))
def test_flag_off_matches_the_golden(tmp_path, name, flags):
    golden = json.loads(S.GOLDEN.read_text(encoding="utf-8"))[name]
    assert S.run(name, tmp_path, flags) == golden
