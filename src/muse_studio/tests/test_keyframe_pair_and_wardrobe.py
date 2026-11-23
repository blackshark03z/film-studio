"""L58: the two-shot keyframe places each character by axis_gaze, and a chapter wardrobe overrides the base costume."""
from pathlib import Path

from PIL import Image

from muse_studio.core.film_qc_engine import FilmQCEngine
from muse_studio.core.keyframe_composer import KeyframeComposer
from muse_studio.core.preprod_axis import pair_faces_away, pair_placement
from muse_studio.core.screenplay_compiler import ScreenplayCompiler

OVERRIDE = "This replaces any clothing described above."
TOWEL = "bare chest, a white towel over the right shoulder"


def _png(path: Path, rgb=(90, 70, 50)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 36), rgb).save(path)
    return path


def _char(cid, name, gaze, look=None, **extra):
    c = {"id": cid, "name": name, "anchor_image": f"{name.lower()}.png",
         "look_verbatim": look or f"{name} in a faded flannel shirt"}
    if gaze:
        c["axis_gaze"] = gaze
    c.update(extra)
    return c


def _bible(andre_gaze="looking screen-left", bryce_gaze="looking screen-right", **andre_extra):
    return {
        "project_title": "Pair placement",
        "characters": [_char("CHAR_ANDRE", "Andre", andre_gaze, **andre_extra),
                       _char("CHAR_BRYCE", "Bryce", bryce_gaze)],
        "locations": [{"id": "RING", "name": "Ring", "look_verbatim": "a county fair wrestling ring"}],
    }


def _beats(present=("CHAR_ANDRE", "CHAR_BRYCE"), chapter="CH01"):
    return [{"beat_id": "B1", "chapter_id": chapter, "location": "RING", "framing": "Medium Two-Shot",
             "characters_present": list(present), "speaker": "Andre", "dialogue": "You sure about this one?"}]


def _plan(tmp_path: Path, bible, beats):
    pdir = tmp_path / "proj"
    dirs = KeyframeComposer.ensure_asset_dirs(pdir)
    _png(dirs["anchors"] / "andre.png")
    _png(dirs["anchors"] / "bryce.png", (20, 40, 160))
    manifest = ScreenplayCompiler.compile_shots(bible, beats, anchors_dir=dirs["anchors"])
    planned = KeyframeComposer.plan_missing_scene_keyframes(bible, manifest, pdir)
    two = [p for p in planned if "Two characters in frame" in p.prompt]
    assert len(two) == 1
    return manifest, two[0].prompt


def _side(prompt: str, label: str, name: str) -> bool:
    """True when `name` is described right after the `label:` marker."""
    return prompt.split(f"{label}:", 1)[1].lstrip().startswith(name)


# ---------- pure placement ----------

def test_gaze_decides_side_not_list_order():
    andre, bryce = _char("A", "Andre", "looking screen-left"), _char("B", "Bryce", "looking screen-right")
    assert pair_placement(andre, bryce) == (bryce, andre)  # Andre looks left -> stands right
    assert pair_placement(bryce, andre) == (bryce, andre)  # same answer for the other order
    assert not pair_faces_away(*pair_placement(andre, bryce))


def test_missing_or_ambiguous_gaze_keeps_order():
    a, b = _char("A", "Andre", None), _char("B", "Bryce", None)
    assert pair_placement(a, b) == (a, b)
    same_l, same_r = _char("A", "Andre", "looking screen-left"), _char("B", "Bryce", "looking screen-left")
    assert pair_placement(same_l, same_r) == (same_l, same_r)
    junk, plain = _char("A", "Andre", "looking at the camera"), _char("B", "Bryce", None)
    assert pair_placement(junk, plain) == (junk, plain)


def test_single_known_gaze_is_enough():
    left_looker, unknown = _char("A", "Andre", "looking screen-left"), _char("B", "Bryce", None)
    assert pair_placement(left_looker, unknown) == (unknown, left_looker)
    right_looker = _char("A", "Andre", "looking screen-right")
    assert pair_placement(right_looker, unknown) == (right_looker, unknown)


# ---------- keyframe prompt ----------

def test_pair_faces_each_other_whatever_the_order(tmp_path: Path):
    for present in (("CHAR_ANDRE", "CHAR_BRYCE"), ("CHAR_BRYCE", "CHAR_ANDRE")):
        _, prompt = _plan(tmp_path / "_".join(present), _bible(), _beats(present))
        # Andre looks screen-left, so he stands screen-right; Bryce looks screen-right, so he stands screen-left.
        assert _side(prompt, "Screen-left", "Bryce"), prompt
        assert _side(prompt, "Screen-right", "Andre"), prompt
        assert "(looking screen-right). Screen-right:" in prompt


