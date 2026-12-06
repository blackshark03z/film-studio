"""Dev Package #38: Canonical storage-aware O(N) cleanup_registered() for zips + unlinked duplicate batch media."""
from __future__ import annotations

import json
import os
from pathlib import Path
import zipfile

from film_pipeline.agentic import lane_autopilot as ap
from film_pipeline.agentic import lane_ledger


def _make_bare_ctx(tmp_path: Path) -> ap.Ctx:
    muse = tmp_path / "muse"
    film = tmp_path / "film"
    logs = film / "_autopilot" / "r1"
    muse.mkdir(parents=True)
    film.mkdir(parents=True)
    logs.mkdir(parents=True)
    cx = ap.Ctx.__new__(ap.Ctx)
    cx.muse = muse
    cx.film_root = film
    cx.D = logs
    cx.now = lambda: 0.0
    cx.iso = lambda: "2026-12-06T22:25:00Z"
    cx.st = {
        "jobs": {"job_a": {"wave": "w_a"}},
        "processed": {"w_a": True},
    }
    return cx


def test_cleanup_registered_reclaims_zips_and_duplicate_verified_clips_with_canonical_storage(
    tmp_path: Path, monkeypatch
) -> None:
    cx = _make_bare_ctx(tmp_path)
    led = {
        "entries": [
            {
                "take_identity": {"shot_id": "SHOT_001", "shot_version": 1, "take_index": 1},
                "attempts": [
                    {
                        "wave_id": "w_a",
                        "shot_id": "SHOT_001",
                        "status": "RESOLVED",
                        "reason": "RESULT_RECEIVED",
                        "recorded_at": "2026-12-06T22:00:00Z",
                    }
                ],
            }
        ]
    }
    monkeypatch.setattr(lane_ledger, "read_ledger", lambda m: led)

    # Canonical clip stored in muse/verified_clips and canonical still in muse/assets/keyframes
    clip_bytes = b"mp4-canonical-payload-" * 200
    kf_bytes = b"png-canonical-payload-" * 150
    unverified_bytes = b"mp4-unregistered-payload-" * 100

    (cx.muse / "verified_clips").mkdir(parents=True)
    canon_clip = cx.muse / "verified_clips" / "SHOT_001.mp4"
    canon_clip.write_bytes(clip_bytes)

    (cx.muse / "assets" / "keyframes").mkdir(parents=True)
    canon_kf = cx.muse / "assets" / "keyframes" / "KF_SHOT_001.png"
    canon_kf.write_bytes(kf_bytes)

    bdir = cx.muse / "jobs" / "job_a" / "BATCHES_V2" / "job_a"
    vclips = bdir / "verified_clips"
    vkfs = bdir / "verified_keyframes"
    vclips.mkdir(parents=True)
    vkfs.mkdir(parents=True)

    handoff_zip = bdir / "job_a_handoff.zip"
    handoff_zip.write_bytes(b"handoff-zip-bytes")

    result_zip = bdir / "job_a_result.zip"
    with zipfile.ZipFile(result_zip, "w") as zf:
        zf.writestr("SHOT_001.mp4", clip_bytes)
        zf.writestr("batch_receipt.json", "{}")

    dup_clip = vclips / "SHOT_001.mp4"
    dup_clip.write_bytes(clip_bytes)
    receipt_json = vclips / "SHOT_001_receipt.json"
    receipt_json.write_text('{"ok": true}', encoding="utf-8")

    # Unverified clip must NOT be deleted!
    unverified_clip = vclips / "SHOT_999.mp4"
    unverified_clip.write_bytes(unverified_bytes)

    # Hardlinked keyframe (nlink > 1) must be left untouched by dup_media unlink!
    hardlinked_kf = vkfs / "KF_SHOT_001.png"
    os.link(canon_kf, hardlinked_kf)

    freed = cx.cleanup_registered()
    assert freed > 0
    assert not handoff_zip.exists()
    assert not result_zip.exists()
    assert not dup_clip.exists()
    # Canonical files, JSON receipts, unverified media, and hardlinks remain intact
    assert canon_clip.exists()
    assert canon_kf.exists()
    assert receipt_json.exists()
    assert unverified_clip.exists()
    assert hardlinked_kf.exists()

    rows = [json.loads(x) for x in (cx.D / "cleanup.jsonl").read_text(encoding="utf-8").splitlines()]
    actions_by_name = {Path(r["path"]).name: r["action"] for r in rows}
    assert actions_by_name["job_a_handoff.zip"] == "DELETED"
    assert actions_by_name["job_a_result.zip"] == "DELETED"
    assert actions_by_name["SHOT_001.mp4"] == "DELETED"
    assert actions_by_name["SHOT_999.mp4"] == "SKIP_NOT_STORED"


def test_canonical_media_index_caches_sha256_across_repeated_calls(tmp_path: Path, monkeypatch) -> None:
    cx = _make_bare_ctx(tmp_path)
    takes = cx.film_root / "takes"
    takes.mkdir(parents=True)
    f1 = takes / "SHOT_010_v1_t1.mp4"
    f1.write_bytes(b"video-data-" * 64)

    calls = {"n": 0}
    real_sha = ap._sha256

    def counted_sha(p: Path) -> str:
        calls["n"] += 1
        return real_sha(p)

    monkeypatch.setattr(ap, "_sha256", counted_sha)
    idx1 = cx._canonical_media_index()
    idx2 = cx._canonical_media_index()
    assert idx1 == idx2
    assert calls["n"] == 1  # second call hits mtime+size cache without re-reading disk
