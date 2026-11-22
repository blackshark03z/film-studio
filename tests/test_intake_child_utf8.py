"""The Muse child processes run with UTF-8 stdio: Vietnamese output must not crash qc-audit on a cp1252 console."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from film_pipeline.agentic import lane_intake as LI


def test_child_env_forces_utf8_stdio():
    env = LI._child_env()
    assert env["PYTHONIOENCODING"] == "utf-8"
    assert env["PYTHONUTF8"] == "1"


def test_child_printing_vietnamese_exits_zero_with_child_env():
    proc = subprocess.run([sys.executable, "-c", "print('Tr\u1ea7n v\u0103n')"], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", check=False, env=LI._child_env())
    assert proc.returncode == 0
    assert "Tr\u1ea7n" in proc.stdout


def test_run_muse_cli_passes_child_env(monkeypatch, tmp_path: Path):
    seen = {}

    def fake_run(argv, **kw):
        seen.update(kw)
        return subprocess.CompletedProcess(argv, 0, "ok\n", "")

    monkeypatch.setattr(LI.subprocess, "run", fake_run)
    assert LI.run_muse_cli("qc-audit", tmp_path) == (0, "ok")
    assert seen["encoding"] == "utf-8"
    assert seen["env"]["PYTHONIOENCODING"] == "utf-8"
