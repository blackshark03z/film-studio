"""kf_insert (insert_still_v1): an insert still that is the location's wide plate FAILs the keyframe check."""
from __future__ import annotations

import pytest

from film_pipeline.agentic import kf_check as KC
from studio_face import kf_insert as KI

cv2 = pytest.importorskip("cv2")
np = pytest.importorskip("numpy")

INSERT = {"shot_id": "S2", "framing": "Insert", "location": "LOC_A", "characters_present": []}
MEDIUM = {"shot_id": "S3", "framing": "Medium Shot", "location": "LOC_A", "characters_present": []}


def _scene(seed: int) -> "np.ndarray":
    rng = np.random.default_rng(seed)
    img = np.full((720, 1280, 3), 90, np.uint8)
    for _ in range(140):
        x, y = int(rng.integers(0, 1200)), int(rng.integers(0, 640))
        w, h = int(rng.integers(20, 90)), int(rng.integers(20, 90))
        cv2.rectangle(img, (x, y), (x + w, y + h), tuple(int(v) for v in rng.integers(0, 255, 3)), -1)
    for _ in range(60):
        cv2.circle(img, (int(rng.integers(0, 1280)), int(rng.integers(0, 720))), int(rng.integers(8, 40)),
                   tuple(int(v) for v in rng.integers(0, 255, 3)), 3)
    return img


def test_enabled_only_for_json_true():
    assert KI.enabled({"world_rules": {"insert_still_v1": True}})
    for bad in ("true", 1, "yes", None, False):
        assert not KI.enabled({"world_rules": {"insert_still_v1": bad}})
    assert not KI.enabled({}) and not KI.enabled(None)


def test_plate_item_is_pure_and_only_for_detail_shots():
    assert KI.plate_item(INSERT, 464)["status"] == "FAIL"
    assert KI.plate_item(INSERT, 464)["reasons"] == ["INSERT_DRAWN_AS_WIDE"]
    assert KI.plate_item(INSERT, 59)["status"] == "PASS"          # the half-wide KF_S004 of the s3 project
    assert KI.plate_item(INSERT, 13)["status"] == "PASS"          # a real insert (farmer25 KF_S603)
    assert KI.plate_item(INSERT, None) is None                    # not measured: never a verdict
    assert KI.plate_item(MEDIUM, 464) is None                     # a medium shot may show the whole set


def test_apply_fails_a_plate_copy_and_never_lifts_a_pass(tmp_path):
    setups = tmp_path / "assets" / "setups"
    setups.mkdir(parents=True)
    plate = _scene(1)
    cv2.imwrite(str(setups / "LOC_A__master_plate.png"), plate)
    cv2.imwrite(str(setups / "LOC_A__detail_plate.png"), _scene(3))   # a close plate is never a reason to fail
    plates = KI.plates_for(setups, "LOC_A")
    assert [p.name for p in plates] == ["LOC_A__master_plate.png"]

    wide = tmp_path / "wide.png"
    cv2.imwrite(str(wide), cv2.GaussianBlur(plate, (3, 3), 0))          # the wide redrawn: same layout
    insert = tmp_path / "insert.png"
    cv2.imwrite(str(insert), _scene(2))                                  # a different frame
    base = {"verdict": "PASS", "reasons": [], "items": {"count": {"status": "PASS", "reasons": []}}}

    bad = KI.apply(INSERT, wide, plates, base)
    assert bad["verdict"] == "FAIL" and bad["reasons"] == ["INSERT_DRAWN_AS_WIDE"]
    assert bad["items"]["insert_size"]["inliers"] >= KI.PLATE_INLIERS_FAIL
    ok = KI.apply(INSERT, insert, plates, base)
    assert ok["verdict"] == "PASS" and ok["items"]["insert_size"]["status"] == "PASS"
    notrun = KI.apply(INSERT, insert, plates, {"verdict": "NOT_RUN", "reasons": [], "items": {}})
    assert notrun["verdict"] == "NOT_RUN"                                # a passing size item never lifts a NOT_RUN
    assert KI.apply(MEDIUM, wide, plates, base) is base                  # not an insert: untouched
    assert KI.apply(INSERT, wide, [], base)["verdict"] == "PASS"         # no plate: not judged


def test_correction_text_follows_the_reason():
    res = {"verdict": "FAIL", "reasons": ["INSERT_DRAWN_AS_WIDE"],
           "items": {"insert_size": {"status": "FAIL", "reasons": ["INSERT_DRAWN_AS_WIDE"]}}}
    text = KC.correction_for(res, [])
    assert text.startswith("Correction: ") and "fills most of the frame" in text
    assert KC.correction_for({"reasons": [], "items": {}}, []) == ""
