"""scene_grade_v1: one look per scene from color_mood, skin kept inside a set ΔE; flag off = the legacy grade string."""
import shutil
import subprocess
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

from muse_studio.core import exposure as exposure_mod
from muse_studio.core import scene_grade as sg
from muse_studio.core.master_assembler import MasterAssembler

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")

STATS = (110.0, 110.0, 110.0, 110.0)
SKIN_DELTA_E_MAX = 3.0        # a protected skin patch may move this far (4:2:0 + colourspace round trip)
LOOK_DELTA_E_MIN = 5.0        # a non-skin patch must move at least this far under the scene look


# ---------- pure: flag, mood -> look, scene vote ----------

def test_flag_is_only_json_true():
    assert sg.enabled({"world_rules": {"scene_grade_v1": True}})
    for bad in (None, {}, {"world_rules": {}}, {"world_rules": {"scene_grade_v1": "true"}},
                {"world_rules": {"scene_grade_v1": 1}}, {"world_rules": {"scene_grade_v1": False}}):
        assert not sg.enabled(bad)


def test_look_name_maps_free_text_and_keeps_legacy_keys():
    assert sg.look_name("cinematic_neutral") is None and sg.look_name("") is None and sg.look_name(None) is None
    assert sg.look_name("warm_flashback") == "warm_flashback"
    assert sg.look_name("cold_thriller") == "cold_thriller"
    assert sg.look_name("Cold steel-blue night") == "cold"
    assert sg.look_name("golden hour, amber") == "warm"
    assert sg.look_name("sickly green fluorescent") == "green"
    assert sg.look_name("bleak desaturated grey") == "desaturated"
    assert sg.look_name("something unknown") is None
    # the two legacy looks keep their numbers exactly
    assert sg.look_for("cold_thriller")["bs"] == 0.05 and sg.look_for("warm_flashback")["contrast"] == 0.98


def test_scene_moods_vote_per_scene_and_skip_flashbacks():
    shots = [
        {"shot_id": "1", "chapter_id": "C1", "location": "L1", "color_mood": "cold night"},
        {"shot_id": "2", "chapter_id": "C1", "location": "L1", "color_mood": "cold night"},
        {"shot_id": "3", "chapter_id": "C1", "location": "L1", "color_mood": "cinematic_neutral"},
        {"shot_id": "4", "chapter_id": "C1", "location": "L1", "is_flashback": True, "color_mood": "warm_flashback"},
        {"shot_id": "5", "chapter_id": "C2", "location": "L2"},                      # no mood -> the default
        {"shot_id": "6", "chapter_id": "C3", "location": "L3", "color_mood": "warm"},  # tie of 1 vs 1 -> earliest
        {"shot_id": "7", "chapter_id": "C3", "location": "L3", "color_mood": "cold"},
    ]
    out = sg.scene_moods(shots, "cinematic_neutral", exposure_mod.scene_color_key)
    assert out[("C1", "L1")] == "cold night"
    assert out[("C2", "L2")] == "cinematic_neutral"
    assert out[("C3", "L3")] == "warm"


def test_scene_moods_count_look_families_instead_of_splitting_synonyms():
    shots = [
        {"color_mood": mood} for mood in
        ("cold night", "steel blue", "icy winter", "warm golden hour", "warm golden hour")
    ]
    out = sg.scene_moods(shots, "cinematic_neutral", lambda s: "scene")
    assert out["scene"] == "cold night"


# ---------- flag off: the legacy string, character for character ----------

def _vf(mood, **kw):
    return MasterAssembler._build_di_grade_vf(STATS, STATS, mood, kw.pop("grain", False), kw.pop("fin", False), **kw)


LEGACY_NEUTRAL = (
    "eq=brightness=0.0000:contrast=1.020:saturation=1.010,"
    "colorbalance=rs=-0.020:gs=0.000:bs=0.020:rm=0.0000:gm=0.0000:bm=0.0000:rh=0.020:bh=-0.020,"
    "unsharp=3:3:0.25,fps=24"
)


