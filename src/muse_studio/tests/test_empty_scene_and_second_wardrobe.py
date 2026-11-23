"""L42 empty-scene cast leak and L43 second-character wardrobe drop (P1 keyframes KF_S15/S16, KF_S03)."""
from pathlib import Path

from PIL import Image

from muse_studio.core.keyframe_composer import KeyframeComposer
from muse_studio.core.screenplay_compiler import ScreenplayCompiler

BAREFOOT = "worn jeans, barefoot on the ring mat, a white towel over the right shoulder"


def _png(path: Path, rgb=(90, 70, 50)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 36), rgb).save(path)
    return path


def _bible():
    return {
        "project_title": "Empty scene and wardrobe",
        "characters": [
            {
                "id": "CHAR_ANDRE", "name": "Andre", "anchor_image": "andre.png",
                "look_verbatim": "lean farmer in an oversized faded flannel",
                "axis_gaze": "looking screen-right",
                "wardrobe_by_chapter": {"CH01": BAREFOOT, "CH02": "scuffed work boots, a grey work cap"},
            },
            {
                "id": "CHAR_BRYCE", "name": "Bryce", "anchor_image": "bryce.png",
                "look_verbatim": "broad wrestler in a black singlet",
                "axis_gaze": "looking screen-left",
            },
        ],
        "locations": [
            {"id": "RING", "name": "Fair ring", "look_verbatim": "a county fair wrestling ring"},
            {"id": "BARN", "name": "Barn", "look_verbatim": "an old red barn at dusk"},
        ],
    }


def _beats():
    return [
        {
            "beat_id": "B1", "chapter_id": "CH01", "location": "RING", "framing": "Medium Two-Shot",
            "characters_present": ["CHAR_BRYCE", "CHAR_ANDRE"], "speaker": "Bryce",
            "dialogue": "You sure you want to do this?",
        },
        {
            "beat_id": "B2", "chapter_id": "CH01", "location": "RING", "framing": "Medium Two-Shot",
            "characters_present": ["CHAR_BRYCE", "CHAR_ANDRE"],
            "action_summary": "Bryce circles Andre on the mat.",
        },
        {
            "beat_id": "B3", "chapter_id": "CH02", "location": "BARN", "framing": "Wide Shot",
            "characters_present": [], "action_summary": "Wind moves the open barn door.",
        },
    ]


def test_empty_scene_has_no_cast_and_second_character_keeps_chapter_wardrobe(tmp_path: Path):
    pdir = tmp_path / "proj"
    dirs = KeyframeComposer.ensure_asset_dirs(pdir)
    _png(dirs["anchors"] / "andre.png")
    _png(dirs["anchors"] / "bryce.png", (20, 40, 160))
    bible = _bible()

    manifest = ScreenplayCompiler.compile_shots(bible, _beats(), anchors_dir=dirs["anchors"])
    dlg, act, empty = manifest["shots"]

    # L43: Andre is not the primary in either two-shot, yet his chapter wardrobe reaches the video prompt.
    assert dlg["primary_character_id"] == "CHAR_BRYCE"
    assert BAREFOOT in dlg["compiled_prompt"]

    # L42: nobody present -> no primary character, no anchor, an explicit no-people clause.
    assert not empty.get("primary_character_id")
    assert "Andre" not in empty["compiled_prompt"] and "flannel" not in empty["compiled_prompt"]
    assert "Keep all people, figures and silhouettes out of frame" in empty["compiled_prompt"]

    planned = {item.shot_ids[0] if getattr(item, "shot_ids", None) else item.kf_id: item
               for item in KeyframeComposer.plan_missing_scene_keyframes(bible, manifest, pdir)}
    by_prompt = list(planned.values())
    two_shot_kfs = [p for p in by_prompt if "Two characters in frame" in p.prompt]
    empty_kfs = [p for p in by_prompt if "An empty scene" in p.prompt]

    assert two_shot_kfs and all(BAREFOOT in p.prompt for p in two_shot_kfs)
    assert len(empty_kfs) == 1
    kf = empty_kfs[0]
    assert "flannel" not in kf.prompt and "Single character" not in kf.prompt
    assert not any("andre" in str(r).lower() or "bryce" in str(r).lower() for r in kf.reference_images)


def test_beat_range_wardrobe_key_wins_for_primary_and_second_character(tmp_path: Path):
    """The towel is taken in B1, so from B2 on Andre wears the chapter look without it (P1 S09-S14)."""
    pdir = tmp_path / "proj"
    dirs = KeyframeComposer.ensure_asset_dirs(pdir)
    _png(dirs["anchors"] / "andre.png")
    _png(dirs["anchors"] / "bryce.png", (20, 40, 160))
    bible = _bible()
    no_towel = "worn jeans, barefoot on the ring mat, no towel"
    bible["characters"][0]["wardrobe_by_chapter"]["B2-B2"] = no_towel
    beats = _beats()
    beats.append({
        "beat_id": "B4", "chapter_id": "CH01", "location": "RING", "framing": "Medium Shot",
        "characters_present": ["CHAR_ANDRE"], "action_summary": "Andre stands still.",
    })
    beats[1]["opening_state"] = "Bryce and Andre a step apart, arms down."  # own keyframe, as in P1

    manifest = ScreenplayCompiler.compile_shots(bible, beats, anchors_dir=dirs["anchors"])
    by_beat = {s["beat_id"]: s for s in manifest["shots"]}
    assert BAREFOOT in by_beat["B1"]["compiled_prompt"]
    assert BAREFOOT in by_beat["B4"]["compiled_prompt"]

    planned = KeyframeComposer.plan_missing_scene_keyframes(bible, manifest, pdir)
    b2 = [p for p in planned if p.kf_id == by_beat["B2"]["keyframe_key"]]
    assert b2 and no_towel in b2[0].prompt and "towel over the right shoulder" not in b2[0].prompt
