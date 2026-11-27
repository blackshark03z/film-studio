"""Offline exclusive attribution of synthetic timing rows."""
import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("speed_t_wall_attr", Path(__file__).parents[1] / "tools/bench_wall_attr.py")
bench = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bench)


def row(stage, start, end):
    return {"stage": stage, "start": f"1970-01-01T00:00:{start:02d}Z", "end": f"1970-01-01T00:00:{end:02d}Z"}


def test_unknown_stages_still_bound_the_complete_window():
    a, b, out, gaps = bench.attribute([row("unknown", 0, 10), row("lane_producer", 10, 20), row("unknown", 20, 30)])
    assert (a, b, sum(out.values())) == (0, 30, 30)
    assert out["other_timed"] == 20 and out["between_rounds"] == 0 and gaps == []


def test_zero_timestamp_and_overlaps_use_exclusive_priority():
    a, b, out, _ = bench.attribute([row("assemble", 5, 20), row("lane_producer", 10, 15)], since=0, until=30)
    assert (a, b, sum(out.values())) == (0, 30, 30)
    assert out["assemble"] == 10 and out["stills_gen"] == 5 and out["between_rounds"] == 15


def test_empty_input_with_explicit_window_and_invalid_windows():
    assert bench.attribute([], since=0, until=10)[2]["between_rounds"] == 10
    with pytest.raises(ValueError, match="no positive"):
        bench.attribute([])
    with pytest.raises(ValueError, match="later"):
        bench.attribute([], since=10, until=0)
