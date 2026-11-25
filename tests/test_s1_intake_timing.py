"""WP-S1 part 1: intake step timing rows (bookkeeping only, never raises)."""
from __future__ import annotations

import json
import time

from film_pipeline.agentic.lane_intake import _intake_timing


def test_intake_timing_writes_schema1_row(tmp_path):
    t0 = time.time() - 2.0
    _intake_timing(tmp_path, "intake_qc", t0, "EXIT_3", job="J1", wait_reason="QC_LOCK_BUSY", skip=None)
    rows = [json.loads(x) for x in (tmp_path / "timings.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 1
    r = rows[0]
    assert r["schema"] == 1 and r["stage"] == "intake_qc" and r["status"] == "EXIT_3"
    assert r["job"] == "J1" and r["wait_reason"] == "QC_LOCK_BUSY" and "skip" not in r
    assert r["wall_s"] >= 1.5 and r["start"] <= r["end"]


def test_intake_timing_never_raises_on_missing_dir(tmp_path):
    _intake_timing(tmp_path / "missing" / "deeper", "intake_stage", time.time(), "OK")
    assert not (tmp_path / "missing").exists()
