"""kf_text (blank_sign_v1): the advisory lettering-row item of the keyframe check."""
from __future__ import annotations

import pytest

from film_pipeline.agentic import kf_check as KC
from studio_face import kf_text as KT

cv2 = pytest.importorskip("cv2")
np = pytest.importorskip("numpy")

SHOT = {"shot_id": "S1", "framing": "Wide", "location": "LOC_A"}


def _sign(tmp_path, letters, name="sign.png"):
    img = np.full((720, 1280, 3), 120, np.uint8)
    for i in range(letters):
        x = 100 + i * 90
        cv2.putText(img, "EAKZSMHNBW"[i % 10], (x, 160), cv2.FONT_HERSHEY_SIMPLEX, 3.0, (240, 240, 240), 10)
    path = tmp_path / name
    cv2.imwrite(str(path), img)
    return path


def test_enabled_only_for_json_true():
    assert KT.enabled({"world_rules": {"blank_sign_v1": True}})
    for bad in ("true", 1, None, False):
        assert not KT.enabled({"world_rules": {"blank_sign_v1": bad}})
    assert not KT.enabled({}) and not KT.enabled(None)


def test_row_item_is_advisory_and_never_fails():
    assert KT.row_item(None) is None
    assert KT.row_item(3)["status"] == "PASS"
    review = KT.row_item(KT.ROW_REVIEW)
    assert review["status"] == "REVIEW" and review["reasons"] == [KT.CODE]


def test_letter_row_counts_a_lettering_row_and_a_blank_wall_is_zero(tmp_path):
    assert KT.letter_row(_sign(tmp_path, 8)) >= KT.ROW_REVIEW
    blank = tmp_path / "blank.png"
    cv2.imwrite(str(blank), np.full((720, 1280, 3), 120, np.uint8))
    assert KT.letter_row(blank) == 0
    assert KT.letter_row(tmp_path / "missing.png") is None


def test_apply_never_changes_the_verdict_or_lifts_a_not_run(tmp_path):
    sign = _sign(tmp_path, 8)
    base = {"verdict": "NOT_RUN", "reasons": [], "items": {}}
    out = KT.apply(SHOT, sign, base, True)
    assert out["verdict"] == "NOT_RUN" and out["reasons"] == []
    assert out["items"]["blank_sign"]["status"] == "REVIEW"
    assert KT.apply(SHOT, sign, base, False) is base                       # the prompt carried no clause: not judged
    assert KT.apply({**SHOT, "insert_text": "OPEN"}, sign, base, True) is base   # a story text may be read
    passed = {"verdict": "PASS", "reasons": [], "items": {}}
    assert KT.apply(SHOT, sign, passed, True)["verdict"] == "PASS"


def test_summary_lists_the_review_shots_only():
    results = [{"shot_id": "S1", "items": {"blank_sign": {"status": "REVIEW"}}},
               {"shot_id": "S2", "items": {"blank_sign": {"status": "PASS"}}},
               {"shot_id": "S3", "items": {}}]
    assert KT.summary(results)["review"] == ["S1"]
    assert KC.correction_for({"reasons": [], "items": {}}, []) == ""        # an advisory item adds no correction
