"""A6-H1: the one design predicate shared by the lane producer and AFP intake."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from muse_studio.core import design_check as dc
from muse_studio.core.autoprod_orchestrator import _render_fingerprint

SRC = Path(__file__).resolve().parents[2]


def _shot(tmp_path: Path) -> dict:
    ff = tmp_path / "ff.png"
    ff.write_bytes(b"first-frame")
    ref = tmp_path / "ref.png"
    ref.write_bytes(b"ref")
    return {"shot_id": "S1", "compiled_prompt": "p", "duration_s": 5, "audio_mode": "native", "dialogue": "hi",
            "speaker": "A", "first_frame_path": str(ff), "extra_refs": [str(ref), str(tmp_path / "missing.png")]}


def test_the_engine_fingerprint_is_the_shared_one(tmp_path: Path) -> None:
    shot = _shot(tmp_path)
    for simulate in (False, True):
        assert _render_fingerprint(shot, simulate) == dc.render_fingerprint(shot, simulate)
    assert dc.render_fingerprint(shot, False) != dc.render_fingerprint(shot, True)


def test_design_mark_cases(tmp_path: Path) -> None:
    shot = _shot(tmp_path)
    shots = {"S1": shot}
    fp = dc.render_fingerprint(shot, False)
    assert dc.design_mark(shots, "S1", fp) is None
    assert dc.design_mark(shots, "S1", dc.render_fingerprint(shot, True)) is None      # either simulate value matches
    assert dc.design_mark(shots, "S1", "0" * 64) == dc.DESIGN_CHANGED
    assert dc.design_mark(shots, "S9", fp) == dc.SHOT_REMOVED
    assert dc.design_mark(shots, "S1", None) is None                                      # nothing to compare


def _cli(film: Path, slots: object) -> tuple[int, dict]:
    p = subprocess.run([sys.executable, "-B", "-m", "muse_studio.core.design_check", str(film)], input=json.dumps(slots),
                       capture_output=True, text=True, encoding="utf-8", env=dict(os.environ, PYTHONPATH=str(SRC)),
                       timeout=60)
    return p.returncode, json.loads(p.stdout)


def test_cli_marks_and_fails_on_an_unreadable_design(tmp_path: Path) -> None:
    shot = _shot(tmp_path)
    (tmp_path / "shots_manifest.json").write_text(json.dumps({"shots": [shot]}), encoding="utf-8")
    slots = [{"slot_id": "a", "shot_id": "S1", "digest": dc.render_fingerprint(shot, False)},
             {"slot_id": "b", "shot_id": "S1", "digest": "1" * 64}, {"slot_id": "c", "shot_id": "S2", "digest": "2" * 64}]
    assert _cli(tmp_path, slots) == (0, {"marks": {"b": dc.DESIGN_CHANGED, "c": dc.SHOT_REMOVED}})
    (tmp_path / "shots_manifest.json").write_text("{", encoding="utf-8")
    code, body = _cli(tmp_path, slots)
    assert code == 2 and "error" in body and "marks" not in body
