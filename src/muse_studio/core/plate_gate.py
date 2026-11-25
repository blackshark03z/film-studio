"""Cheap image gates for location coverage plates (blocking_v1).

Three tools, all pure numpy/PIL, no model calls:

* ``mirror_check(master, reverse)`` -- rejects a "reverse" plate that is only
  a horizontal flip of the master (the agy farmer defect: the generator was
  asked for the 180-degree view and drew the master mirrored).
* ``make_side_plate(master, side, out)`` -- deterministic side crop of the
  master, the background plate for a tight single shot from the master's side
  of the axis (see docs/muse/BLOCKING_COVERAGE_DESIGN.md).
* ``kf_plate_check(kf, own, other)`` -- advisory: is a keyframe closer to the
  plate it was given than to the alternative plate?  Abstains when the margin
  is small (tight shots show little background).

Metric (both gates): structure correlation.  Each image is converted to
grayscale, blurred, reduced to 64x36 and z-scored; the score is the Pearson
correlation, maximised over a small set of crops (scale 1.0/0.9/0.8, 3x3
anchors) taken from either image, so a regenerated plate that is reframed a
little still lines up.  Colour is ignored on purpose: a regenerated mirror
keeps the layout but drifts in grade.  Thresholds are calibrated in
``tools/calibrate_plate_gates.py`` and reported in the design note.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageFilter

GRID = (64, 36)
_SCALES = (1.0, 0.9, 0.8)
_ANCHORS = (0.0, 0.5, 1.0)

# Calibrated (see design note, "Calibration"): reject when the reverse matches
# the flipped master at least this well AND clearly better than the unflipped
# master.
MIRROR_MIN = 0.60
MIRROR_MARGIN = 0.15

# KF-to-plate: verdict only when own and other differ by at least this much.
KF_MARGIN = 0.05

_CACHE: dict[tuple[str, float, str], Any] = {}


def _load(img: Any) -> Image.Image:
    if isinstance(img, Image.Image):
        return img.convert("L")
    return Image.open(img).convert("L")


def _vec(im: Image.Image) -> np.ndarray:
    small = im.filter(ImageFilter.GaussianBlur(radius=max(1, im.width // 256))).resize(GRID, Image.BILINEAR)
    a = np.asarray(small, dtype=np.float64).ravel()
    sd = a.std()
    return (a - a.mean()) / (sd if sd > 1e-6 else 1.0)


def _crops(im: Image.Image) -> list[np.ndarray]:
    out = []
    w, h = im.size
    for s in _SCALES:
        cw, ch = int(round(w * s)), int(round(h * s))
        anchors = (0.5,) if s == 1.0 else _ANCHORS
        for ax in anchors:
            for ay in anchors:
                x0 = int(round((w - cw) * ax))
                y0 = int(round((h - ch) * ay))
                out.append(_vec(im.crop((x0, y0, x0 + cw, y0 + ch))))
    return out


def _crops_cached(img: Any, tag: str) -> list[np.ndarray]:
    if isinstance(img, (str, os.PathLike)):
        p = str(img)
        key = (p, os.path.getmtime(p), tag)
        hit = _CACHE.get(key)
        if hit is not None:
            return hit
    im = _load(img)
    if tag == "flip":
        im = im.transpose(Image.FLIP_LEFT_RIGHT)
    res = _crops(im)
    if isinstance(img, (str, os.PathLike)):
        _CACHE[key] = res
    return res


def similarity(a: Any, b: Any, *, flip_b: bool = False) -> float:
    """Best structure correlation of ``a`` vs ``b`` over small reframings."""
    ca = _crops_cached(a, "plain")
    cb = _crops_cached(b, "flip" if flip_b else "plain")
    full_a, full_b = ca[0], cb[0]
    n = full_a.size
    best = -1.0
    for v in cb:
        best = max(best, float(full_a @ v) / n)
    for v in ca:
        best = max(best, float(v @ full_b) / n)
    return best


def mirror_check(master: Any, reverse: Any) -> dict[str, Any]:
    """``ok`` is False when ``reverse`` is a horizontal mirror of ``master``.

    A near-symmetric set cannot be told from its mirror (flip ~ same); such a
    reverse passes -- the margin rule keeps it from false rejects.
    """
    flip = similarity(reverse, master, flip_b=True)
    same = similarity(reverse, master)
    mirror = flip >= MIRROR_MIN and (flip - same) >= MIRROR_MARGIN
    return {"ok": not mirror, "flip": round(flip, 3), "same": round(same, 3),
            "reason": "mirror_of_master" if mirror else ""}


def kf_plate_check(kf: Any, own_plate: Any, other_plate: Any, *, margin: float = KF_MARGIN) -> dict[str, Any]:
    """Advisory: ``match`` / ``mismatch`` / ``unsure`` for a keyframe vs its plate."""
    own = similarity(kf, own_plate)
    other = similarity(kf, other_plate)
    d = own - other
    verdict = "unsure" if abs(d) < margin else ("match" if d > 0 else "mismatch")
    return {"verdict": verdict, "own": round(own, 3), "other": round(other, 3), "delta": round(d, 3)}


SIDE_FRAC = 0.6


def _side_crop(src: Image.Image, side: str, frac: float) -> Image.Image:
    if side not in ("left", "right"):
        raise ValueError(f"side must be left/right, got {side!r}")
    src = src.convert("RGB")
    w, h = src.size
    cw = int(round(w * frac))
    ch = int(round(cw * h / w))
    y0 = (h - ch) // 2
    x0 = 0 if side == "left" else w - cw
    return src.crop((x0, y0, x0 + cw, y0 + ch)).resize((w, h), Image.LANCZOS)


def make_side_plate(master: str | Path, side: str, out: str | Path, *, frac: float = SIDE_FRAC) -> Path:
    """Crop the ``side`` ("left"/"right") ``frac`` of the master width and
    rescale to the master size (16:9 kept by cropping height to match). CLI helper: replaces ``out``."""
    crop = _side_crop(Image.open(master), side, frac)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(f"{out.stem}.{os.getpid()}.tmp.png")
    crop.save(tmp)
    os.replace(tmp, out)
    return out


def side_plate_path(setups_dir: Path, loc: str, side: str, master_sha8: str) -> Path:
    """Content-addressed: the name carries the master's hash, so a given file only ever holds one crop."""
    return Path(setups_dir) / f"{loc}__side_{side}_{master_sha8}_plate.png"


