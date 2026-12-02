"""Handoff size: video references are shrunk like keyframe ones, oversize handoffs are refused before any send,
and the attach-to-Enter wait scales with the handoff size."""
import io
import json
import os
import zipfile

import pytest
from PIL import Image

from muse_studio.core import batch_packager
from muse_studio.core.batch_packager import (
    REF_MAX_BYTES,
    BatchPackager,
    HandoffTooLargeError,
    KeyframeItem,
    ShotItem,
)
from muse_studio.core.headless_muse_client import UPLOAD_SETTLE_MAX_S, upload_settle_seconds


def _noise_png(path, size):
    Image.frombytes("RGB", size, os.urandom(size[0] * size[1] * 3)).save(path)


def _t0(path):
    Image.new("RGB", (1280, 720), (40, 60, 80)).save(path)


def test_video_handoff_shrinks_large_references_and_keeps_small_ones(tmp_path):
    t0, big, small = tmp_path / "t0.png", tmp_path / "big.png", tmp_path / "small.png"
    _t0(t0)
    _noise_png(big, (2048, 1152))
    Image.new("RGB", (64, 64), (10, 20, 30)).save(small)
    assert big.stat().st_size > REF_MAX_BYTES
    shot = ShotItem(shot_id="S07", prompt="p", first_frame_path=str(t0), duration_s=5,
                    extra_refs=[str(big), str(small)])
    zp, _ = BatchPackager.create_batch_handoff("B1", [shot], tmp_path / "out")
    with zipfile.ZipFile(zp) as z:
        req_name = next(n for n in z.namelist() if n.endswith("request.json"))
        folder = req_name.rsplit("/", 1)[0]
        req = json.loads(z.read(req_name))
        assert [r["path"] for r in req["references"]] == ["assets/ref_01.jpg", "assets/ref_02.png"]
        ref1 = z.read(f"{folder}/assets/ref_01.jpg")
        with Image.open(io.BytesIO(ref1)) as im:
            assert im.format == "JPEG" and max(im.size) <= 1536
        assert len(ref1) < big.stat().st_size
        assert z.read(f"{folder}/assets/ref_02.png") == small.read_bytes()
        # request.json hashes the bytes actually shipped, not the original files.
        import hashlib
        for r in req["references"]:
            assert r["sha256"] == hashlib.sha256(z.read(f"{folder}/{r['path']}")).hexdigest()
        # The first frame is untouched by the reference shrink.
        assert z.read(f"{folder}/assets/00.png") == t0.read_bytes()


def test_oversize_video_handoff_is_refused_and_nothing_is_written(tmp_path, monkeypatch):
    t0 = tmp_path / "t0.png"
    _t0(t0)
    monkeypatch.setattr(batch_packager, "MAX_HANDOFF_BYTES", 1_000)
    shot = ShotItem(shot_id="S01", prompt="p", first_frame_path=str(t0), duration_s=5)
    out = tmp_path / "out"
    with pytest.raises(HandoffTooLargeError, match="HANDOFF_TOO_LARGE"):
        BatchPackager.create_batch_handoff("B2", [shot], out)
    assert not (out / "B2_handoff.zip").exists()
    assert not (out / "B2_relay_message.txt").exists()


def test_oversize_keyframe_handoff_is_refused_and_nothing_is_written(tmp_path, monkeypatch):
    ref = tmp_path / "ref.png"
    _noise_png(ref, (256, 256))
    monkeypatch.setattr(batch_packager, "MAX_HANDOFF_BYTES", 1_000)
    kf = KeyframeItem(kf_id="KF_S01", prompt="p", reference_images=[str(ref)])
    out = tmp_path / "out"
    with pytest.raises(HandoffTooLargeError):
        BatchPackager.create_keyframe_handoff("B3", [kf], out)
    assert not (out / "B3_kf_handoff.zip").exists()


def test_upload_wait_scales_with_size_and_is_capped():
    # The old wait was 2 s + 1 s/MB (37 MB got 39 s and never registered); the new one budgets ~3x slower uplinks.
    assert upload_settle_seconds(16_000_000) >= 3 * (2.0 + 16)
    assert upload_settle_seconds(8_000_000) >= 30
    assert upload_settle_seconds(500_000_000) == UPLOAD_SETTLE_MAX_S
    assert upload_settle_seconds(16_000_000) <= UPLOAD_SETTLE_MAX_S


def test_preflight_raises_before_anything_is_written_in_the_target(tmp_path, monkeypatch):
    t0 = tmp_path / "t0.png"
    _t0(t0)
    shot = ShotItem(shot_id="S01", prompt="p", first_frame_path=str(t0), duration_s=5)
    BatchPackager.preflight_handoff("B4", [shot], "video")   # fits: no error, nothing to keep
    monkeypatch.setattr(batch_packager, "MAX_HANDOFF_BYTES", 1_000)
    with pytest.raises(HandoffTooLargeError):
        BatchPackager.preflight_handoff("B4", [shot], "video")
    kf = KeyframeItem(kf_id="KF_S01", prompt="p", reference_images=[str(t0)])
    with pytest.raises(HandoffTooLargeError):
        BatchPackager.preflight_handoff("B5", [kf], "stills")
    missing = ShotItem(shot_id="S02", prompt="p", first_frame_path=str(tmp_path / "nope.png"), duration_s=5)
    monkeypatch.undo()
    with pytest.raises((OSError, ValueError)):
        BatchPackager.preflight_handoff("B6", [missing], "video")


