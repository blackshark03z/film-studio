"""tools/speed_stack_sim.py: the projection arithmetic the SPEED_LEVERS doc cites."""
import importlib.util
import math
from dataclasses import replace
from pathlib import Path

_P = Path(__file__).resolve().parents[1] / "tools" / "speed_stack_sim.py"
_spec = importlib.util.spec_from_file_location("speed_stack_sim", _P)
sim = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sim)


def _base(**kw):
    s = sim.Stack("t", gens_per_film_min=15.0, accounts=4, redo_depth=2.0)
    return replace(s, **kw)


def test_t6_uses_degraded_render_time_at_concurrency():
    assert sim.t6(1) == 193.0
    assert sim.t6(3) == 207.0
    assert sim.t6(4) == 283.0
    assert sim.t6(48) == 283.0


def test_video_capacity_and_latency_bounds():
    s = _base(stills_per_film_min=0.0)
    r = sim.project(s, 4.2)
    n = 15.0 * 4.2
    waves = math.ceil(n / 24)
    cap = waves * 283.0
    lat = 2.0 * (110.0 + 15.0 + 8.0)
    assert r["waves"] == waves
    assert r["video_lo"] == round(max(cap, lat) / 60 / 4.2, 2)
    assert r["video_hi"] == round((cap + lat) / 60 / 4.2, 2)


def test_total_is_sum_of_rows():
    r = sim.project(_base(), 4.2)
    rows = ("preprod", "stills", "video", "qc", "assemble", "idle", "lane")
    assert abs(r["total"] - sum(r[k] for k in rows)) < 0.05


def test_qc_overlap_never_hides_a_backlog():
    # QC slower than video: the backlog beyond the video capacity stays on the critical path.
    slow = _base(qc_eval_s=200.0, qc_overlap=True, stills_per_film_min=0.0)
    r = sim.project(slow, 4.2)
    n = 15.0 * 4.2
    cap = math.ceil(n / 24) * 283.0
    assert r["qc"] == round((n * 200.0 - (cap - 283.0)) / 60 / 4.2, 2)   # QC starts when wave 1 lands
    off = sim.project(replace(slow, qc_overlap=False), 4.2)
    assert r["qc"] < off["qc"]


def test_reaudit_adds_evaluations():
    a = sim.project(_base(), 4.2)["qc"]
    b = sim.project(_base(reaudit_evals=100), 4.2)["qc"]
    assert round(b - a, 2) == round(100 * 15.0 / 60 / 4.2, 2)


def test_stills_overlap_moves_capacity_not_removes_it():
    off = sim.project(_base(redo_depth=0.0), 4.2)
    on = sim.project(_base(redo_depth=0.0, stills_overlap=True), 4.2)
    # account-bound (no redo latency): overlapping stills saves nothing, it only moves still waves into video
    assert abs(off["total"] - on["total"]) < 0.05
    assert on["stills"] < off["stills"]


def test_scenarios_reach_the_line_only_with_wp_d1():
    rows = [(s.name, sim.project(s, 4.2)["total"]) for s, _ in sim.scenarios()]
    totals = dict(rows)
    assert rows[0][1] > 80            # today's inputs land in the measured 84-125 band region
    pre_d1 = [t for n, t in rows if "WP D1" not in n and "8 live" not in n]
    assert min(pre_d1) > 10           # no speed lever alone reaches the line without fewer generations
    assert totals["+ 8 live accounts"] <= 10


def test_cli_prints_table(capsys):
    assert sim.main(["--film-min", "4.2"]) == 0
    out = capsys.readouterr().out
    assert "s3 today" in out and "total" in out


def test_qc_overlap_last_wave_is_its_real_size():
    # 63 gens on 4 accounts: waves of 24, 24, 15; fast QC leaves only the last 15 evals visible.
    r = sim.project(_base(qc_eval_s=5.0, qc_overlap=True, stills_per_film_min=0.0), 4.2)
    assert r["waves"] == 3
    assert r["qc"] == round(15 * 5.0 / 60 / 4.2, 2)


def test_film_min_must_be_positive():
    import pytest
    for bad in (0, -1, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            sim.project(_base(), bad)


def test_float_noise_does_not_add_a_wave():
    # 37.5 x 1.12 = 42.00000000000001 gens on 1 account: exactly 7 full waves, not 8.
    r = sim.project(_base(gens_per_film_min=37.5, accounts=1, qc_overlap=True, stills_per_film_min=0.0), 1.12)
    assert r["waves"] == 7


def test_one_eval_is_not_split_across_workers():
    r = sim.project(_base(gens_per_film_min=10.0, qc_overlap=True, qc_workers_eff=1.67, stills_per_film_min=0.0), 0.1)
    assert r["waves"] == 1
    assert r["qc"] == round(15.0 / 60 / 0.1, 2)