def _publish_once(tmp: Path, target: Path) -> None:
    """Move ``tmp`` to ``target`` only if ``target`` does not exist yet; never overwrite (hard link is atomic and
    fails on an existing name; os.rename on Windows also refuses an existing name)."""
    try:
        os.link(tmp, target)
    except FileExistsError:
        pass
    except OSError:
        if os.name == "nt":
            try:
                os.rename(tmp, target)
                return
            except FileExistsError:
                pass
        elif not target.exists():
            raise
    finally:
        if tmp.exists():
            tmp.unlink()


def ensure_side_plate(setups_dir: Path, loc: str, side: str) -> Path | None:
    """The side plate of the CURRENT master, made once (write-once: never rewritten in place, so a file already
    referenced by a take never changes bytes under lane intake). A new master gives a new file name.

    The hash and the crop come from ONE read of the master, and the publish never replaces an existing file, so a
    master swapped mid-call or a concurrent compile cannot put other pixels under a hash-named file."""
    master = Path(setups_dir) / f"{loc}__master_plate.png"
    if not master.is_file():
        return None
    data = master.read_bytes()
    p = side_plate_path(setups_dir, loc, side, hashlib.sha256(data).hexdigest()[:8])
    if not p.is_file():
        import io

        crop = _side_crop(Image.open(io.BytesIO(data)), side, SIDE_FRAC)
        tmp = p.with_name(f"{p.stem}.{os.getpid()}.tmp.png")
        crop.save(tmp)
        _publish_once(tmp, p)
    return p


def _main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Plate gates (read-only unless 'side').")
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("mirror")
    m.add_argument("master")
    m.add_argument("reverse")
    k = sub.add_parser("kf")
    k.add_argument("kf")
    k.add_argument("own")
    k.add_argument("other")
    s = sub.add_parser("side")
    s.add_argument("master")
    s.add_argument("side", choices=["left", "right"])
    s.add_argument("out")
    a = ap.parse_args(argv)
    if a.cmd == "mirror":
        print(json.dumps(mirror_check(a.master, a.reverse)))
    elif a.cmd == "kf":
        print(json.dumps(kf_plate_check(a.kf, a.own, a.other)))
    else:
        print(make_side_plate(a.master, a.side, a.out))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