def test_missing_gaze_keeps_listed_order_and_adds_no_guess(tmp_path: Path):
    _, prompt = _plan(tmp_path, _bible(None, None), _beats())
    assert _side(prompt, "Screen-left", "Andre") and _side(prompt, "Screen-right", "Bryce")


# ---------- wardrobe override ----------

def test_primary_wardrobe_overrides_base_costume(tmp_path: Path):
    bible = _bible(wardrobe_by_chapter={"CH01": TOWEL})
    manifest, prompt = _plan(tmp_path, bible, _beats())
    assert f"Current scene wardrobe: {TOWEL}. {OVERRIDE}" in prompt
    assert f"Current scene wardrobe: {TOWEL}. {OVERRIDE}" in manifest["shots"][0]["compiled_prompt"]


def test_second_character_wardrobe_overrides_base_costume(tmp_path: Path):
    bible = _bible(wardrobe_by_chapter={"CH01": TOWEL})
    beats = _beats(("CHAR_BRYCE", "CHAR_ANDRE"))
    beats[0]["speaker"] = "Bryce"  # Andre is the second character, not the primary
    _, prompt = _plan(tmp_path, bible, beats)
    assert prompt.count(OVERRIDE) == 1 and TOWEL in prompt


def test_single_character_keyframe_overrides_base_costume(tmp_path: Path):
    bible = _bible(wardrobe_by_chapter={"CH01": TOWEL})
    beats = _beats(("CHAR_ANDRE",))
    beats[0]["framing"] = "Medium Shot"
    pdir = tmp_path / "proj"
    dirs = KeyframeComposer.ensure_asset_dirs(pdir)
    _png(dirs["anchors"] / "andre.png")
    manifest = ScreenplayCompiler.compile_shots(bible, beats, anchors_dir=dirs["anchors"])
    prompt = KeyframeComposer.plan_missing_scene_keyframes(bible, manifest, pdir)[0].prompt
    assert f"Current scene wardrobe: {TOWEL}. {OVERRIDE}" in prompt


def test_no_wardrobe_leaves_the_look_untouched(tmp_path: Path):
    _, prompt = _plan(tmp_path, _bible(), _beats())
    assert OVERRIDE not in prompt and "Current scene wardrobe" not in prompt


# ---------- preflight ----------

def _pair_findings(bible, present=("CHAR_ANDRE", "CHAR_BRYCE"), **shot_extra):
    shot = {"shot_id": "S01", "is_multi_person": True, "characters_present": list(present), **shot_extra}
    return FilmQCEngine._pair_facing_findings("S01", shot, bible)


def test_preflight_passes_when_the_pair_faces_each_other():
    assert _pair_findings(_bible()) == []
    assert _pair_findings(_bible(), present=("CHAR_BRYCE", "CHAR_ANDRE")) == []


def test_preflight_fails_hard_when_the_pair_faces_away():
    bible = _bible("looking screen-left", "looking screen-left")  # both look left: no placement faces them together
    out = _pair_findings(bible)
    assert len(out) == 1 and out[0]["severity"] == "HARD" and out[0]["error"].startswith("PAIR_FACES_AWAY")
    assert out[0]["shot_id"] == "S01"


def test_preflight_skips_unknown_gaze_singles_and_inserts():
    assert _pair_findings(_bible(None, None)) == []
    assert _pair_findings(_bible("looking screen-left", "looking screen-left"), present=("CHAR_ANDRE",)) == []
    away = _bible("looking screen-right", "looking screen-right")
    assert _pair_findings(away, cutaway_type="prop_insert") == []
    assert _pair_findings(away, staging={"kind": "state_insert"}) == []
    assert FilmQCEngine._pair_facing_findings("S01", {"is_multi_person": True,
                                                       "characters_present": ["CHAR_ANDRE", "CHAR_BRYCE"]}, None) == []


def test_validate_manifest_preflight_reports_faces_away_only_with_a_bible():
    manifest = ScreenplayCompiler.compile_shots(_bible("looking screen-right", "looking screen-right"), _beats())
    _, with_bible = FilmQCEngine.validate_manifest_preflight(
        manifest, bible=_bible("looking screen-right", "looking screen-right"))
    assert [f["error"][:15] for f in with_bible if f["error"].startswith("PAIR_FACES_AWAY")] == ["PAIR_FACES_AWAY"]
    _, without = FilmQCEngine.validate_manifest_preflight(manifest)
    assert not any(f["error"].startswith("PAIR_FACES_AWAY") for f in without)