def test_flag_off_grade_string_is_the_legacy_one():
    assert _vf("cinematic_neutral", clip_dur=3.0) == LEGACY_NEUTRAL
    assert _vf("cinematic_neutral", clip_dur=3.0, scene_grade=False) == LEGACY_NEUTRAL
    assert _vf("cinematic_neutral", clip_dur=3.0, grain=True, fin=True) == (
        LEGACY_NEUTRAL.replace("fps=24", "noise=c0s=3:c0f=t+u,fps=24,fade=t=in:st=0:d=0.45"))
    # free text is neutral flag-off; the flag-off path never sees a mask graph
    assert _vf("cold steel blue night", clip_dur=3.0) == LEGACY_NEUTRAL
    for mood in ("cold_thriller", "warm_flashback"):
        assert "[sg_" not in _vf(mood, clip_dur=3.0)


def test_flag_on_neutral_mood_is_still_the_legacy_string():
    assert _vf("cinematic_neutral", clip_dur=3.0, scene_grade=True) == LEGACY_NEUTRAL
    assert _vf("something unknown", clip_dur=3.0, scene_grade=True) == LEGACY_NEUTRAL


def test_flag_on_non_neutral_builds_the_skin_graph_keeping_exposure_and_post_steps():
    vf = _vf("cold night", clip_dur=3.0, grain=True, fin=True, scene_grade=True)
    assert "maskedmerge" in vf and "[sg_m]" in vf and vf.count(";") == 4
    assert vf.startswith("eq=brightness=0.0000,colorbalance=rm=0.0000:gm=0.0000:bm=0.0000,split=2[sg_a][sg_b];")
    assert vf.endswith("unsharp=3:3:0.25,noise=c0s=3:c0f=t+u,fps=24,fade=t=in:st=0:d=0.45")
    lifted = MasterAssembler._build_di_grade_vf(
        (60.0, 60.0, 60.0, 60.0), (60.0, 60.0, 60.0, 60.0), "cold night", False, False, exposure_floor_y=100.0,
        scene_grade=True)
    assert "curves" in lifted.split("split=2")[0]            # exposure lift stays whole-frame, before the split


# ---------- skin ΔE through the real ffmpeg graph ----------

PATCHES = {
    "skin_light": (224, 172, 145), "skin_mid": (198, 134, 100), "skin_tan": (160, 110, 80), "skin_dark": (110, 72, 52),
    "blue": (70, 100, 160), "green": (80, 140, 90), "grey": (128, 128, 128), "red": (170, 40, 40),
}
SKIN = [k for k in PATCHES if k.startswith("skin")]


def _patch_png(path: Path):
    import cv2
    img = np.zeros((180, 320, 3), np.uint8)
    for i, rgb in enumerate(PATCHES.values()):
        r, c = divmod(i, 4)
        img[r * 90:(r + 1) * 90, c * 80:(c + 1) * 80] = rgb[::-1]
    cv2.imwrite(str(path), img)
    return img


