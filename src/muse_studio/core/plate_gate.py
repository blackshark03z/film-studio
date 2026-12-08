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
import threading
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

_CACHE_LOCK = threading.Lock()
_MAX_PLATE_CACHE = 256
_CACHE: dict[tuple[str, int, int, str], np.ndarray] = {}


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


def _crops_cached(img: Any, tag: str) -> np.ndarray:
    key: tuple[str, int, int, str] | None = None
    if isinstance(img, (str, os.PathLike)):
        p = Path(img)
        try:
            st = p.stat()
            key = (os.path.normcase(str(p.resolve())), int(st.st_mtime_ns), int(st.st_size), tag)
        except OSError:
            key = None
        if key is not None:
            with _CACHE_LOCK:
                hit = _CACHE.get(key)
                if hit is not None:
                    return hit
    im = _load(img)
    if tag == "flip":
        im = im.transpose(Image.FLIP_LEFT_RIGHT)
    res_mat = np.asarray(_crops(im), dtype=np.float64)
    if key is not None:
        with _CACHE_LOCK:
            if len(_CACHE) >= _MAX_PLATE_CACHE:
                _CACHE.pop(next(iter(_CACHE)))
            _CACHE[key] = res_mat
    return res_mat


def similarity(a: Any, b: Any, *, flip_b: bool = False) -> float:
    """Best structure correlation of ``a`` vs ``b`` over small reframings (vectorized BLAS matrix dot)."""
    ca = _crops_cached(a, "plain")
    cb = _crops_cached(b, "flip" if flip_b else "plain")
    full_a, full_b = ca[0], cb[0]
    n = float(full_a.size)
    best_ab = float(np.max(cb @ full_a)) / n
    best_ba = float(np.max(ca @ full_b)) / n
    return max(best_ab, best_ba)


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


# v2 size-aware calibration (tools/calibrate_plate_gates.py, blocking_calib_r3): on singles the person fills the frame
# and the plate is mostly hidden or out of focus, so the whole-frame similarity loses its signal. Medium sizes (MS, OTS,
# two-shots; also the side-crop singles drawn at medium) need a wider margin: the 2 farmer25 MS false mismatches sit at
# -0.062/-0.094, the agy MS true mismatches at -0.129..-0.17. Close sizes (MCU and tighter, inserts) cannot be told
# apart at any margin (false mismatches reach -0.50, true ones start at -0.12), so the check abstains there.
KF_MARGIN_MEDIUM = 0.11
KF_MEDIUM_FROM_STEP = 2.5   # blocking.SIZE_LADDER step: MS=3, two-shot=3, OTS=3.5
KF_TIGHT_FROM_STEP = 4.0    # MCU and tighter


def kf_size_class(framing: str | None) -> str:
    """"wide" / "medium" / "tight" for the KF check; unknown framing (None/"") = "wide" (the v1 margin)."""
    if not framing:
        return "wide"
    if "insert" in str(framing).lower():
        return "tight"
    from muse_studio.core.blocking import planned_step

    step = planned_step(framing)
    if step is None:
        return "wide"
    if step >= KF_TIGHT_FROM_STEP:
        return "tight"
    return "medium" if step >= KF_MEDIUM_FROM_STEP else "wide"


def kf_plate_check(kf: Any, own_plate: Any, other_plate: Any, *, margin: float | None = None,
                   framing: str | None = None) -> dict[str, Any]:
    """Advisory: ``match`` / ``mismatch`` / ``unsure`` for a keyframe vs its plate. ``framing`` (the shot's) picks the
    calibrated margin; without it (and without ``margin``) the v1 margin applies unchanged. A close single is
    ``unsure`` with ``reason: "close_frame"`` (no reliable signal)."""
    own = similarity(kf, own_plate)
    other = similarity(kf, other_plate)
    d = own - other
    size = kf_size_class(framing)
    out = {"own": round(own, 3), "other": round(other, 3), "delta": round(d, 3)}
    if framing is not None:
        out["size"] = size
    if margin is None and size == "tight":
        return {"verdict": "unsure", **out, "reason": "close_frame"}
    if margin is None:
        margin = KF_MARGIN_MEDIUM if size == "medium" else KF_MARGIN
    verdict = "unsure" if abs(d) < margin else ("match" if d > 0 else "mismatch")
    return {"verdict": verdict, **out}


SIDE_FRAC = 0.6
BANK_CROP_FRAC = 0.50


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


def bank_side_plate_path(setups_dir: Path, loc: str, side: str, master_sha8: str, *, frac: float = BANK_CROP_FRAC) -> Path:
    """Content-addressed non-overlapping bank crop (`0%..50%` left / `50%..100%` right) of the empty location master plate."""
    pct = int(round(frac * 100))
    return Path(setups_dir) / f"{loc}__side_{side}_b{pct}_{master_sha8}_plate.png"


