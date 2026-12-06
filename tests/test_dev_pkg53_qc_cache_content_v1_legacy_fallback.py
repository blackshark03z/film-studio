"""Dev Package #53: zero-cost legacy-to-content_v1 QC cache fallback migration.

When `STUDIO_QC_KEY_CONTENT_V1=1` is enabled on an in-progress episode (`E8`, `E14`, `E10`) whose
`qc_audit_cache.json` was populated under legacy path-key mode, `_qc_cache_lookup` falls back to
the legacy key (which hashed the exact same clip SHA-256, render fingerprint, min duration, and
literal reference paths) and promotes the hit to the new `content_v1` key without re-decoding or
re-running Whisper / InsightFace (~35+ wall minutes saved across in-progress films).
"""
from __future__ import annotations

from pathlib import Path

from muse_studio import cli as MCLI


def test_content_v1_qc_cache_reuses_legacy_key_without_reevaluation(tmp_path: Path, monkeypatch) -> None:
    ref_img = tmp_path / "KF_SHOT_001.png"
    ref_img.write_bytes(b"png-bytes-v1")
    shot = {
        "shot_id": "SHOT_001_CH01",
        "first_frame_path": str(ref_img.resolve()),
        "dialogue": "Hold the weld steady.",
    }
    clip_sha = "a" * 64
    render_fp = "b" * 64
    min_dur = 6.0

    monkeypatch.delenv("STUDIO_QC_KEY_CONTENT_V1", raising=False)
    legacy_key = MCLI._qc_cache_key(clip_sha, shot, render_fp, min_dur)
    cached_verdict = {"passed": True, "score": 0.96}
    cache_in = {legacy_key: cached_verdict}

    monkeypatch.setenv("STUDIO_QC_KEY_CONTENT_V1", "1")
    new_key, hit = MCLI._qc_cache_lookup(cache_in, clip_sha, shot, render_fp, min_dur)
    assert new_key != legacy_key
    assert hit == cached_verdict

    # If the clip SHA or render fingerprint changes, fallback must NOT match
    _k2, miss = MCLI._qc_cache_lookup(cache_in, "c" * 64, shot, render_fp, min_dur)
    assert miss is None
