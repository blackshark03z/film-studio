from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from film_pipeline.agentic.lane_autopilot import _batch_clip


def test_batch_clip_relinks_pruned_verified_clip_when_receipt_sha_matches(tmp_path: Path) -> None:
    muse = tmp_path / "projects" / "cello"
    vdir = muse / "BATCHES_V2" / "fbec70e9ca74" / "verified_clips"
    takes_dir = tmp_path / "films" / "cello" / "takes"
    vdir.mkdir(parents=True)
    takes_dir.mkdir(parents=True)

    payload = b"verified-mp4-stream-bytes"
    sha = hashlib.sha256(payload).hexdigest()
    take = takes_dir / "SHOT_135_CH07_v16_t1.mp4"
    take.write_bytes(payload)

    # Simulate cleanup_registered() having removed SHOT_135_CH07.mp4 while keeping its receipt
    (vdir / "SHOT_135_CH07_receipt.json").write_text(
        json.dumps(
            {
                "batch_id": "fbec70e9ca74",
                "shot_id": "SHOT_135_CH07",
                "bytes": len(payload),
                "sha256": sha,
                "status": "ok",
            }
        ),
        encoding="utf-8",
    )

    resolved = _batch_clip(str(muse), "SHOT_135_CH07", take)
    expected = vdir / "SHOT_135_CH07.mp4"
    assert resolved == expected
    assert expected.is_file()
    assert expected.read_bytes() == payload
    assert os.path.samefile(take, expected)


def test_batch_clip_does_not_relink_when_receipt_sha_mismatches(tmp_path: Path) -> None:
    muse = tmp_path / "projects" / "cello"
    vdir = muse / "BATCHES_V2" / "fbec70e9ca74" / "verified_clips"
    takes_dir = tmp_path / "films" / "cello" / "takes"
    vdir.mkdir(parents=True)
    takes_dir.mkdir(parents=True)

    take = takes_dir / "SHOT_135_CH07_v16_t1.mp4"
    take.write_bytes(b"some-other-take")
    (vdir / "SHOT_135_CH07_receipt.json").write_text(
        json.dumps(
            {
                "batch_id": "fbec70e9ca74",
                "shot_id": "SHOT_135_CH07",
                "bytes": take.stat().st_size,
                "sha256": "0" * 64,
                "status": "ok",
            }
        ),
        encoding="utf-8",
    )

    resolved = _batch_clip(str(muse), "SHOT_135_CH07", take)
    assert resolved == take
    assert not (vdir / "SHOT_135_CH07.mp4").exists()
