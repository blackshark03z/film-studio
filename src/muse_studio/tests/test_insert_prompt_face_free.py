"""AP1 S603: an insert with the lead's face out of frame (lead_face_required false) must not carry the face description
or "isolating facial emotion" (the model pulled the camera back until the face entered); every other prompt is
unchanged byte for byte."""
from pathlib import Path

from PIL import Image

from muse_studio.core.keyframe_composer import KeyframeComposer
from muse_studio.core.screenplay_compiler import ScreenplayCompiler

LOOK = ("A 42-year-old American man with deep dark-brown skin, very broad-shouldered and thick-armed, weathered calm "
        "face, short black hair greying at the temples, short greying stubble, steady dark eyes, quiet unhurried "
        "posture, wearing a faded checked flannel shirt and loose worn blue jeans")
FACE_TEXT = ("weathered calm face", "short black hair", "stubble", "steady dark eyes", "isolating facial emotion")


def _bible():
    return {
        "project_title": "Insert face text",
        "characters": [{"id": "CHAR_ANDRE", "name": "Andre", "anchor_image": "andre.png", "look_verbatim": LOOK,
                        "axis_gaze": "looking screen-left"}],
        "locations": [{"id": "SHED", "name": "Shed", "look_verbatim": "a dim wooden storage shed"}],
    }


def _beats():
    gate = {"action": "NOT_REQUIRED", "classes": ["INSERT_OR_BODY_PART"], "version": "t"}
    return [
        {"beat_id": "B1", "chapter_id": "CH01", "location": "SHED", "framing": "Close-up",
         "characters_present": ["CHAR_ANDRE"], "action_summary": "Andre looks at the trunk."},
        {"beat_id": "B2", "chapter_id": "CH01", "location": "SHED", "framing": "Close-up insert",
         "characters_present": ["CHAR_ANDRE"], "lead_face_required": False, "framing_gate": gate,
         "action_summary": "Andre's hand rests flat on the notebooks inside the trunk."},
        {"beat_id": "B3", "chapter_id": "CH01", "location": "SHED", "framing": "Medium Shot",
         "characters_present": ["CHAR_ANDRE"], "lead_face_required": False,
         "framing_gate": {"action": "NOT_REQUIRED", "classes": ["PROFILE_SIDE_ON"], "version": "t"},
         "action_summary": "Andre stands by the trunk in profile."},
        {"beat_id": "B4", "chapter_id": "CH01", "location": "SHED", "framing": "Extreme Close-up",
         "characters_present": ["CHAR_ANDRE"], "lead_face_required": True,
         "action_summary": "Andre's eyes close."},
    ]


def _compile(tmp_path: Path):
    dirs = KeyframeComposer.ensure_asset_dirs(tmp_path / "proj")
    dirs["anchors"].mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 36), (90, 70, 50)).save(dirs["anchors"] / "andre.png")
    shots = ScreenplayCompiler.compile_shots(_bible(), _beats(), anchors_dir=dirs["anchors"])["shots"]
    return {s["beat_id"]: s["compiled_prompt"] for s in shots}


def test_an_insert_prompt_has_no_face_text_but_keeps_skin_build_and_clothes(tmp_path: Path):
    prompt = _compile(tmp_path)["B2"]
    for text in FACE_TEXT:
        assert text not in prompt, text
    assert "deep dark-brown skin" in prompt and "thick-armed" in prompt and "flannel shirt" in prompt
    assert "isolating the detail in focus" in prompt


def test_every_non_insert_prompt_is_byte_identical_to_the_compiler_without_the_rule(tmp_path: Path, monkeypatch):
    new = _compile(tmp_path / "new")
    monkeypatch.setattr(ScreenplayCompiler, "_is_face_free_insert", staticmethod(lambda beat: False))
    old = _compile(tmp_path / "old")
    assert set(new) == set(old) == {"B1", "B2", "B3", "B4"}
    for bid in ("B1", "B3", "B4"):   # B3: face not required but no insert; B4: insert-like framing, face required
        assert new[bid] == old[bid], bid
    assert new["B2"] != old["B2"] and "isolating facial emotion" in old["B2"] and "steady dark eyes" in old["B2"]


def test_strip_face_traits_keeps_a_leading_subject_and_falls_back_when_all_is_face():
    strip = ScreenplayCompiler.strip_face_traits
    assert strip("A man with a weathered face, broad shoulders, wearing a grey coat") == (
        "A man, broad shoulders, wearing a grey coat")
    assert strip("short grey hair, reading glasses") == "a realistic adult character"
