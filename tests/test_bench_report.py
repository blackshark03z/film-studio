"""Tests for `tools/bench_report.py` and `docs/production/BENCH_SHOT_SET.md` (Pack C)."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import bench_report  # noqa: E402


# A master lock only counts as accepted when both delivery gates passed (same rule as cmd_deliver).
_GATES_OK = {"loudness_ok": True, "stem_ok": True}


def _tree_state(root: Path) -> dict[str, tuple[str, int]]:
    out: dict[str, tuple[str, int]] = {}
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        if p.is_file():
            out[rel] = (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
        else:
            out[rel + "/"] = ("dir", 0)
    return out


def test_bench_report_synthetic_parallel_union_first_pass_rework_and_sinks(tmp_path: Path):
    proj = tmp_path / "film_proj"
    (proj / "MASTER_OUTPUT").mkdir(parents=True)

    # Accepted master = 180.0 s = 3.0 film minutes.
    (proj / "MASTER_OUTPUT" / "master_lock.json").write_text(
        json.dumps(
            {
                "schema": 1,
                "master_mp4": "final_master_1080p.mp4",
                "duration_s": 180.0,
                "loudness_ok": True,
                "stem_ok": True,
                "shot_timeline": [{"shot_id": f"S0{i}"} for i in range(1, 7)],
            }
        ),
        encoding="utf-8",
    )

    # Timeline (UTC):
    # - preprod (first pass):         10:00:00 -> 10:02:00  (120 s)
    # - lane_producer stills A (fp):  10:02:00 -> 10:07:00  (300 s)
    # - lane_producer stills B (fp):  10:04:00 -> 10:09:00  (300 s, overlaps A by 180 s -> union [10:02, 10:09] = 420 s)
    # - lane_producer video A (fp):   10:09:00 -> 10:15:00  (360 s)
    # - lane_producer video B (fp):   10:11:00 -> 10:17:00  (360 s, overlaps A by 240 s -> union [10:09, 10:17] = 480 s)
    # - qc_audit (fp):                10:17:00 -> 10:18:00  (60 s)
    # - assemble #1 (fp):             10:18:00 -> 10:20:00  (120 s)
    # First-pass union = 120 + 420 + 480 + 60 + 120 = 1200 s = 20.0 min -> 20.0 / 3.0 = 6.67 wall min / film min.
    #
    # Rework:
    # - lane_kf_resend (redo event):  10:20:00 -> 10:20:30  (30 s)
    # - lane_producer stills_r1:      10:20:30 -> 10:22:30  (120 s, wave_id suffix _r1)
    # - lane_producer vid redo:       10:22:30 -> 10:25:30  (180 s, take_index=2)
    # - assemble #2 (repeat):         10:25:30 -> 10:27:00  (90 s)
    # - lane_run wrapper (ignored when atomic lane_* rows exist): 10:02:00 -> 10:25:30
    # Rework union = 30 + 120 + 180 + 90 = 420 s = 7.0 min.
    # Total union = 1200 + 420 = 1620 s = 27.0 min -> 27.0 / 3.0 = 9.00 wall min / film min (meets <=10 target).
    rows = [
        {"schema": 1, "stage": "preprod", "status": "OK", "start": "2026-11-27T10:00:00Z", "end": "2026-11-27T10:02:00Z", "wall_s": 120.0},
        {"schema": 1, "stage": "lane_run", "status": "OK", "start": "2026-11-27T10:02:00Z", "end": "2026-11-27T10:25:30Z", "wall_s": 1410.0},
        {"schema": 1, "stage": "lane_producer", "kind": "stills", "wave_id": "w_stills_1", "status": "OK", "start": "2026-11-27T10:02:00Z", "end": "2026-11-27T10:07:00Z", "wall_s": 300.0},
        {"schema": 1, "stage": "lane_producer", "kind": "stills", "wave_id": "w_stills_2", "status": "OK", "start": "2026-11-27T10:04:00Z", "end": "2026-11-27T10:09:00Z", "wall_s": 300.0},
        {"schema": 1, "stage": "lane_producer", "kind": "video", "wave_id": "w_vid_1", "status": "OK", "start": "2026-11-27T10:09:00Z", "end": "2026-11-27T10:15:00Z", "wall_s": 360.0},
        {"schema": 1, "stage": "lane_producer", "kind": "video", "wave_id": "w_vid_2", "status": "OK", "start": "2026-11-27T10:11:00Z", "end": "2026-11-27T10:17:00Z", "wall_s": 360.0},
        {"schema": 1, "stage": "qc_audit", "status": "OK", "start": "2026-11-27T10:17:00Z", "end": "2026-11-27T10:18:00Z", "wall_s": 60.0},
        {"schema": 1, "stage": "assemble", "status": "OK", "start": "2026-11-27T10:18:00Z", "end": "2026-11-27T10:20:00Z", "wall_s": 120.0},
        {"schema": 1, "stage": "lane_kf_resend", "kind": "stills", "wave_id": "w_stills_1", "status": "QUEUED", "start": "2026-11-27T10:20:00Z", "end": "2026-11-27T10:20:30Z", "wall_s": 30.0},
        {"schema": 1, "stage": "lane_producer", "kind": "stills", "wave_id": "w_stills_1_r1", "status": "OK", "start": "2026-11-27T10:20:30Z", "end": "2026-11-27T10:22:30Z", "wall_s": 120.0},
        {"schema": 1, "stage": "lane_producer", "kind": "video", "wave_id": "w_vid_redo", "take_index": 2, "status": "OK", "start": "2026-11-27T10:22:30Z", "end": "2026-11-27T10:25:30Z", "wall_s": 180.0},
        {"schema": 1, "stage": "assemble", "status": "OK", "start": "2026-11-27T10:25:30Z", "end": "2026-11-27T10:27:00Z", "wall_s": 90.0},
    ]
    (proj / "timings.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

    rep = bench_report.build_report(proj)
    assert rep["accepted_screen_s"] == pytest.approx(180.0)
    assert rep["accepted_film_min"] == pytest.approx(3.0)

    # Overlapping parallel rows were counted ONCE (1200s first-pass, NOT 1620s summed; 1620s total, NOT 2040s summed).
    assert rep["wall_s"]["first_pass"] == pytest.approx(1200.0)
    assert rep["wall_s"]["rework_union"] == pytest.approx(420.0)
    assert rep["wall_s"]["rework_added"] == pytest.approx(420.0)
    assert rep["wall_s"]["total"] == pytest.approx(1620.0)

    ratios = rep["wall_min_per_film_min"]
    assert ratios["first_pass"] == pytest.approx(6.67, abs=0.01)
    assert ratios["rework_added"] == pytest.approx(2.33, abs=0.01)
    assert ratios["total"] == pytest.approx(9.00, abs=0.01)
    assert ratios["meets_target_10"] is True
    assert ratios["meets_gate_15"] is True

    by_stage = {s["stage"]: s for s in rep["stage_shares"]}
    # lane_producer union = (420 + 480) + (120 + 180) = 1200s (74.1% of 1620s), whereas sum_s = 1620s.
    assert by_stage["lane_producer"]["union_s"] == pytest.approx(1200.0)
    assert by_stage["lane_producer"]["sum_s"] == pytest.approx(1620.0)
    assert by_stage["lane_producer"]["wall_share_pct"] == pytest.approx(74.1, abs=0.1)
    assert by_stage["assemble"]["rework_union_s"] == pytest.approx(90.0)

    sinks = rep["top_5_time_sinks"]
    assert len(sinks) == 5
    assert sinks[0]["sink"] == "lane_producer[video]"
    assert sinks[0]["union_s"] == pytest.approx(660.0)
    assert sinks[1]["sink"] == "lane_producer[stills]"
    assert sinks[1]["union_s"] == pytest.approx(540.0)


def test_bench_report_send_ledger_attribution_and_no_account_leak(tmp_path: Path):
    proj = tmp_path / "ledger_proj"
    proj.mkdir()
    (proj / "master_lock.json").write_text(
        json.dumps({"duration_s": 60.0, "master_mp4": "master.mp4", **_GATES_OK}),
        encoding="utf-8",
    )
    # Wave `ap1_vid_0` has take_index=2 in film_send_ledger.json (no _r1 suffix on wave_id, no take_index in timings.jsonl).
    (proj / "film_send_ledger.json").write_text(
        json.dumps(
            {
                "entries": [
                    {
                        "take_identity": {"shot_id": "S01", "shot_version": 1, "take_index": 1},
                        "attempts": [
                            {
                                "wave_id": "ap0_vid_0",
                                "batch_id": "aaaa11112222",
                                "shot_id": "S01",
                                "shot_version": 1,
                                "take_index": 1,
                                "account_id": "SECRET_ACCT_ALPHA_99",
                            }
                        ],
                    },
                    {
                        "take_identity": {"shot_id": "S01", "shot_version": 1, "take_index": 2},
                        "attempts": [
                            {
                                "wave_id": "ap1_vid_0",
                                "batch_id": "bbbb33334444",
                                "shot_id": "S01",
                                "shot_version": 1,
                                "take_index": 2,
                                "account_id": "SECRET_ACCT_BETA_88",
                            }
                        ],
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    rows = [
        {"schema": 1, "stage": "lane_producer", "kind": "video", "wave_id": "ap0_vid_0", "account": "SECRET_ACCT_ALPHA_99", "status": "OK", "start": "2026-11-27T12:00:00Z", "end": "2026-11-27T12:05:00Z", "wall_s": 300.0},
        {"schema": 1, "stage": "lane_producer", "kind": "video", "wave_id": "ap1_vid_0", "account": "SECRET_ACCT_BETA_88", "status": "OK", "start": "2026-11-27T12:05:00Z", "end": "2026-11-27T12:08:00Z", "wall_s": 180.0},
    ]
    (proj / "timings.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

    before = _tree_state(proj)
    out_json = tmp_path / "out" / "report.json"
    proc = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "bench_report.py"), str(proj), "--json", str(out_json)],
        capture_output=True,
        text=True,
        check=True,
    )
    after = _tree_state(proj)

    # Tool is 100% read-only under <muse_project>: zero files created, modified, or touched.
    assert after == before

    doc = json.loads(out_json.read_text(encoding="utf-8"))
    assert doc["wall_s"]["first_pass"] == pytest.approx(300.0)
    assert doc["wall_s"]["rework_added"] == pytest.approx(180.0)
    assert doc["wall_s"]["total"] == pytest.approx(480.0)
    assert doc["wall_min_per_film_min"]["first_pass"] == pytest.approx(5.0)
    assert doc["wall_min_per_film_min"]["total"] == pytest.approx(8.0)
    assert doc["classification_sources"]["film_send_ledger.wave_id"] == 2

    # Account IDs from timings.jsonl / film_send_ledger.json are never printed or written into --json output.
    assert "SECRET_ACCT" not in proc.stdout
    assert "SECRET_ACCT" not in out_json.read_text(encoding="utf-8")


def test_bench_report_nested_qc_audit_in_rework_wave_does_not_inflate_first_pass(tmp_path: Path):
    proj = tmp_path / "qc_nested_proj"
    proj.mkdir()
    (proj / "master_lock.json").write_text(json.dumps({"duration_s": 60.0, **_GATES_OK}), encoding="utf-8")
    rows = [
        {"schema": 1, "stage": "lane_producer", "kind": "video", "wave_id": "w1", "status": "OK", "start": "2026-11-27T10:00:00Z", "end": "2026-11-27T10:05:00Z", "wall_s": 300.0},
        {"schema": 1, "stage": "lane_qc_async", "kind": "video", "wave_id": "w1_o1", "status": "OK", "start": "2026-11-27T10:05:00Z", "end": "2026-11-27T10:07:00Z", "wall_s": 120.0},
        # Inner qc_audit subprocess carries no wave_id; must inherit rework from overlapping lane_qc_async(w1_o1).
        {"schema": 1, "stage": "qc_audit", "status": "OK", "start": "2026-11-27T10:05:02Z", "end": "2026-11-27T10:06:58Z", "wall_s": 116.0},
    ]
    (proj / "timings.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    rep = bench_report.build_report(proj)
    assert rep["wall_s"]["first_pass"] == pytest.approx(300.0)
    assert rep["wall_s"]["rework_added"] == pytest.approx(120.0)
    assert rep["wall_s"]["total"] == pytest.approx(420.0)
    assert rep["classification_sources"]["parent_qc_window"] == 1


def test_bench_shot_set_doc_has_all_twelve_archetypes():
    doc_path = ROOT / "docs" / "production" / "BENCH_SHOT_SET.md"
    assert doc_path.is_file()
    text = doc_path.read_text(encoding="utf-8")
    low = text.lower()
    for required in (
        "dialogue two-shot",
        "ots",
        "insert",
        "walk-and-talk",
        "crowd",
        "prop hand-off",
        "night",
        "rain",
        "phone call",
        "silent reaction",
        "establishing",
        "credits",
    ):
        assert required in low, f"missing archetype {required!r} in BENCH_SHOT_SET.md"
    for shot_id in ("S509", "S102", "SH084__st_3faccf6f8628", "S911", "S702", "SH120", "S019", "SC01_g1", "SH017", "SH011", "S201", "SA28"):
        assert shot_id in text, f"missing shot id {shot_id!r} in BENCH_SHOT_SET.md"


def test_r1_high_a_json_refuses_project_targets_and_input_files(tmp_path: Path):
    proj = tmp_path / "proj"
    (proj / "MASTER_OUTPUT").mkdir(parents=True)
    lock_file = proj / "MASTER_OUTPUT" / "master_lock.json"
    lock_bytes = json.dumps({"duration_s": 60.0, "master_mp4": "m.mp4", **_GATES_OK}).encode("utf-8")
    lock_file.write_bytes(lock_bytes)
    (proj / "timings.jsonl").write_text(
        json.dumps({"schema": 1, "stage": "assemble", "status": "OK", "start": "2026-11-27T10:00:00Z", "end": "2026-11-27T10:01:00Z", "wall_s": 60.0}) + "\n",
        encoding="utf-8",
    )
    ext_lock = tmp_path / "external_lock.json"
    ext_lock.write_bytes(lock_bytes)
    logs_dir = tmp_path / "logs"
    (logs_dir / "r1").mkdir(parents=True)
    (logs_dir / "r1" / "runner_state.json").write_text(json.dumps({"wall_s": 10.0}), encoding="utf-8")

    before_proj = _tree_state(proj)
    forbidden = [
        ([str(proj), "--json", str(lock_file)], "inside project master_lock"),
        ([str(proj), "--json", str(proj / "new_dir" / "out.json")], "new subdir inside project"),
        ([str(proj), "--json", str(proj / ".." / "proj" / "timings.jsonl")], "dotdot into timings.jsonl"),
        ([str(proj), "--master-lock", str(ext_lock), "--json", str(ext_lock)], "explicit external master_lock"),
        ([str(proj), "--logs", str(logs_dir), "--json", str(logs_dir / "r1" / "runner_state.json")], "inside --logs"),
    ]
    for argv, label in forbidden:
        proc = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "bench_report.py"), *argv],
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 2, f"{label}: expected rc=2, got {proc.returncode} ({proc.stderr})"
        assert "error:" in proc.stderr.lower(), label

    assert _tree_state(proj) == before_proj
    assert ext_lock.read_bytes() == lock_bytes


def test_r1_high_b_runner_states_never_leak_sentinel_account_id(tmp_path: Path):
    sentinel = "REVIEW_ACCOUNT_SENTINEL_X99"
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "master_lock.json").write_text(json.dumps({"duration_s": 60.0, **_GATES_OK}), encoding="utf-8")
    (proj / "timings.jsonl").write_text(
        json.dumps({
            "schema": 1,
            "stage": "lane_producer",
            "kind": f"video_{sentinel}",
            "account": sentinel,
            "reason": f"halted on {sentinel}",
            "status": f"FAIL_{sentinel}",
            "start": "2026-11-27T10:00:00Z",
            "end": "2026-11-27T10:02:00Z",
            "wall_s": 120.0,
        }) + "\n",
        encoding="utf-8",
    )
    logs_dir = tmp_path / "runner_logs"
    run_sub = logs_dir / f"run_{sentinel}"
    run_sub.mkdir(parents=True)
    (run_sub / "runner_state.json").write_text(
        json.dumps({
            "wall_s": 125.0,
            "accounts": {sentinel: {"busy_s": 100.0, "idle_s": 25.0}},
            "counts": {"done": 1, "failed": 1, sentinel: 7},
            "stop_reason": f"halted after w_1 on {sentinel}",
            "waves": {
                f"wave_{sentinel}": {"state": "FAILED", "intake_code": f"ERR_{sentinel}"},
                "wave_ok": {"state": "DONE", "intake_code": "PRODUCTION_HALT"},
            },
        }),
        encoding="utf-8",
    )
    out_json = tmp_path / "safe_out.json"
    proc = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "bench_report.py"), str(proj), "--logs", str(logs_dir), "--json", str(out_json)],
        capture_output=True,
        text=True,
        check=True,
    )
    raw_json = out_json.read_text(encoding="utf-8")
    assert sentinel not in proc.stdout
    assert sentinel not in raw_json
    doc = json.loads(raw_json)
    assert len(doc["runs"]) == 1
    run0 = doc["runs"][0]
    assert run0["stop_kind"] == "HALTED"
    assert "stop_reason" not in run0
    assert run0["waves_failed_count"] == 1
    assert run0["counts"] == {"DONE": 1, "FAILED": 1}
    assert run0["intake_codes"] == ["OTHER", "PRODUCTION_HALT"]


def test_r1_high_c_lane_run_wrapper_kept_in_wall_time_union(tmp_path: Path):
    proj = tmp_path / "proj_lane_run"
    proj.mkdir()
    (proj / "master_lock.json").write_text(json.dumps({"duration_s": 60.0, **_GATES_OK}), encoding="utf-8")
    # Reproduction from REVIEW_r1.md #3: lane_run=[0, 1200], two atomic spans [0, 60] and [1140, 1200], master 60s.
    rows = [
        {"schema": 1, "stage": "lane_run", "status": "OK", "start": "2026-11-27T10:00:00Z", "end": "2026-11-27T10:20:00Z", "wall_s": 1200.0},
        {"schema": 1, "stage": "lane_producer", "kind": "stills", "wave_id": "w1", "status": "OK", "start": "2026-11-27T10:00:00Z", "end": "2026-11-27T10:01:00Z", "wall_s": 60.0},
        {"schema": 1, "stage": "lane_producer", "kind": "video", "wave_id": "w2", "status": "OK", "start": "2026-11-27T10:19:00Z", "end": "2026-11-27T10:20:00Z", "wall_s": 60.0},
    ]
    (proj / "timings.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

    rep = bench_report.build_report(proj)
    assert rep["status"] == "OK"
    assert rep["wall_s"]["total"] == pytest.approx(1200.0)
    assert rep["wall_s"]["first_pass"] == pytest.approx(1200.0)
    assert rep["wall_min_per_film_min"]["total"] == pytest.approx(20.0)
    assert rep["wall_min_per_film_min"]["meets_gate_15"] is False
    assert rep["wall_min_per_film_min"]["meets_target_10"] is False
    # Atomic rows refine per-stage share against the true 1200s wall (120 / 1200 = 10.0%).
    by_stage = {s["stage"]: s for s in rep["stage_shares"]}
    assert "lane_run" not in by_stage
    assert by_stage["lane_producer"]["union_s"] == pytest.approx(120.0)
    assert by_stage["lane_producer"]["wall_share_pct"] == pytest.approx(10.0)


def test_r1_high_d_empty_timings_or_since_filtered_returns_no_data(tmp_path: Path):
    proj = tmp_path / "proj_nodata"
    proj.mkdir()
    (proj / "master_lock.json").write_text(json.dumps({"duration_s": 120.0, **_GATES_OK}), encoding="utf-8")
    (proj / "timings.jsonl").write_text("", encoding="utf-8")

    rep_empty = bench_report.build_report(proj)
    assert rep_empty["status"] == "NO_DATA"
    assert rep_empty["rows_total"] == 0
    assert rep_empty["wall_min_per_film_min"]["status"] == "NO_DATA"
    assert rep_empty["wall_min_per_film_min"]["total"] is None
    assert rep_empty["wall_min_per_film_min"]["first_pass"] is None
    assert rep_empty["wall_min_per_film_min"]["meets_gate_15"] is False
    assert rep_empty["wall_min_per_film_min"]["meets_target_10"] is False
    assert "NO_DATA" in bench_report.format_report_text(rep_empty)

    # Non-empty file (including a row missing `start`) completely filtered out by `--since`.
    rows = [
        {"schema": 1, "stage": "lane_onboard", "start": None, "end": "2026-11-23T13:39:20Z", "wall_s": 5.0, "status": "OK"},
        {"schema": 1, "stage": "assemble", "start": "2026-11-27T10:00:00Z", "end": "2026-11-27T10:05:00Z", "wall_s": 300.0, "status": "OK"},
    ]
    (proj / "timings.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    rep_filtered = bench_report.build_report(proj, since="2099-01-01T00:00:00Z")
    assert rep_filtered["status"] == "NO_DATA"
    assert rep_filtered["rows_total"] == 0
    assert rep_filtered["wall_min_per_film_min"]["total"] is None
    assert rep_filtered["wall_min_per_film_min"]["meets_gate_15"] is False
    assert rep_filtered["wall_min_per_film_min"]["meets_target_10"] is False


def test_r1_high_e_parent_qc_spans_unioned_before_overlap(tmp_path: Path):
    proj = tmp_path / "proj_qc_union"
    proj.mkdir()
    (proj / "master_lock.json").write_text(json.dumps({"duration_s": 60.0, **_GATES_OK}), encoding="utf-8")
    # Reproduction from REVIEW_r1.md #5:
    # Both `lane_qc_async` and `intake_qc` (rework) cover [61, 64] (3s); `qc_audit` covers [60, 70] (10s).
    # True union overlap is 3s / 10s = 30% (< 50%), so `qc_audit` must stay first_pass (NOT summed to 60%).
    rows = [
        {"schema": 1, "stage": "lane_qc_async", "wave_id": "w1_o1", "status": "OK", "start": "2026-11-27T10:01:01Z", "end": "2026-11-27T10:01:04Z", "wall_s": 3.0},
        {"schema": 1, "stage": "intake_qc", "wave_id": "w1_o1", "status": "OK", "start": "2026-11-27T10:01:01Z", "end": "2026-11-27T10:01:04Z", "wall_s": 3.0},
        {"schema": 1, "stage": "qc_audit", "status": "OK", "start": "2026-11-27T10:01:00Z", "end": "2026-11-27T10:01:10Z", "wall_s": 10.0},
    ]
    (proj / "timings.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

    rep = bench_report.build_report(proj)
    assert "parent_qc_window" not in rep["classification_sources"]
    assert rep["wall_s"]["first_pass"] == pytest.approx(10.0)
    assert rep["wall_s"]["rework_union"] == pytest.approx(3.0)
    assert rep["wall_s"]["total"] == pytest.approx(10.0)


def test_codex_r1_high_1_runner_uppercase_counts_preserved(tmp_path: Path):
    proj = tmp_path / "proj_counts"
    proj.mkdir()
    (proj / "master_lock.json").write_text(json.dumps({"duration_s": 60.0, **_GATES_OK}), encoding="utf-8")
    (proj / "timings.jsonl").write_text(
        json.dumps({"schema": 1, "stage": "assemble", "status": "OK", "start": "2026-11-27T10:00:00Z", "end": "2026-11-27T10:01:00Z", "wall_s": 60.0}) + "\n",
        encoding="utf-8",
    )
    logs_dir = tmp_path / "logs"
    (logs_dir / "r1").mkdir(parents=True)
    # Exact uppercase keys written by `LaneRunner.summary()` (`lane_runner.py:502-504`).
    expected_counts = {
        "DONE": 5,
        "FAILED": 1,
        "SKIPPED": 2,
        "NOT_RUN": 1,
        "PENDING": 0,
        "RUNNING": 0,
        "SUBMITTED": 1,
        "QC_PENDING": 2,
    }
    (logs_dir / "r1" / "runner_state.json").write_text(
        json.dumps({
            "wall_s": 300.0,
            "accounts": {"acct1": {"busy_s": 250.0, "idle_s": 50.0}},
            "counts": {**expected_counts, "SECRET_FREE_KEY": 99},
            "stop_reason": "",
            "waves": {},
        }),
        encoding="utf-8",
    )
    rep = bench_report.build_report(proj, logs=logs_dir)
    assert rep["runs"][0]["counts"] == expected_counts
    assert rep["runs"][0]["stop_kind"] == "NONE"


def test_codex_r1_high_2_standalone_intake_preserved_in_top_5_sinks(tmp_path: Path):
    proj = tmp_path / "proj_standalone_intake"
    proj.mkdir()
    (proj / "master_lock.json").write_text(json.dumps({"duration_s": 60.0, **_GATES_OK}), encoding="utf-8")
    # Reproduction from codex_r1_out.md #2:
    # `lane_intake=[0, 1]` wraps nested `intake_commit=[0, 1]`, followed by standalone `intake_stage=[60, 660]`.
    rows = [
        {"schema": 1, "stage": "lane_intake", "status": "OK", "start": "2026-11-27T10:00:00Z", "end": "2026-11-27T10:00:01Z", "wall_s": 1.0},
        {"schema": 1, "stage": "intake_commit", "status": "OK", "start": "2026-11-27T10:00:00Z", "end": "2026-11-27T10:00:01Z", "wall_s": 1.0},
        {"schema": 1, "stage": "intake_stage", "status": "OK", "start": "2026-11-27T10:01:00Z", "end": "2026-11-27T10:11:00Z", "wall_s": 600.0},
    ]
    (proj / "timings.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

    rep = bench_report.build_report(proj)
    assert rep["wall_s"]["total"] == pytest.approx(601.0)
    sinks = {s["sink"]: s for s in rep["top_5_time_sinks"]}
    # Nested `intake_commit` inside `lane_intake` is not double-counted, while standalone `intake_stage` is #1 sink!
    assert "intake_commit" not in sinks
    assert rep["top_5_time_sinks"][0]["sink"] == "intake_stage"
    assert sinks["intake_stage"]["union_s"] == pytest.approx(600.0)
    assert sinks["intake_stage"]["wall_share_pct"] == pytest.approx(99.8, abs=0.1)


def test_r2_stage_names_naming_accounts_are_redacted(tmp_path: Path):
    sentinel = "REVIEW_ACCOUNT_SENTINEL_X99"
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "master_lock.json").write_text(json.dumps({"duration_s": 60.0, **_GATES_OK}), encoding="utf-8")
    rows = [
        {"schema": 1, "stage": "note_account_D_released", "start": "2026-11-27T10:00:00Z",
         "end": "2026-11-27T10:01:00Z", "wall_s": 60.0},
        {"schema": 1, "stage": f"lane_acc_{sentinel}", "start": "2026-11-27T10:01:00Z",
         "end": "2026-11-27T10:02:00Z", "wall_s": 60.0},
        {"schema": 1, "stage": "lane_producer", "start": "2026-11-27T10:02:00Z",
         "end": "2026-11-27T10:03:00Z", "wall_s": 60.0},
    ]
    (proj / "timings.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    rep = bench_report.build_report(proj)
    blob = json.dumps(rep) + bench_report.format_report_text(rep)
    assert sentinel not in blob
    assert "account" not in blob.lower()
    assert "note_redacted" in blob
    assert "lane_producer" in blob


def _row(stage: str, start: str, end: str, wall: float, **extra):
    return {"schema": 1, "stage": stage, "status": "OK", "start": start, "end": end, "wall_s": wall, **extra}


def _write_rows(path: Path, rows) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def test_r2h_high_1_job_subfolder_timings_are_loaded_and_deduped(tmp_path: Path):
    proj = tmp_path / "proj_jobs"
    proj.mkdir()
    (proj / "master_lock.json").write_text(json.dumps({"duration_s": 60.0, **_GATES_OK}), encoding="utf-8")
    _write_rows(proj / "timings.jsonl", [_row("assemble", "2026-11-27T10:20:00Z", "2026-11-27T10:21:00Z", 60.0)])
    # The real producer writes keyframes/videos and producer.* rows into jobs/<job>/timings.jsonl.
    _write_rows(proj / "jobs" / "j1" / "timings.jsonl", [
        _row("videos", "2026-11-27T10:00:00Z", "2026-11-27T10:20:00Z", 1200.0),
        _row("producer.render_wait", "2026-11-27T10:00:10Z", "2026-11-27T10:19:50Z", 1180.0),
    ])
    rep = bench_report.build_report(proj)
    assert rep["wall_s"]["total"] == pytest.approx(1260.0)
    assert rep["wall_min_per_film_min"]["total"] == pytest.approx(21.0)
    assert rep["wall_min_per_film_min"]["meets_gate_15"] is False
    assert rep["rows_total"] == 3
    assert "producer.render_wait" in {s["sink"] for s in rep["top_5_time_sinks"]}

    # A row present in both the root file and a job file is counted once.
    _write_rows(proj / "timings.jsonl", [
        _row("assemble", "2026-11-27T10:20:00Z", "2026-11-27T10:21:00Z", 60.0),
        _row("videos", "2026-11-27T10:00:00Z", "2026-11-27T10:20:00Z", 1200.0),
    ])
    rep2 = bench_report.build_report(proj)
    assert rep2["rows_total"] == 3
    assert rep2["wall_s"]["total"] == pytest.approx(1260.0)
    assert {s["stage"]: s["count"] for s in rep2["stage_shares"]}["videos"] == 1


def test_r2h_high_2_ledger_take1_retry_after_failed_qc_is_rework(tmp_path: Path):
    proj = tmp_path / "proj_qc_retry"
    proj.mkdir()
    (proj / "master_lock.json").write_text(json.dumps({"duration_s": 60.0, **_GATES_OK}), encoding="utf-8")
    (proj / "film_send_ledger.json").write_text(json.dumps({"entries": [{
        "take_identity": {"shot_id": "S01", "shot_version": 1, "take_index": 1},
        "attempts": [{"wave_id": "w1", "batch_id": "cccc55556666", "shot_version": 1, "take_index": 1}],
    }]}), encoding="utf-8")
    first = _row("lane_qc_async", "2026-11-27T10:00:00Z", "2026-11-27T10:01:00Z", 60.0, wave_id="w1")
    first["status"] = "EXIT_1"
    second = _row("lane_qc_async", "2026-11-27T10:01:00Z", "2026-11-27T10:02:00Z", 60.0, wave_id="w1")
    _write_rows(proj / "timings.jsonl", [first, second])
    rep = bench_report.build_report(proj)
    assert rep["wall_s"]["first_pass"] == pytest.approx(60.0)
    assert rep["wall_s"]["rework_added"] == pytest.approx(60.0)
    assert rep["wall_s"]["total"] == pytest.approx(120.0)
    assert rep["classification_sources"]["retry_after_failure"] == 1


def test_r2h_high_3_master_failing_delivery_gate_is_not_accepted(tmp_path: Path):
    for name, lock in (
        ("both_false", {"loudness_ok": False, "stem_ok": False}),
        ("one_false", {"loudness_ok": True, "stem_ok": False}),
        ("missing", {}),  # cmd_deliver: only an explicit True passes
    ):
        proj = tmp_path / name
        proj.mkdir()
        (proj / "master_lock.json").write_text(json.dumps({"duration_s": 60.0, **lock}), encoding="utf-8")
        _write_rows(proj / "timings.jsonl", [_row("assemble", "2026-11-27T10:00:00Z", "2026-11-27T10:01:00Z", 60.0)])
        rep = bench_report.build_report(proj)
        assert rep["status"] == "MASTER_NOT_DELIVERY_READY", name
        assert rep["accepted_screen_s"] == 0
        assert rep["wall_min_per_film_min"]["meets_gate_15"] is False
        assert rep["wall_min_per_film_min"]["meets_target_10"] is False
        assert rep["wall_min_per_film_min"]["total"] is None
        assert "delivery" in rep["status_reason"]
        assert "MASTER_NOT_DELIVERY_READY" in bench_report.format_report_text(rep)


def test_p1_2_json_never_writes_through_an_alias_of_an_asset(tmp_path: Path):
    """P1-2: --json wrote in place, so a hardlink of an asset that is not a listed input had its bytes replaced."""
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "master_lock.json").write_text(json.dumps({"duration_s": 60.0, **_GATES_OK}), encoding="utf-8")
    (proj / "timings.jsonl").write_text(
        json.dumps({"schema": 1, "stage": "assemble", "status": "OK", "start": "2026-11-27T10:00:00Z",
                    "end": "2026-11-27T10:01:00Z", "wall_s": 60.0}) + chr(10), encoding="utf-8")
    asset = tmp_path / "assets" / "take.bin"
    asset.parent.mkdir()
    asset.write_bytes(b"ASSET-BYTES")
    alias = tmp_path / "out.json"
    os.link(asset, alias)
    proc = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "bench_report.py"), str(proj), "--json", str(alias)],
        capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    assert asset.read_bytes() == b"ASSET-BYTES"
    assert json.loads(alias.read_text(encoding="utf-8"))
    assert not list(tmp_path.glob(".out.json.*.tmp"))


def test_p1_2_temp_name_is_never_an_existing_alias(tmp_path: Path, capsys):
    """Codex r1 H4: the temp file used to be `.<name>.<pid>.tmp`, opened with truncate; an alias planted at that name
    had the asset overwritten and was then deleted. The temp file is now created exclusively."""
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "master_lock.json").write_text(json.dumps({"duration_s": 60.0, **_GATES_OK}), encoding="utf-8")
    (proj / "timings.jsonl").write_text(
        json.dumps({"schema": 1, "stage": "assemble", "status": "OK", "start": "2026-11-27T10:00:00Z",
                    "end": "2026-11-27T10:01:00Z", "wall_s": 60.0}) + chr(10), encoding="utf-8")
    asset = tmp_path / "assets" / "take.bin"
    asset.parent.mkdir()
    asset.write_bytes(b"ASSET-BYTES")
    out = tmp_path / "out.json"
    planted = tmp_path / f".out.json.{os.getpid()}.tmp"
    os.link(asset, planted)
    assert bench_report.main([str(proj), "--json", str(out)]) == 0
    capsys.readouterr()
    assert asset.read_bytes() == b"ASSET-BYTES" and planted.read_bytes() == b"ASSET-BYTES"
    assert json.loads(out.read_text(encoding="utf-8"))
    assert sorted(p.name for p in tmp_path.glob(".out.json.*.tmp")) == [planted.name]
