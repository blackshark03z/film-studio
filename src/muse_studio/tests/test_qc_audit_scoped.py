"""WP-S1: ``qc-audit --shots`` re-audits only a lane wave's shots; every other shot keeps the previous report's records
verbatim (its canonical clip is never touched), the cache keeps the other shots' entries, and without a usable previous
report the run falls back to today's full audit. The engine is stubbed: no ffmpeg, no ASR, no provider."""
import json
from pathlib import Path

import muse_studio.cli as cli
from muse_studio.core import stage_timings
from muse_studio.core.autoprod_orchestrator import _render_fingerprint
from muse_studio.tests.test_parallel_pool_nx6 import _seed_manifest_project
from muse_studio.tests.test_qc_audit_incremental import SCORES, _counting_eval, _project, _run
from muse_studio.tests.test_review6_fixes import _audit, _make_batch, _shots


def _cache_keys(proj: Path) -> set:
    return set(json.loads((proj / cli.QC_AUDIT_CACHE_FILE).read_text(encoding="utf-8"))["entries"])


def test_no_shots_flag_has_no_scope_key(tmp_path: Path, monkeypatch, capsys):
    proj, _, _ = _project(tmp_path)
    _counting_eval(monkeypatch, SCORES)
    assert _run(proj, capsys) == 0
    assert "audit_scope" not in _audit(proj)


def test_scoped_run_audits_only_the_wave(tmp_path: Path, monkeypatch, capsys):
    proj, sids, clips = _project(tmp_path)
    calls = _counting_eval(monkeypatch, SCORES)
    assert _run(proj, capsys) == 0
    before = _audit(proj)
    keys_before = _cache_keys(proj)
    canon_other = proj / "verified_clips" / f"{sids[1]}.mp4"
    other_bytes = canon_other.read_bytes()
    # both shots get new takes; only the first is in the wave
    clips[sids[0]].write_bytes(b"A2" + b"\x00" * (110 * 1024))
    clips[sids[1]].write_bytes(b"B2" + b"\x00" * (110 * 1024))
    calls.clear()
    assert _run(proj, capsys, "--shots", f"{sids[0]},NOT_A_SHOT") == 0
    assert {sid for _, sid in calls} == {sids[0]}, calls
    after = _audit(proj)
    assert after["audit_scope"] == {"shots": [sids[0]], "carried": 1}
    assert after["per_shot_qc"][sids[1]] == before["per_shot_qc"][sids[1]]
    assert after["passed_clips"][sids[1]] == before["passed_clips"][sids[1]]
    assert after["render_fingerprints"].get(sids[1]) == before["render_fingerprints"].get(sids[1])
    assert canon_other.read_bytes() == other_bytes, "an out-of-scope canonical clip was rewritten"
    assert keys_before <= _cache_keys(proj), "a scoped run pruned other shots' cache entries"
    assert after["total_shots"] == 2 and after["passed_count"] == len(after["passed_clips"])
    rows = [r for r in stage_timings.read_rows(proj) if r.get("stage") == "qc_audit"]
    assert rows[-1].get("qc_scope_shots") == 1
    # the full audit afterwards sees the new take of the out-of-scope shot as usual
    calls.clear()
    assert _run(proj, capsys) == 0
    assert ("B2", sids[1]) in calls and "audit_scope" not in _audit(proj)


def test_scoped_without_previous_report_falls_back_to_full(tmp_path: Path, monkeypatch, capsys):
    proj, sids, _ = _project(tmp_path)
    calls = _counting_eval(monkeypatch, SCORES)
    assert _run(proj, capsys, "--shots", sids[0]) == 0
    assert {sid for _, sid in calls} == set(sids)
    assert "audit_scope" not in _audit(proj)


def test_scoped_with_other_engine_version_falls_back_to_full(tmp_path: Path, monkeypatch, capsys):
    proj, sids, _ = _project(tmp_path)
    calls = _counting_eval(monkeypatch, SCORES)
    assert _run(proj, capsys) == 0
    rep = _audit(proj)
    rep["qc_cache"]["engine_version"] = "old-engine"
    (proj / "qc_audit_report.json").write_text(json.dumps(rep), encoding="utf-8")
    calls.clear()
    assert _run(proj, capsys, "--shots", sids[0]) == 0
    assert "audit_scope" not in _audit(proj)
    assert set(_audit(proj)["per_shot_qc"]) == set(sids)


def test_shot_unknown_to_previous_report_is_audited(tmp_path: Path, monkeypatch, capsys):
    proj = _seed_manifest_project(tmp_path / "proj", num_shots=3)
    shots = _shots(proj)
    sids = sorted(shots)
    for sid, tag, bid in zip(sids, (b"A1", b"B1", b"A2"), ("POOL_A_R01_B01", "POOL_B_R01_B01", "POOL_C_R01_B01")):
        _make_batch(proj, bid, sid, tag, fingerprint=_render_fingerprint(shots[sid], False))
    calls = _counting_eval(monkeypatch, SCORES)
    assert _run(proj, capsys) == 0
    rep = _audit(proj)
    rep["per_shot_qc"].pop(sids[2])
    rep["passed_clips"].pop(sids[2], None)
    rep["failed_or_missing"] = [f for f in rep["failed_or_missing"] if f.get("shot_id") != sids[2]]
    (proj / "qc_audit_report.json").write_text(json.dumps(rep), encoding="utf-8")
    calls.clear()
    assert _run(proj, capsys, "--shots", sids[0]) == 0
    out = _audit(proj)
    assert out["audit_scope"]["shots"] == sorted([sids[0], sids[2]])
    assert set(out["per_shot_qc"]) == set(sids)


def test_assemble_refuses_a_scoped_report(tmp_path: Path, monkeypatch, capsys):
    proj, sids, _ = _project(tmp_path)
    _counting_eval(monkeypatch, SCORES)
    assert _run(proj, capsys) == 0
    assert _run(proj, capsys, "--shots", sids[0]) == 0
    assert "audit_scope" in _audit(proj)
    rc = cli.cmd_assemble(cli.build_parser().parse_args(["assemble", str(proj)]))
    assert rc == 1 and "QC_AUDIT_PARTIAL" in capsys.readouterr().out
