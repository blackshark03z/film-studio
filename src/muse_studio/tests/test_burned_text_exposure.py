"""Take QC: burned-in text (lesson L66, DEFECT_BURNED_TEXT) and the low-exposure warning (lesson L68, EXPOSURE_LOW).
Synthetic clips written to tmp_path only: no real film, no provider, no model download."""
import cv2
import numpy as np
from PIL import Image

from muse_studio.core import exposure as X
from muse_studio.core import film_qc_engine as E
from muse_studio.core.keyframe_composer import KeyframeComposer
from muse_studio.core.film_qc_engine import QC_ENGINE_VERSION, FilmQCEngine
from muse_studio.tests.test_v4_qc_engine import _build_textured_canvas, _encode_frames_with_audio


def _caption(frame: np.ndarray, text: str = "Your honor, Msr. Quinna accepted a public challenge", y: int = 664) -> None:
    """The generator's subtitle style: white fill with a dark outline, bottom third."""
    for thick, col in ((7, (10, 10, 10)), (2, (255, 255, 255))):
        cv2.putText(frame, text, (180, y), cv2.FONT_HERSHEY_SIMPLEX, 1.2, col, thick, cv2.LINE_AA)


def _frames(n=96, bg=(58, 42, 28), caption_from=None, caption_to=None, **cap_kw):
    canvas = _build_textured_canvas(width=1440, height=720, bg_bgr=bg, accent_bgr=(95, 145, 205), secondary_bgr=(150, 110, 75))
    out = []
    for i in range(n):
        f = canvas[:, :1280].copy()
        dx = int(round(12 * np.sin(2 * np.pi * i / 16.0)))
        cv2.rectangle(f, (520 + dx, 300 + dx), (700 + dx, 520), (80, 170, 220), -1)   # moving subject: not frozen
        if caption_from is not None and caption_from <= i < caption_to:
            _caption(f, **cap_kw)
        out.append(f)
    return out


def _clip(tmp_path, name, frames):
    p = tmp_path / name
    _encode_frames_with_audio(p, frames, audio_lavfi="sine=frequency=440:sample_rate=48000:duration=4.0", fps=24)
    return p


def test_engine_version_bumped_for_burned_text():
    assert QC_ENGINE_VERSION >= "2026-11-25.4"


# ---- pure detector ------------------------------------------------------------------------------------------------
def test_caption_row_found_in_bottom_third():
    f = _frames(1, caption_from=0, caption_to=1)[0]
    rows = E.detect_caption_rows(f)
    assert len(rows) == 1 and rows[0][3] >= 20 and rows[0][0] > 720 * 2 / 3


def test_no_row_in_plain_or_bright_scenes():
    plain = _frames(1)[0]
    assert E.detect_caption_rows(plain) == []
    # a white shirt / bright wall in the bottom third is one big component, not a row of glyphs
    bright = plain.copy()
    cv2.rectangle(bright, (200, 520), (900, 700), (245, 245, 245), -1)
    assert E.detect_caption_rows(bright) == []
    # caption above the bottom third is not looked at (title cards / signage in the scene)
    high = _frames(1, caption_from=0, caption_to=1, y=300)[0]
    assert E.detect_caption_rows(high) == []


def test_verdict_needs_persistence_in_one_place():
    row = (664.0, 180, 1000, 40)
    assert not E.burned_text_verdict([[row]] + [[]] * 20, 4)["detected"]                       # one sampled frame
    assert E.burned_text_verdict([[row], [], [row], [], [row], [], [row]] + [[]] * 5, 4)["detected"]   # gaps allowed
    moving = [[(640.0 + 30 * i, 180, 1000, 40)] for i in range(8)]                              # drifting band
    assert not E.burned_text_verdict(moving, 4)["detected"]
    v = E.burned_text_verdict([[]] * 3 + [[row]] * 5 + [[]] * 3, 4)
    assert v["detected"] and v["persist_frames"] == 5 and v["first_s"] == 0.75 and v["last_s"] == 1.75


# ---- clip level: the engine analysis and the take verdict -------------------------------------------------------------
def test_motion_pass_reports_burned_text(tmp_path):
    clean = FilmQCEngine.analyze_temporal_motion_and_freeze(_clip(tmp_path, "clean.mp4", _frames()), sample_fps=4)
    assert clean["burned_text"]["detected"] is False
    texted = FilmQCEngine.analyze_temporal_motion_and_freeze(
        _clip(tmp_path, "text.mp4", _frames(caption_from=36, caption_to=84)), sample_fps=4)
    assert texted["burned_text"]["detected"] is True and 1.0 <= texted["burned_text"]["first_s"] <= 2.0


def test_take_with_burned_text_is_rejected(tmp_path):
    res = FilmQCEngine.evaluate_generated_clip(
        _clip(tmp_path, "text.mp4", _frames(caption_from=36, caption_to=84)), {"id": "S910"}, min_duration_s=2.0)
    assert res["verdict"] == "REJECT"
    assert any(d.startswith("DEFECT_BURNED_TEXT") for d in res["defects"])
    ok = FilmQCEngine.evaluate_generated_clip(_clip(tmp_path, "clean.mp4", _frames()), {"id": "S1"}, min_duration_s=2.0)
    assert not any("BURNED_TEXT" in d for d in ok["defects"])


def test_short_flash_of_text_is_not_a_defect(tmp_path):
    """Under one second (3 sampled frames at 4 fps or fewer) is not a caption."""
    res = FilmQCEngine.analyze_temporal_motion_and_freeze(
        _clip(tmp_path, "blip.mp4", _frames(caption_from=36, caption_to=43)), sample_fps=4)
    assert res["burned_text"]["detected"] is False and res["burned_text"]["persist_frames"] >= 1


