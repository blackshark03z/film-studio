"""Regression suite for Dev Package #33 (film-lesson from E8 `SHOT_033/039/048/067/095/099/148` Dirty OTS gates):
1. `studio_face.design_exempt.ots_foreground_character` & `unverified_by_design`:
   - Recognises structured Dirty OTS foreground shoulders (`blocking.tier == 'ots'` + `z_depth == 'fore'` distinct from
     `primary_character_id`, or `foreground_element` naming `"foreground shoulder of <Name>"`) even when `opening_state`
     is `None` and top-level `ots_shoulder_cid` was not stamped.
   - Never exempts non-OTS shots (`Wide Shot`, `Two-Shot`, `Medium Shot`) or ambiguous two-person frames without OTS foreground data.
2. `studio_face.face_identity.build_context` & `film_pipeline.agentic.kf_check.judge_kf`:
   - When the film lead (`CHAR_WANDA`) is the Dirty OTS foreground shoulder and the midground focal character (`CHAR_CRAIG`
     / `CHAR_CHLOE`) is confirmed, `face_identity` switches `lead` to the focal character and marks `CHAR_WANDA`
     `UNVERIFIED_BY_DESIGN` (preventing false `DEFECT_FACE_IDENTITY_DRIFT` rejections on OTS video takes), while `kf_check`
     PASSes the keyframe still cleanly without `KF_CHECK_UNRESOLVED` or `KF_UNVERIFIED_BY_DESIGN`.
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image

from film_pipeline.agentic import kf_check as KFC
from studio_face import design_exempt as DE
from studio_face import face_identity as FI


CHARS = [
    {"id": "CHAR_WANDA", "name": "Wanda", "anchor_image": "CHAR_WANDA.png", "axis_gaze": "looking screen-left"},
    {"id": "CHAR_CRAIG", "name": "Craig", "anchor_image": "CHAR_CRAIG.png", "axis_gaze": "looking screen-right"},
    {"id": "CHAR_CHLOE", "name": "Chloe", "anchor_image": "CHAR_CHLOE.png", "axis_gaze": "looking screen-left"},
]


def test_ots_foreground_character_and_unverified_by_design_from_structured_blocking_and_foreground_text() -> None:
    # Exact shape of E8 SHOT_048_CH02 / SHOT_075_CH03 (opening_state=None, no top-level ots_shoulder_cid):
    e8_ots = {
        "shot_id": "SHOT_048_CH02",
        "framing": "Over-the-Shoulder",
        "characters_present": ["CHAR_CRAIG", "CHAR_WANDA"],
        "primary_character_id": "CHAR_CRAIG",
        "opening_state": None,
        "foreground_element": "soft-focus foreground shoulder of Wanda anchored on screen-right",
        "dialogue": "How's a diabetic kid out here alone?",
        "speaker": "CHAR_CRAIG",
        "blocking": {
            "tier": "ots",
            "in_frame": ["CHAR_CRAIG", "CHAR_WANDA"],
            "z_depth": {"CHAR_CRAIG": "mid", "CHAR_WANDA": "fore"},
        },
    }
    assert DE.ots_foreground_character(e8_ots, CHARS) == "CHAR_WANDA"
    exempt = DE.unverified_by_design(e8_ots, CHARS)
    assert list(exempt) == ["CHAR_WANDA"]

    # Non-OTS Wide Shot with same z_depth never triggers OTS exemption:
    wide_shot = {**e8_ots, "framing": "Wide Shot", "blocking": {"tier": "wide", "z_depth": {"CHAR_CRAIG": "mid", "CHAR_WANDA": "fore"}}}
    assert DE.ots_foreground_character(wide_shot, CHARS) == ""
    assert DE.unverified_by_design(wide_shot, CHARS) == {}


def test_face_identity_and_kf_check_pass_structured_dirty_ots_for_both_speaker_and_listener_modes(tmp_path: Path) -> None:
    anchors = tmp_path / "anchors"
    anchors.mkdir()
    for cid in ("CHAR_WANDA", "CHAR_CRAIG", "CHAR_CHLOE"):
        Image.new("RGB", (64, 64), (100, 100, 100)).save(anchors / f"{cid}.png")

    # 1) Craig speaks in midground while film-lead Wanda is Dirty OTS foreground shoulder:
    shot_craig_speaks = {
        "shot_id": "SHOT_048_CH02",
        "framing": "Over-the-Shoulder",
        "characters_present": ["CHAR_CRAIG", "CHAR_WANDA"],
        "primary_character_id": "CHAR_CRAIG",
        "opening_state": None,
        "foreground_element": "soft-focus foreground shoulder of Wanda anchored on screen-right",
        "dialogue": "Still smells like a runaway to me.",
        "speaker": "CHAR_CRAIG",
        "blocking": {"tier": "ots", "in_frame": ["CHAR_CRAIG", "CHAR_WANDA"], "z_depth": {"CHAR_CRAIG": "mid", "CHAR_WANDA": "fore"}},
    }
    ctx = FI.build_context(shot_craig_speaks, CHARS, anchors, lead="CHAR_WANDA")
    assert ctx["lead"] == "CHAR_CRAIG"
    assert "CHAR_WANDA" in ctx["unverified_by_design"]

    faces_craig_only = [{"cx": 0.35, "hr": 0.18, "score": 0.92, "cos": {"CHAR_CRAIG": 0.74, "CHAR_WANDA": 0.19}}]
    kf_rep = KFC.judge_kf(shot_craig_speaks, CHARS, faces_craig_only, lead="CHAR_WANDA")
    assert kf_rep["verdict"] == "PASS", kf_rep

    # 2) Wanda speaks from Dirty OTS foreground shoulder while Chloe is focal listener (SHOT_033_CH02 / SHOT_099_CH04):
    shot_wanda_ots_speaks = {
        "shot_id": "SHOT_099_CH04",
        "framing": "Over-the-Shoulder",
        "characters_present": ["CHAR_CHLOE", "CHAR_WANDA"],
        "primary_character_id": "CHAR_CHLOE",
        "opening_state": None,
        "foreground_element": "soft-focus foreground shoulder of Wanda anchored on screen-left",
        "dialogue": "Eat slow, honey, you are safe in here.",
        "speaker": "CHAR_WANDA",
        "blocking": {"tier": "ots", "in_frame": ["CHAR_CHLOE", "CHAR_WANDA"], "z_depth": {"CHAR_CHLOE": "mid", "CHAR_WANDA": "fore"}},
    }
    faces_chloe_only = [{"cx": 0.65, "hr": 0.19, "score": 0.94, "cos": {"CHAR_CHLOE": 0.78, "CHAR_WANDA": 0.15}}]
    kf_rep_listener = KFC.judge_kf(shot_wanda_ots_speaks, CHARS, faces_chloe_only, lead="CHAR_WANDA")
    assert kf_rep_listener["verdict"] == "PASS", kf_rep_listener