def test_lane_send_refuses_oversize_batch_before_account_ledger_or_lease(tmp_path, monkeypatch):
    """The ceiling runs before the halt gate, the account check, the film-ledger attempt and the job-dir PENDING_SEND,
    so a refused batch is provably not sent and leaves nothing that would keep a lease held (Codex HIGH on L56)."""
    import asyncio
    from types import SimpleNamespace

    from muse_studio.core import lane_producer as lp
    from muse_studio.core.parallel_pool_engine import ParallelPoolEngine

    t0 = tmp_path / "t0.png"
    _t0(t0)
    job = tmp_path / "job"
    job.mkdir()
    (job / "shots_manifest.json").write_text(json.dumps({"shots": [
        {"shot_id": "S01", "compiled_prompt": "p", "first_frame_path": str(t0), "duration_s": 5}]}), "utf-8")
    monkeypatch.setattr(batch_packager, "MAX_HANDOFF_BYTES", 1_000)

    def boom(*a, **kw):
        raise AssertionError("touched before the size check")

    monkeypatch.setattr(lp, "record_before_enter", boom)
    engine = SimpleNamespace(_halt_gate=boom, client_factory=boom, inspect_capacity=boom)
    slots = [{"shot_id": "S01", "slot_id": "v01", "request_id": "r1", "child_key": "c1", "take_index": 1}]
    res = asyncio.run(ParallelPoolEngine._lane_send_inner(
        engine, job_dir=job, film=tmp_path / "film", req={"batch_id": "B7", "kind": "video"}, slots=slots,
        account_id="acc", simulate=False, incarnation_id="i", gate=object()))
    assert (res["status"], res["reason"]) == ("REFUSED", "HANDOFF_TOO_LARGE")
    assert {c["custody"] for c in res["children"]} == {lp.CUSTODY_NOT_SENT}
    assert sorted(p.name for p in job.iterdir()) == ["shots_manifest.json"]


def test_upload_settle_env_override_only_lengthens():
    """Ship1 D24: proxied uplinks get a per-run slower budget; bad or smaller values keep the default."""
    mb8 = 8_000_000
    base = upload_settle_seconds(mb8, env={})
    assert upload_settle_seconds(mb8, env={"AFP_UPLOAD_SETTLE_S_PER_MB": "20", "AFP_UPLOAD_SETTLE_MAX_S": "300"}) == 163.0
    assert upload_settle_seconds(mb8, env={"AFP_UPLOAD_SETTLE_S_PER_MB": "20"}) == UPLOAD_SETTLE_MAX_S
    for bad in ("", "x", "-5", "1", "nan", "0"):
        assert upload_settle_seconds(mb8, env={"AFP_UPLOAD_SETTLE_S_PER_MB": bad, "AFP_UPLOAD_SETTLE_MAX_S": bad}) == base
    assert upload_settle_seconds(500_000_000, env={"AFP_UPLOAD_SETTLE_MAX_S": "240"}) == 240.0


def test_download_button_wait_env_floor_and_default():
    # ship1 D49: the Download button is polled for, bounded; bad values fall back, tiny values hit the floor.
    from muse_studio.core.headless_muse_client import download_button_wait_seconds
    assert download_button_wait_seconds({}) == 20.0
    assert download_button_wait_seconds({"AFP_DOWNLOAD_BUTTON_WAIT_S": "45"}) == 45.0
    assert download_button_wait_seconds({"AFP_DOWNLOAD_BUTTON_WAIT_S": "0.1"}) == 2.0
    assert download_button_wait_seconds({"AFP_DOWNLOAD_BUTTON_WAIT_S": "nan"}) == 20.0
    assert download_button_wait_seconds({"AFP_DOWNLOAD_BUTTON_WAIT_S": "x"}) == 20.0


def test_download_button_appears_late_is_found():
    import asyncio
    from muse_studio.core import headless_muse_client as H

    class _Loc:
        def __init__(self, n):
            self.n = n

        async def count(self):
            return self.n

    class _Page:
        def __init__(self):
            self.looks = 0

        def get_by_role(self, *a, **k):
            self.looks += 1
            return _Loc(1 if self.looks >= 3 else 0)

        def locator(self, sel):
            return _Loc(0)

    pg = _Page()
    found = []

    async def run():
        for _ in range(4):
            b = await H.HeadlessMuseClient._find_download_button(pg)
            found.append(b is not None)

    asyncio.run(run())
    assert found == [False, False, True, True]
