"""In-memory image shrinking so a set of reference images fits Muse's 8 MiB attachment limit. Never writes to disk."""
import hashlib
import io
import mimetypes
import threading
from dataclasses import dataclass
from pathlib import PurePath
from typing import Dict, List, Sequence, Tuple

MAX_TOTAL_BYTES = 8 * 1024 * 1024
_BUDGET_FACTOR = 0.92
_JPEG_QUALITIES = (90, 82, 74, 65)
_START_EDGE = 2048
_EDGE_STEP = 0.85
_MIN_EDGE = 512
_FINAL_EDGE = 320
_SHRINK_LOCK = threading.Lock()
_MAX_SHRINK_CACHE = 128
_SHRINK_CACHE: Dict[Tuple[str, int, bytes, int], "Attachment"] = {}


@dataclass(frozen=True)
class Attachment:
    name: str
    mime: str
    data: bytes
    shrunk: bool


def _mime_for(name: str) -> str:
    return mimetypes.guess_type(name)[0] or "application/octet-stream"


def _edges(longest: int) -> List[int]:
    edge = min(longest, _START_EDGE)
    out: List[int] = []
    while edge >= _MIN_EDGE:
        out.append(edge)
        edge = int(edge * _EDGE_STEP)
    if not out or out[-1] > _FINAL_EDGE:
        out.append(min(_FINAL_EDGE, longest))
    return out


def _encode_png(img) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _encode_jpeg(img, quality: int) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality, progressive=True, optimize=True)
    return buf.getvalue()


def _flatten(img):
    from PIL import Image

    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        base = Image.new("RGB", rgba.size, (255, 255, 255))
        base.paste(rgba, mask=rgba.getchannel("A"))
        return base
    return img.convert("RGB")


def _has_alpha(img) -> bool:
    return img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info)


def _shrink_one(name: str, data: bytes, budget: int) -> Attachment:
    from PIL import Image, ImageOps

    ckey = (name, len(data), hashlib.blake2b(data, digest_size=12).digest(), int(budget))
    with _SHRINK_LOCK:
        hit = _SHRINK_CACHE.get(ckey)
        if hit is not None:
            return hit

    try:
        with Image.open(io.BytesIO(data)) as opened:
            opened.load()
            img = ImageOps.exif_transpose(opened)
            if img is opened:
                img = opened.copy()
    except Exception as e:
        raise ValueError(f"Cannot decode image '{name}' to shrink it: {e}") from e

    stem = PurePath(name).stem or "image"
    alpha = _has_alpha(img)
    longest = max(img.size)
    for edge in _edges(longest):
        if edge < longest:
            scale = edge / longest
            size = (max(1, round(img.width * scale)), max(1, round(img.height * scale)))
            resized = img.resize(size, Image.LANCZOS)
        else:
            resized = img
        if alpha:
            png = _encode_png(resized.convert("RGBA") if resized.mode != "RGBA" else resized)
            if len(png) <= budget:
                res = Attachment(f"{stem}.png", "image/png", png, True)
                with _SHRINK_LOCK:
                    if len(_SHRINK_CACHE) >= _MAX_SHRINK_CACHE:
                        _SHRINK_CACHE.pop(next(iter(_SHRINK_CACHE)))
                    _SHRINK_CACHE[ckey] = res
                return res
        flat = _flatten(resized)
        jpg90 = _encode_jpeg(flat, _JPEG_QUALITIES[0])
        if len(jpg90) <= budget:
            res = Attachment(f"{stem}.jpg", "image/jpeg", jpg90, True)
            with _SHRINK_LOCK:
                if len(_SHRINK_CACHE) >= _MAX_SHRINK_CACHE:
                    _SHRINK_CACHE.pop(next(iter(_SHRINK_CACHE)))
                _SHRINK_CACHE[ckey] = res
            return res
        # Fast bound check at lowest JPEG quality before spending CPU on intermediate qualities 82/74:
        jpg_low = _encode_jpeg(flat, _JPEG_QUALITIES[-1])
        if len(jpg_low) > budget:
            continue
        for quality in _JPEG_QUALITIES[1:-1]:
            jpg = _encode_jpeg(flat, quality)
            if len(jpg) <= budget:
                res = Attachment(f"{stem}.jpg", "image/jpeg", jpg, True)
                with _SHRINK_LOCK:
                    if len(_SHRINK_CACHE) >= _MAX_SHRINK_CACHE:
                        _SHRINK_CACHE.pop(next(iter(_SHRINK_CACHE)))
                    _SHRINK_CACHE[ckey] = res
                return res
        res = Attachment(f"{stem}.jpg", "image/jpeg", jpg_low, True)
        with _SHRINK_LOCK:
            if len(_SHRINK_CACHE) >= _MAX_SHRINK_CACHE:
                _SHRINK_CACHE.pop(next(iter(_SHRINK_CACHE)))
            _SHRINK_CACHE[ckey] = res
        return res
    raise ValueError(f"Image '{name}' cannot be shrunk to {budget} bytes")


def fit_images_in_memory(
    items: Sequence[Tuple[str, bytes]], max_total_bytes: int = MAX_TOTAL_BYTES
) -> List[Attachment]:
    """Return the images as attachments whose total size is within `max_total_bytes`.

    Within the limit every item is returned byte-for-byte. Otherwise already-small items are kept and the oversized ones
    share the remaining budget equally and are re-encoded in memory. Order is preserved.
    """
    total = sum(len(data) for _, data in items)
    if total <= max_total_bytes:
        return [Attachment(name, _mime_for(name), data, False) for name, data in items]

    target = max_total_bytes * _BUDGET_FACTOR
    # Items at or below the equal share of the target stay as they are; iterate because keeping more raises the share.
    keep = [False] * len(items)
    while True:
        kept_total = sum(len(items[i][1]) for i in range(len(items)) if keep[i])
        big = [i for i in range(len(items)) if not keep[i]]
        if not big:
            break
        share = (target - kept_total) / len(big)
        newly = [i for i in big if len(items[i][1]) <= share]
        if not newly:
            break
        for i in newly:
            keep[i] = True

    kept_total = sum(len(items[i][1]) for i in range(len(items)) if keep[i])
    big = [i for i in range(len(items)) if not keep[i]]
    share = int((target - kept_total) / len(big)) if big else 0
    if big and share <= 0:
        raise ValueError(
            f"Reference images cannot fit within {max_total_bytes} bytes: no budget left for "
            f"{', '.join(items[i][0] for i in big)}"
        )

    out: List[Attachment] = []
    for i, (name, data) in enumerate(items):
        if keep[i]:
            out.append(Attachment(name, _mime_for(name), data, False))
        else:
            out.append(_shrink_one(name, data, share))

    final_total = sum(len(a.data) for a in out)
    if final_total > max_total_bytes:
        raise ValueError(f"Reference images still total {final_total} bytes, over the {max_total_bytes} byte limit")
    return out
