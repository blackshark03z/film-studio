import io
import os

import pytest
from PIL import Image

from core.image_shrink import Attachment, fit_images_in_memory


def _noise(size, mode="RGB"):
    channels = len(mode)
    return Image.frombytes(mode, size, os.urandom(size[0] * size[1] * channels))


def _png(img):
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_under_limit_is_byte_identical():
    items = [("a.png", b"abc"), ("b.jpg", b"defg"), ("c.bin", b"x")]
    out = fit_images_in_memory(items, max_total_bytes=100)
    assert [a.data for a in out] == [d for _, d in items]
    assert [a.name for a in out] == ["a.png", "b.jpg", "c.bin"]
    assert [a.mime for a in out] == ["image/png", "image/jpeg", "application/octet-stream"]
    assert not any(a.shrunk for a in out)
    assert isinstance(out[0], Attachment)


def test_over_limit_shrinks_only_big_ones():
    small = _png(_noise((20, 20)))
    big1 = _png(_noise((400, 400)))
    big2 = _png(_noise((500, 300)))
    limit = 300_000
    items = [("s.png", small), ("big1.png", big1), ("mid.png", small), ("big2.png", big2)]
    assert sum(len(d) for _, d in items) > limit
    out = fit_images_in_memory(items, max_total_bytes=limit)
    assert len(out) == 4
    assert sum(len(a.data) for a in out) <= limit
    assert [a.shrunk for a in out] == [False, True, False, True]
    assert out[0].data == small and out[2].data == small
    assert out[0].name == "s.png" and out[2].name == "mid.png"
    assert out[1].name.startswith("big1.") and out[3].name.startswith("big2.")
    for a in out:
        with Image.open(io.BytesIO(a.data)) as im:
            im.load()
            assert max(im.size) <= 2048


def test_longest_edge_capped_at_2048():
    big = _png(_noise((2300, 200)))
    out = fit_images_in_memory([("w.png", big)], max_total_bytes=500_000)
    assert out[0].shrunk
    with Image.open(io.BytesIO(out[0].data)) as im:
        assert max(im.size) <= 2048


def test_rgba_stays_decodable():
    rgba = _png(_noise((400, 400), "RGBA"))
    out = fit_images_in_memory([("t.png", rgba)], max_total_bytes=100_000)
    assert out[0].shrunk and out[0].name in ("t.png", "t.jpg")
    assert out[0].mime in ("image/png", "image/jpeg")
    with Image.open(io.BytesIO(out[0].data)) as im:
        im.load()


def test_exif_orientation_applied():
    img = _noise((400, 200))
    exif = Image.Exif()
    exif[0x0112] = 6
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=100, exif=exif)
    data = buf.getvalue()
    out = fit_images_in_memory([("r.jpg", data)], max_total_bytes=len(data) // 2)
    assert out[0].shrunk
    with Image.open(io.BytesIO(out[0].data)) as im:
        assert im.size[0] < im.size[1]  # width/height swapped by the EXIF rotation


def test_undecodable_big_blob_raises():
    with pytest.raises(ValueError, match="broken.png"):
        fit_images_in_memory([("broken.png", b"\x00" * 5000)], max_total_bytes=1000)


def test_impossible_limit_raises():
    big = _png(_noise((200, 200)))
    with pytest.raises(ValueError):
        fit_images_in_memory([("x.png", big)], max_total_bytes=50)