def ensure_bank_side_plate(setups_dir: Path, loc: str, side: str, *, frac: float = BANK_CROP_FRAC) -> Path | None:
    """Write-once `0.50` half-room crop of `<LOC>__master_plate.png` with zero center-zone furniture overlap."""
    master = Path(setups_dir) / f"{loc}__master_plate.png"
    if not master.is_file() or master.stat().st_size < PLATE_MIN_BYTES:
        return None
    data = master.read_bytes()
    p = bank_side_plate_path(setups_dir, loc, side, hashlib.sha256(data).hexdigest()[:8], frac=frac)
    if not p.is_file():
        import io

        p.parent.mkdir(parents=True, exist_ok=True)
        crop = _side_crop(Image.open(io.BytesIO(data)), side, frac)
        tmp = p.with_name(f"{p.stem}.{os.getpid()}.tmp.png")
        crop.save(tmp)
        _publish_once(tmp, p)
    return p


def scene_master_crop_path(setups_dir: Path, scene_id: str, side: str, kf_sha8: str, *, frac: float = BANK_CROP_FRAC) -> Path:
    """Content-addressed half-scene crop derived from a verified populated Scene Establishing Master Keyframe."""
    import re

    sc_slug = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(scene_id or "S00")).strip("_") or "S00"
    pct = int(round(frac * 100))
    return Path(setups_dir) / f"{sc_slug}__master_anchor_{side}_b{pct}_{kf_sha8}_plate.png"


def ensure_scene_master_crop(
    setups_dir: Path,
    master_kf_path: str | Path,
    scene_id: str,
    side: str,
    *,
    frac: float = BANK_CROP_FRAC,
) -> Path | None:
    """Write-once `0.50` half-scene crop of a populated Scene Master Keyframe to anchor child-coverage floor marks and wardrobe state."""
    src_path = Path(master_kf_path)
    if not src_path.is_file() or src_path.stat().st_size < PLATE_MIN_BYTES:
        return None
    data = src_path.read_bytes()
    p = scene_master_crop_path(setups_dir, scene_id, side, hashlib.sha256(data).hexdigest()[:8], frac=frac)
    if not p.is_file():
        import io

        p.parent.mkdir(parents=True, exist_ok=True)
        crop = _side_crop(Image.open(io.BytesIO(data)), side, frac)
        tmp = p.with_name(f"{p.stem}.{os.getpid()}.tmp.png")
        crop.save(tmp)
        _publish_once(tmp, p)
    return p


PLATE_MIN_BYTES = 5 * 1024   # BatchPackager.MIN_IMAGE_BYTES: below this a plate file is a stub, not an image
REVERSE_PLATE_MISSING = "BLOCKING_REVERSE_PLATE_MISSING"


def reverse_plate(setups_dir: Path, loc: str) -> dict[str, Any]:
    """The location's reverse-angle plate (``<LOC>__reverse_plate.png``, the set seen from 180 degrees, where the
    master camera stood) if it is usable: present, a real image, and not a mirror of the master.
    ``reason``: "" (ok) / "missing" / "unreadable" / "mirror_of_master"."""
    setups_dir = Path(setups_dir)
    rev = setups_dir / f"{loc}__reverse_plate.png"
    master = setups_dir / f"{loc}__master_plate.png"
    if not rev.is_file() or rev.stat().st_size < PLATE_MIN_BYTES:
        return {"path": None, "ok": False, "reason": "missing"}
    try:
        with Image.open(rev) as im:
            im.load()
    except Exception:  # noqa: BLE001 - a corrupt file must not stop planning
        return {"path": None, "ok": False, "reason": "unreadable"}
    if master.is_file():
        try:
            res = mirror_check(master, rev)
        except Exception:  # noqa: BLE001 - a bad file must not stop planning
            return {"path": None, "ok": False, "reason": "unreadable"}
        if not res["ok"]:
            return {"path": None, "ok": False, "reason": res["reason"], "flip": res["flip"], "same": res["same"]}
    return {"path": rev, "ok": True, "reason": ""}


def blocking_plate(setups_dir: Path, loc: str | None, plate: str | None, *, fallback: str | None = None
                   ) -> tuple[Path | None, dict[str, Any] | None]:
    """(plate file, warning) for a shot's ``blocking.plate``: side_left/side_right = the write-once side crop,
    detail = the detail plate, reverse = the reverse plate when usable, else master. A reverse plate that is missing or
    fails the mirror gate gives ``BLOCKING_REVERSE_PLATE_MISSING`` and the ``fallback`` plate (the subject's side crop)
    so the still is still drawn; never a model call."""
    if not loc:
        return None, None
    setups_dir = Path(setups_dir)
    warning = None
    if plate == "reverse":
        rev = reverse_plate(setups_dir, loc)
        if rev["ok"]:
            return rev["path"], None
        warning = {"code": REVERSE_PLATE_MISSING, "location": loc, "reason": rev["reason"],
                   "fallback": fallback or "master"}
        plate = fallback if fallback != "reverse" else None
    if plate in ("side_left", "side_right"):
        got = ensure_side_plate(setups_dir, loc, plate.split("_", 1)[1])
        if got is not None:
            return got, warning
    if plate == "detail":
        det = setups_dir / f"{loc}__detail_plate.png"
        if det.is_file():
            return det, warning
    master = setups_dir / f"{loc}__master_plate.png"
    return (master if master.is_file() else None), warning


