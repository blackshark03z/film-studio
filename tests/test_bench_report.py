"""Tests for `tools/bench_report.py` and `docs/production/BENCH_SHOT_SET.md` (Pack C)."""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import bench_report  # noqa: E402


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
        json.dumps({"duration_s": 60.0, "master_mp4": "master.mp4"}),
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
    (proj / "master_lock.json").write_text(json.dumps({"duration_s": 60.0}), encoding="utf-8")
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