def _centres():
    return {n: (45 + (i // 4) * 90, 40 + (i % 4) * 80) for i, n in enumerate(PATCHES)}


def _lab(bgr_px):
    import cv2
    return cv2.cvtColor(np.asarray(bgr_px, np.float32).reshape(1, 1, 3) / 255.0, cv2.COLOR_BGR2Lab)[0, 0]


def _run_graph(tmp_path: Path, src_png: Path, vf_tail: str, tag: str):
    import cv2
    out = tmp_path / f"{tag}.png"
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", str(src_png), "-filter_complex",
         f"[0:v]scale=1920:1080:flags=neighbor,format=yuv420p,{vf_tail}[v0]", "-map", "[v0]", "-frames:v", "1", str(out)],
        check=True)
    img = cv2.imread(str(out))
    h, w = img.shape[:2]
    return {n: _lab(img[int(y * h / 180), int(x * w / 320)]) for n, (y, x) in _centres().items()}


@needs_ffmpeg
def test_skin_stays_within_delta_e_while_the_scene_look_shifts(tmp_path):
    src = tmp_path / "patches.png"
    img = _patch_png(src)
    base = {n: _lab(img[y, x]) for n, (y, x) in _centres().items()}
    de = lambda got: {n: float(np.linalg.norm(got[n] - base[n])) for n in PATCHES}

    for mood in ("cold steel blue night", "warm golden hour"):
        look = sg.look_for(mood)
        # same look, whole frame (what a plain grade does): skin moves a lot
        plain = de(_run_graph(tmp_path, src, sg.look_filter(look), "plain"))
        # same look through the production path, skin protected
        prot = de(_run_graph(tmp_path, src, _vf(mood, clip_dur=1.0, scene_grade=True), "prot"))
        assert max(plain[n] for n in SKIN) > 6.0, plain                        # the look is strong enough to hurt skin
        for n in SKIN:
            assert prot[n] <= SKIN_DELTA_E_MAX, (mood, n, prot[n])             # ...and protection holds it
        assert max(prot[n] for n in ("grey", "green", "red")) >= LOOK_DELTA_E_MIN, prot   # the scene look still lands
        assert prot["grey"] >= LOOK_DELTA_E_MIN and prot["green"] >= LOOK_DELTA_E_MIN, prot


# ---------- assemble_project: flag off unchanged, flag on = one look per scene ----------

def _clip(path: Path, dur=2.0):
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"color=c=0x707070:s=320x180:r=24:d={dur}",
         "-f", "lavfi", "-i", f"sine=f=440:d={dur}", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-shortest", str(path)], check=True)
    return path


def _assemble(tmp_path: Path, tag: str, rules):
    clips = {sid: _clip(tmp_path / f"{sid}_{tag}.mp4") for sid in ("A", "B", "C")}
    base = {"chapter_id": "CH01", "location": "LOC_X", "audio_mode": "AMBIENT_ONLY"}
    manifest = {"shots": [
        dict(base, shot_id="A", color_mood="cold night"),
        dict(base, shot_id="B", color_mood="cold night"),
        dict(base, shot_id="C", color_mood="cinematic_neutral"),
    ]}
    bible = {"film_title": "Grade Test"}
    if rules is not None:
        bible["world_rules"] = rules
    calls = []
    real = MasterAssembler._build_di_grade_vf.__func__ if hasattr(MasterAssembler._build_di_grade_vf, "__func__") \
        else MasterAssembler._build_di_grade_vf

    def spy(*a, **k):
        out = real(*a, **k)
        calls.append((k["mood"] if "mood" in k else a[2], k.get("scene_grade", False), out))
        return out

    out = tmp_path / f"out_{tag}" / "m.mp4"
    with patch.object(MasterAssembler, "_build_di_grade_vf", staticmethod(spy)):
        MasterAssembler.assemble_project(
            manifest, clips, out, story_bible=bible, enable_film_grain=False, export_stems=False)
    assert out.exists()
    return calls


@needs_ffmpeg
def test_flag_off_assemble_grades_per_shot_exactly_as_before(tmp_path):
    absent = _assemble(tmp_path, "absent", None)
    off = _assemble(tmp_path, "off", {"scene_grade_v1": False})
    assert [c[2] for c in absent] == [c[2] for c in off]
    assert [c[0] for c in absent] == ["cold night", "cold night", "cinematic_neutral"]   # per-shot mood, as before
    assert all(not c[1] and "maskedmerge" not in c[2] for c in absent + off)


@needs_ffmpeg
def test_flag_on_assemble_gives_the_whole_scene_one_look_and_encodes(tmp_path):
    on = _assemble(tmp_path, "on", {"scene_grade_v1": True})
    assert [c[0] for c in on] == ["cold night"] * 3                    # scene majority overrides the odd shot
    assert all(c[1] for c in on) and all("maskedmerge" in c[2] for c in on)