# ---- exposure --------------------------------------------------------------------------------------------------------
def test_dark_take_gets_exposure_warning_not_a_reject(tmp_path):
    dark = FilmQCEngine.evaluate_generated_clip(
        _clip(tmp_path, "dark.mp4", _frames(bg=(14, 12, 10))), {"id": "S5"}, min_duration_s=2.0)
    m = dark["metrics"]["motion"]["mean_y_limited"]
    assert m is not None and m < 60.0
    assert any(w.startswith("EXPOSURE_LOW") for w in dark["warnings"])
    assert not any("EXPOSURE" in d for d in dark["defects"])          # warning only, never a defect
    lit = FilmQCEngine.evaluate_generated_clip(_clip(tmp_path, "lit.mp4", _frames(bg=(150, 150, 150))), {"id": "S6"}, min_duration_s=2.0)
    assert lit["metrics"]["motion"]["mean_y_limited"] >= 60.0
    assert not any(w.startswith("EXPOSURE_LOW") for w in lit["warnings"])


def test_mean_y_skips_fade_edges(tmp_path):
    """A clip that fades up from black must not read as dark because of its first / last half second."""
    base = _frames(n=96, bg=(150, 150, 150))
    faded = [(f.astype(np.float32) * (min(1.0, i / 12.0, (95 - i) / 12.0))).astype(np.uint8) for i, f in enumerate(base)]
    plain = FilmQCEngine.analyze_temporal_motion_and_freeze(_clip(tmp_path, "a.mp4", base), sample_fps=4)["mean_y_limited"]
    fade = FilmQCEngine.analyze_temporal_motion_and_freeze(_clip(tmp_path, "b.mp4", faded), sample_fps=4)["mean_y_limited"]
    assert abs(plain - fade) < 6.0


def test_off_centre_sign_and_texture_are_not_captions():
    """Diegetic lettering at the side of the frame and glyph-sized texture are not subtitles."""
    side = _frames(1)[0]
    _caption(side, text="OPEN 24 HOURS", y=664)          # x 180..~560: centre far left of the frame middle
    assert E.detect_caption_rows(side) == []
    fence = _frames(1)[0]
    for x in range(40, 1240, 8):                         # 150 tiny white-on-dark ticks in a row: well under the cap
        cv2.rectangle(fence, (x, 650), (x + 2, 668), (255, 255, 255), -1)
        cv2.rectangle(fence, (x + 3, 650), (x + 4, 668), (5, 5, 5), -1)
    assert len(E.detect_caption_rows(fence)) <= 1
    for y in range(490, 710, 14):                        # >400 glyph-sized parts: texture, skipped
        for x in range(10, 1270, 10):
            cv2.rectangle(fence, (x, y), (x + 2, y + 8), (255, 255, 255), -1)
            cv2.rectangle(fence, (x + 3, y), (x + 4, y + 8), (5, 5, 5), -1)
    assert E.detect_caption_rows(fence) == []


# ---- keyframe review: KF_EXPOSURE_LOW (lesson L68 part c) ---------------------------------------------------------------
def _still(tmp_path, name, mean_full, w=1280, h=720):
    """16:9 noise still around `mean_full` (full range) that passes every other keyframe check."""
    rng = np.random.default_rng(7)
    a = np.clip(rng.normal(mean_full, 28, (h, w)), 0, 255).astype(np.uint8)
    p = tmp_path / name
    Image.fromarray(np.stack([a, a, a], axis=-1)).save(p)
    return p


def test_dark_keyframe_warns_but_stays_ok(tmp_path):
    ok, errs, m = KeyframeComposer.verify_keyframe_image(_still(tmp_path, "KF_S1.png", 40))
    assert ok and errs == []                                   # a warning never rejects the still
    assert m["luma_mean_limited"] < X.KF_EXPOSURE_LOW_Y
    (w,) = m["warnings"]
    assert w["code"] == "KF_EXPOSURE_LOW" and w["scope"] == "keyframe" and w["id"] == "KF_S1"
    assert w["threshold"] == X.KF_EXPOSURE_LOW_Y and w["mean_y"] == m["luma_mean_limited"]


def test_lit_keyframe_has_no_warning(tmp_path):
    ok, errs, m = KeyframeComposer.verify_keyframe_image(_still(tmp_path, "KF_S2.png", 110))
    assert ok and errs == [] and "warnings" not in m and m["luma_mean_limited"] > X.KF_EXPOSURE_LOW_Y


def test_kf_threshold_is_the_take_mapping_and_matches_the_take_measure(tmp_path):
    """64 sits just above the still that maps to take Y 60 (calibration: take = 0.94 * kf + 0.12 -> kf 63.7)."""
    assert 0.94 * X.KF_EXPOSURE_LOW_Y + 0.12 >= X.EXPOSURE_LOW_Y - 0.5
    p = _still(tmp_path, "KF_S3.png", 90)
    _ok, _e, m = KeyframeComposer.verify_keyframe_image(p)
    assert m["luma_mean_limited"] == X.mean_luma_limited(p)    # same measure as the take / master EXPOSURE_LOW


def test_exposure_warning_code_default_unchanged():
    assert X.exposure_warning(50.0, "take", "S1")["code"] == "EXPOSURE_LOW"
    assert X.exposure_warning(70.0, "take", "S1") is None