def reverse_plate_warnings(manifest: dict[str, Any], setups_dir: Path) -> list[dict[str, Any]]:
    """``BLOCKING_REVERSE_PLATE_MISSING`` per shot whose blocking asks for a reverse plate the location lacks (or whose
    reverse plate is a mirror of the master). Read-only: never draws, crops or deletes."""
    out: list[dict[str, Any]] = []
    status: dict[str, dict[str, Any]] = {}
    for shot in manifest.get("shots") or []:
        blk = shot.get("blocking") if isinstance(shot.get("blocking"), dict) else None
        loc = shot.get("location")
        if not blk or blk.get("plate") != "reverse" or not loc:
            continue
        if loc not in status:
            status[loc] = reverse_plate(Path(setups_dir), loc)
        if not status[loc]["ok"]:
            out.append({"code": REVERSE_PLATE_MISSING, "shot_id": shot.get("shot_id"), "location": loc,
                        "reason": status[loc]["reason"], "fallback": blk.get("fallback_plate") or "master"})
    return out


REVERSE_STILL_STALE = "BLOCKING_REVERSE_STILL_STALE"
REVERSE_FALLBACK_RECORD = "reverse_fallback_stills.json"


def _read_record(kf_dir: Path) -> dict[str, Any]:
    try:
        doc = json.loads((Path(kf_dir) / REVERSE_FALLBACK_RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def note_reverse_fallback(kf_dir: Path, kf_key: str, shot_id: Any, warning: dict[str, Any] | None, *,
                          bound_by_shot_id: bool = False) -> None:
    """Provenance of reverse stills. The ``keyframe_key`` of a reverse single is the same whether its still is drawn
    on the reverse plate or on the fallback side crop, so a fallback still would later pass as a reverse one. Planning
    on the fallback records the key (``key_still: "fallback"``). Planning on the real reverse plate clears it, unless
    the shot still binds an older still by shot id (that binding wins in the compiler): then the entry stays with
    ``key_still: "reverse"`` (the key's own still is the reverse one) until the binding is gone. Written on change."""
    rec = _read_record(kf_dir)
    if warning is not None:
        entry = {"shot_id": shot_id, "fallback": warning.get("fallback"), "reason": warning.get("reason"),
                 "key_still": "fallback"}
    elif kf_key in rec and bound_by_shot_id:
        entry = {**rec[kf_key], "key_still": "reverse"} if isinstance(rec[kf_key], dict) else None
    else:
        entry = None
    if entry is not None:
        if rec.get(kf_key) == entry:
            return
        rec[kf_key] = entry
    elif kf_key in rec:
        del rec[kf_key]
    else:
        return
    path = Path(kf_dir) / REVERSE_FALLBACK_RECORD
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(rec, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def reverse_still_stale(kf_dir: Path, setups_dir: Path, shot: dict[str, Any], still: str, *,
                        bound_by: str = "key") -> dict[str, Any] | None:
    """``BLOCKING_REVERSE_STILL_STALE`` when a reverse single's existing still was drawn on the fallback plate (see
    ``note_reverse_fallback``) and the location now has a usable reverse plate: the still is kept (never overwritten
    or deleted) but no longer matches the shot; move it aside / unbind it and replan. ``bound_by``: "key" = the
    ``keyframe_key`` still (stale only while ``key_still`` is "fallback"), "shot_id" = an older still bound by shot
    id (stale while any fallback entry exists). Read-only."""
    blk = shot.get("blocking") if isinstance(shot.get("blocking"), dict) else None
    kf_key, loc = shot.get("keyframe_key"), shot.get("location")
    if not blk or blk.get("plate") != "reverse" or not kf_key or not loc:
        return None
    entry = _read_record(kf_dir).get(kf_key)
    if not isinstance(entry, dict) or (bound_by == "key" and entry.get("key_still", "fallback") != "fallback"):
        return None
    if not reverse_plate(Path(setups_dir), loc)["ok"]:
        return None
    return {"code": REVERSE_STILL_STALE, "shot_id": shot.get("shot_id"), "kf_id": kf_key, "location": loc,
            "still": still, "bound_by": bound_by, "drawn_on": entry.get("fallback")}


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
    k.add_argument("--framing", default=None, help="the shot's framing: picks the size-calibrated margin")
    s = sub.add_parser("side")
    s.add_argument("master")
    s.add_argument("side", choices=["left", "right"])
    s.add_argument("out")
    r = sub.add_parser("reverse", help="is the location's reverse plate usable? (read-only)")
    r.add_argument("setups_dir")
    r.add_argument("loc")
    a = ap.parse_args(argv)
    if a.cmd == "reverse":
        res = reverse_plate(Path(a.setups_dir), a.loc)
        print(json.dumps({**res, "path": str(res["path"]) if res["path"] else None}))
    elif a.cmd == "mirror":
        print(json.dumps(mirror_check(a.master, a.reverse)))
    elif a.cmd == "kf":
        print(json.dumps(kf_plate_check(a.kf, a.own, a.other, framing=a.framing)))
    else:
        print(make_side_plate(a.master, a.side, a.out))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
