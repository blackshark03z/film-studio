"""Dev Package #43: Size-scaled fs.raw open timeout and 180s minimum video-zip download_start_timeout_ms over slow proxies."""
from __future__ import annotations

import asyncio

from muse_studio.core import headless_muse_client as H
from muse_studio.core import muse_rpc


def test_compute_fs_raw_open_timeout_scales_for_large_multi_video_zips() -> None:
    # Small 4 MB still zip keeps 120s fast fail
    assert muse_rpc.compute_fs_raw_open_timeout_ms(4 * 1024 * 1024, timeout_ms=600000) == 120000
    # Large 36 MB 6-video zip scales well above 120s (~444s) up to timeout_ms cap
    t_large = muse_rpc.compute_fs_raw_open_timeout_ms(36 * 1024 * 1024, timeout_ms=600000)
    assert 400000 <= t_large <= 600000
    # Always respects overall timeout_ms ceiling
    assert muse_rpc.compute_fs_raw_open_timeout_ms(36 * 1024 * 1024, timeout_ms=240000) == 240000


def test_download_start_timeout_ms_enforces_180s_floor_for_video_result_zips() -> None:
    assert H.download_start_timeout_ms({}) == 180000
    # Explicit 30s env still honored for non-video / stills zips
    assert H.download_start_timeout_ms({H.DOWNLOAD_START_TIMEOUT_MS_ENV: "30000"}, is_video_zip=False) == 30000
    # Video _result.zip upgrades legacy 60s env to 180s (capped by download_timeout_ms)
    assert H.download_start_timeout_ms({H.DOWNLOAD_START_TIMEOUT_MS_ENV: "60000"}, is_video_zip=True) == 180000
    assert H.download_start_timeout_ms(
        {H.DOWNLOAD_START_TIMEOUT_MS_ENV: "60000", H.DOWNLOAD_TIMEOUT_MS_ENV: "150000"},
        is_video_zip=True,
    ) == 150000


def test_read_sandbox_file_passes_size_scaled_open_timeout_to_page_evaluate() -> None:
    seen_ms: list[int] = []
    payload = b"z" * 1024

    class FakePage:
        async def evaluate(self, script: str, arg: list) -> object:
            if script == muse_rpc._RAW_OPEN_JS:
                _path, ms, _key = arg
                seen_ms.append(int(ms))
                return {"size": len(payload)}
            if script == muse_rpc._RAW_SLICE_JS:
                import base64

                _key, st, en = arg
                return base64.b64encode(payload[st:en]).decode()
            return True

    out = asyncio.run(muse_rpc.read_sandbox_file(FakePage(), "workspace/b1_result.zip", expected_size=len(payload), timeout_ms=500000))
    assert out == payload
    assert seen_ms == [120000]
