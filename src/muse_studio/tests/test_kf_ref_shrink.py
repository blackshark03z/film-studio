"""Keyframe handoff references: large PNGs ship as <= 1536 px JPEGs, small ones byte-for-byte."""
import io
import json
import os
import zipfile

from PIL import Image

from muse_studio.core.batch_packager import REF_MAX_BYTES, BatchPackager, KeyframeItem


def _noise_png(path, size):
    Image.frombytes("RGB", size, os.urandom(size[0] * size[1] * 3)).save(path)


def test_large_reference_is_shrunk_small_is_kept(tmp_path):
    big, small = tmp_path / "big.png", tmp_path / "small.png"
    _noise_png(big, (2048, 2048))
    Image.new("RGB", (64, 64), (10, 20, 30)).save(small)
    assert big.stat().st_size > REF_MAX_BYTES
    kf = KeyframeItem(kf_id="KF_S01", prompt="p", reference_images=[str(big), str(small)])
    zp, _ = BatchPackager.create_keyframe_handoff("B1", [kf], tmp_path / "out")
    with zipfile.ZipFile(zp) as z:
        names = z.namelist()
        req = json.loads(z.read(next(n for n in names if n.endswith("request.json"))))
        paths = [r["path"] for r in req["references"]]
        assert paths == ["refs/ref_01.jpg", "refs/ref_02.png"]
        folder = next(n for n in names if n.endswith("request.json")).rsplit("/", 1)[0]
        with Image.open(io.BytesIO(z.read(f"{folder}/refs/ref_01.jpg"))) as im:
            assert im.format == "JPEG" and max(im.size) <= 1536
        assert z.read(f"{folder}/refs/ref_02.png") == small.read_bytes()
