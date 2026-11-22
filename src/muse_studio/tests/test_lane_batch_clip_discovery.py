"""A lane job batch (BATCHES_V2/<job>/, no handoff manifest) is mapped to shots through its batch receipt."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from muse_studio import cli


def _world(tmp_path: Path, *, receipt_sha: str | None = None, shot_id: str = "S15") -> Path:
    proj = tmp_path / "film"
    proj.mkdir()
    (proj / "shots_manifest.json").write_text(json.dumps({"shots": [{"shot_id": "S15"}, {"shot_id": "S16"}]}),
                                              encoding="utf-8")
    vdir = proj / "BATCHES_V2" / "5b7651c5547e" / "verified_clips"
    vdir.mkdir(parents=True)
    clip = vdir / "shot_01.mp4"
    clip.write_bytes(b"\x00" * (200 * 1024))
    sha = receipt_sha or hashlib.sha256(clip.read_bytes()).hexdigest()
    (vdir / "batch_receipt.json").write_text(json.dumps(
        {"batch_id": "5b7651c5547e", "shots": [{"shot_id": shot_id, "output_file": "shot_01.mp4", "sha256": sha}]}),
        encoding="utf-8")
    return proj


def _map(proj: Path) -> dict:
    manifest = json.loads((proj / "shots_manifest.json").read_text(encoding="utf-8"))
    return cli._discover_existing_clip_map(proj, manifest)


def test_receipt_maps_lane_clip_to_its_shot(tmp_path: Path):
    m = _map(_world(tmp_path))
    assert m["S15"].name == "shot_01.mp4"
    assert "S16" not in m


def test_receipt_sha_mismatch_is_not_a_candidate(tmp_path: Path):
    assert "S15" not in _map(_world(tmp_path, receipt_sha="0" * 64))


def test_receipt_shot_outside_manifest_is_ignored(tmp_path: Path):
    m = _map(_world(tmp_path, shot_id="S99"))
    assert m == {}
