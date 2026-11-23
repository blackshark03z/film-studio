import json
from pathlib import Path

from muse_studio import cli
from muse_studio.tests.test_parallel_pool_nx6 import _make_clean_16_9_png, _seed_manifest_project


def _write_index(proj: Path) -> None:
    kdir = proj / "assets" / "keyframes"
    kdir.mkdir(parents=True, exist_ok=True)
    (kdir / "keyframes_index.json").write_text(json.dumps({"scenes": {}}), encoding="utf-8")


def _set_first_frames(proj: Path, paths) -> None:
    mp = proj / "shots_manifest.json"
    manifest = json.loads(mp.read_text(encoding="utf-8"))
    for shot, p in zip(manifest["shots"], paths):
        shot["first_frame_path"] = str(p)
    mp.write_text(json.dumps(manifest, indent=2), encoding="utf-8")


def _run(proj: Path, capsys):
    rc = cli.main(["preflight", str(proj), "--no-srt-gate"])
    capsys.readouterr()
    return rc, json.loads((proj / "preflight_report.json").read_text(encoding="utf-8"))


def test_no_index_skips_gate(tmp_path: Path, capsys):
    proj = _seed_manifest_project(tmp_path / "proj", num_shots=2)  # shots bound to the anchor
    rc, rep = _run(proj, capsys)
    assert rep["keyframe_gate"] == "NO_INDEX"
    assert not [e for e in rep["errors"] if "FIRST_FRAME_IS_ANCHOR" in str(e["error"]) or "KEYFRAME_MISSING" in str(e["error"])]


def test_index_with_anchor_bound_shot_fails(tmp_path: Path, capsys):
    proj = _seed_manifest_project(tmp_path / "proj", num_shots=2)
    _write_index(proj)
    rc, rep = _run(proj, capsys)
    assert rc == 1 and rep["passed"] is False and rep["keyframe_gate"] == "FAIL"
    hits = [e for e in rep["errors"] if str(e["error"]).startswith("FIRST_FRAME_IS_ANCHOR")]
    assert len(hits) == 2 and all(e["severity"] == "HARD" for e in hits)
    assert {e["shot_id"] for e in hits} == {"SHOT_001_CH01", "SHOT_002_CH01"}


def test_index_with_empty_or_missing_first_frame_fails(tmp_path: Path, capsys):
    proj = _seed_manifest_project(tmp_path / "proj", num_shots=2)
    _write_index(proj)
    kf = _make_clean_16_9_png(proj / "assets" / "keyframes" / "sc1.png")
    _set_first_frames(proj, ["", proj / "assets" / "keyframes" / "nope.png"])
    rc, rep = _run(proj, capsys)
    assert rc == 1 and rep["keyframe_gate"] == "FAIL"
    hits = [e for e in rep["errors"] if str(e["error"]).startswith("KEYFRAME_MISSING")]
    assert {e["shot_id"] for e in hits} == {"SHOT_001_CH01", "SHOT_002_CH01"}
    assert kf.exists()


def test_index_with_real_keyframes_passes(tmp_path: Path, capsys):
    proj = _seed_manifest_project(tmp_path / "proj", num_shots=2)
    _write_index(proj)
    kf = _make_clean_16_9_png(proj / "assets" / "keyframes" / "sc1.png")
    su = _make_clean_16_9_png(proj / "assets" / "setups" / "sc2.png")
    _set_first_frames(proj, [kf, su])
    rc, rep = _run(proj, capsys)
    assert rep["keyframe_gate"] == "PASS"
    assert not [e for e in rep["errors"] if "FIRST_FRAME_IS_ANCHOR" in str(e["error"]) or "KEYFRAME_MISSING" in str(e["error"])]
    assert rc == (0 if rep["passed"] else 1)


def test_helper_resolves_paths_case_insensitively_inside_anchors(tmp_path: Path):
    proj = tmp_path / "proj"
    anchor = _make_clean_16_9_png(proj / "assets" / "anchors" / "sub" / "a.png")
    _write_index(proj)
    gate, errs = cli._keyframe_gate_errors(proj, {"shots": [{"shot_id": "S1", "first_frame_path": str(anchor)}]})
    assert gate == "FAIL" and errs[0]["error"].startswith("FIRST_FRAME_IS_ANCHOR")
