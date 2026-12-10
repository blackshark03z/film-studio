"""Insert keyframe gate (``world_rules.insert_still_v1``, JSON ``true`` only, default OFF).

farmer25_s3 D22: KF_S002 (an authored ``Insert`` of the county letter, no character) was drawn as the porch wide and
passed the keyframe check, because a frame with no person has nothing the face checks can measure. The composer
(``keyframe_composer``) now draws such a still on the insert path; this module is the matching check. It judges one
cheap, model-free fact of the drawn still: how much of the location's own wide plate it still contains.

* ``INSERT_DRAWN_AS_WIDE`` - SIFT features of the still are matched against every wide plate of the shot's location
  (master / side / reverse; the ``detail`` plate is a legitimate close and is never used) and a RANSAC homography is
  fitted; ``>= PLATE_INLIERS_FAIL`` inliers means the still is that wide (or a copy of it) and not a close view of the
  subject. Calibration (farmer25_s3 porch plate, 640 px thumbnails, 800 features): the D22 KF_S002 wide 464 inliers of 472
  matches, the half-wide KF_S004 59, a real top-down insert (farmer25 KF_S603) against every plate of its project 0-13.
  The threshold sits where the gap is: a miss costs one video send, a false trip costs one still redraw.

Neutral module (no ``film_pipeline`` / ``muse_studio`` imports); cv2 / numpy are imported lazily and an unreadable
image or a missing plate is simply not judged (never a PASS that lifts a NOT_RUN).
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

from studio_face import kf_drift

FLAG = "insert_still_v1"
CODE = "INSERT_DRAWN_AS_WIDE"
PLATE_INLIERS_FAIL = 120     # RANSAC inliers vs a wide plate of the same location (wide 464, half-wide 59, insert <= 13)
_THUMB = (640, 360)
_FEATURES = 800


def enabled(bible: Any) -> bool:
    """``world_rules.insert_still_v1`` is JSON ``true`` (anything else, including a truthy string, is OFF)."""
    rules = bible.get("world_rules") if isinstance(bible, Mapping) else None
    return isinstance(rules, Mapping) and rules.get(FLAG) is True


def params() -> Dict[str, Any]:
    return {"insert_still_v1": True, "plate_inliers_fail": PLATE_INLIERS_FAIL}


def plates_for(setups_dir: Path, loc_id: Any) -> List[Path]:
    """Every wide plate drawn for ``loc_id`` (the detail plate is a close and excluded)."""
    if not loc_id:
        return []
    return sorted(p for p in Path(setups_dir).glob(f"{loc_id}__*_plate.png") if "__detail_" not in p.name)


def plate_inliers(image: Path, plates: Sequence[Path]) -> Optional[int]:
    """Best RANSAC inlier count of ``image`` against ``plates``; None when nothing could be measured."""
    try:
        import cv2
        import numpy as np
    except ImportError:
        return None
    img = cv2.imread(str(image), cv2.IMREAD_GRAYSCALE)
    if img is None or not plates:
        return None
    sift = cv2.SIFT_create(_FEATURES)
    ka, da = sift.detectAndCompute(cv2.resize(img, _THUMB), None)
    if da is None or len(ka) < 4:
        return 0
    best: Optional[int] = None
    for plate in plates:
        pim = cv2.imread(str(plate), cv2.IMREAD_GRAYSCALE)
        if pim is None:
            continue
        kb, db = sift.detectAndCompute(cv2.resize(pim, _THUMB), None)
        got = 0
        if db is not None and len(kb) >= 4:
            good = [m[0] for m in cv2.BFMatcher().knnMatch(da, db, k=2)
                    if len(m) == 2 and m[0].distance < 0.75 * m[1].distance]
            if len(good) >= 4:
                _, mask = cv2.findHomography(np.float32([ka[m.queryIdx].pt for m in good]),
                                             np.float32([kb[m.trainIdx].pt for m in good]), cv2.RANSAC, 4.0)
                got = int(mask.sum()) if mask is not None else 0
        best = got if best is None else max(best, got)
    return best


def plate_item(shot: Mapping[str, Any], inliers: Optional[int]) -> Optional[Dict[str, Any]]:
    """The keyframe item for an insert / detail shot, or None (not a detail shot, or not measured)."""
    rc = shot.get("resolved_camera_craft") if isinstance(shot.get("resolved_camera_craft"), Mapping) else None
    if isinstance(rc, Mapping) and str(rc.get("shot_class") or "").strip() == "environment":
        return None  # v3 environment wide/slider shots intentionally preserve the location's wide geometry
    if inliers is None or not kf_drift.is_detail_shot(shot):
        return None
    if inliers >= PLATE_INLIERS_FAIL:
        return {"status": "FAIL", "reasons": [CODE], "inliers": inliers, "limit": PLATE_INLIERS_FAIL,
                "detail": f"the still matches the location's wide plate ({inliers} inliers): drawn as the wide, not an insert"}
    return {"status": "PASS", "reasons": [], "inliers": inliers, "limit": PLATE_INLIERS_FAIL}


def apply(shot: Mapping[str, Any], image: Path, plates: Sequence[Path], result: Dict[str, Any]) -> Dict[str, Any]:
    """``result`` of ``judge_kf`` plus the ``insert_size`` item. A FAIL turns the verdict into FAIL and adds its reason; a
    PASS or an unmeasured item never changes the verdict (it cannot lift a NOT_RUN to PASS)."""
    if not kf_drift.is_detail_shot(shot):
        return result
    item = plate_item(shot, plate_inliers(image, plates))
    if item is None:
        return result
    out = {**result, "items": {**(result.get("items") or {}), "insert_size": item}}
    if item["status"] == "FAIL":
        out["reasons"] = list(result.get("reasons") or []) + [r for r in item["reasons"] if r not in (result.get("reasons") or [])]
        out["verdict"] = "FAIL"
    return out


def correction_text(result: Mapping[str, Any]) -> List[str]:
    item = (result.get("items") or {}).get("insert_size") or {}
    if CODE in (item.get("reasons") or []):
        return ["Extreme close-up insert: the subject fills most of the frame. Do not show the wider set: no building, "
                "bench, steps, horizon or sky; only the object and the surface it rests on."]
    return []
