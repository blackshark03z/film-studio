"""Arm A (default prompt style) is frozen byte-for-byte; arm B (`prompt_style="sixpart"`) is opt-in.

Golden: `fixtures/sixpart/golden_default_manifests.json` was generated from the compiler BEFORE the sixpart style
existed. Regenerate it only for a deliberate change of the default prompt (that is a trial-arm change, ask first).
"""

import json
from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures" / "sixpart"
GOLDEN = FIXTURES / "golden_default_manifests.json"


def compile_cases(**extra):
    """The two compile modes the golden pins: native_drama with staged cutaways, hybrid_narrated plain."""
    from muse_studio.core.screenplay_compiler import ScreenplayCompiler

    bible = json.loads((FIXTURES / "story_bible.json").read_text(encoding="utf-8"))
    beats = json.loads((FIXTURES / "beats.json").read_text(encoding="utf-8"))
    return {
        "native_drama": ScreenplayCompiler.compile_shots(
            bible, beats, audio_mode="native_drama", cinematic_cutaways=True, **extra),
        "hybrid_narrated": ScreenplayCompiler.compile_shots(
            bible, beats, audio_mode="hybrid_narrated", cinematic_cutaways=False, **extra),
    }


def _golden_bytes() -> bytes:
    # Keep the pre-sixpart bytes as the source of truth. Apply only the later
    # punctuation fix and the explicit native-dolly bit, including its wire order.
    raw = GOLDEN.read_bytes().replace(b"\r\n", b"\n")
    cases = json.loads(raw)
    assert dump(cases).encode("utf-8") == raw
    for manifest in cases.values():
        shots = {s["beat_id"]: s for s in manifest["shots"]}
        for beat in ("B3", "B8"):
            prompt = shots[beat]["compiled_prompt"]
            assert prompt.count("orange jacket.. Prop continuity") == 1
            shots[beat]["compiled_prompt"] = prompt.replace("orange jacket.. Prop continuity",
                                                           "orange jacket. Prop continuity")
        dolly = shots["B10"]
        assert dolly["camera_motion"] == "slow dolly in" and dolly["post_camera_motion"] == "static"
        assert "force_native_camera_motion" not in dolly
        timing = dolly.pop("dialogue_timing")
        dolly.update(force_native_camera_motion=True, dialogue_timing=timing)
    return dump(cases).encode("utf-8")


def dump(cases) -> str:
    # Same format as the production manifest writer and no sort_keys, so a key reorder breaks the golden too.
    return json.dumps(cases, indent=2, ensure_ascii=False) + "\n"


def test_default_style_is_byte_identical_to_golden():
    assert dump(compile_cases()).encode("utf-8") == _golden_bytes()


# ---------------------------------------------------------------------------------------------- arm B (sixpart)

def _manifests(style):
    return compile_cases(prompt_style=style)


def _all_prompts(cases):
    return [(mode, s) for mode, m in cases.items() for s in m["shots"]]


def test_explicit_default_style_is_byte_identical_to_golden():
    assert dump(compile_cases(prompt_style="default")).encode("utf-8") == _golden_bytes()


def test_unknown_prompt_style_is_rejected():
    import pytest

    with pytest.raises(ValueError, match="prompt_style"):
        compile_cases(prompt_style="seven_part")


def test_sixpart_has_all_six_labelled_sections_in_order():
    from muse_studio.core.screenplay_compiler import SIXPART_LABELS

    assert SIXPART_LABELS == ("Characters", "Scene", "Timeline", "Camera", "Sound", "Restrictions")
    for mode, shot in _all_prompts(_manifests("sixpart")):
        lines = shot["compiled_prompt"].split("\n")
        assert [ln.split(":", 1)[0] for ln in lines] == list(SIXPART_LABELS), (mode, shot["shot_id"])
        assert all(ln.split(":", 1)[1].strip() for ln in lines), (mode, shot["shot_id"])


def test_sixpart_adds_reference_scope_identity_lock_and_failure_negatives():
    for mode, shot in _all_prompts(_manifests("sixpart")):
        p = shot["compiled_prompt"]
        assert "Reference scope:" in p and "Identity lock:" in p, (mode, shot["shot_id"])
        p = p.lower()
        for phrase in ("no face drift", "no body-proportion change", "no clothing deformation",
                       "no finger deformation", "no clipping", "no skin smoothing"):
            assert phrase in p, (mode, shot["shot_id"], phrase)


def test_sixpart_face_vs_prop_scope_lines():
    shots = {s["shot_id"]: s["compiled_prompt"] for s in _manifests("sixpart")["native_drama"]["shots"]}
    assert "only for the face and identity" in shots["S2"]  # dialogue
    assert "only for the face and identity" in shots["S1"]  # plain action
    prop_only = [sid for sid in shots if sid.startswith("S7__st_")]
    assert prop_only and all("no face is shown" in shots[sid] for sid in prop_only)


def test_sixpart_prompt_length_limits():
    from muse_studio.core.screenplay_compiler import SIXPART_MAX_CHARS, SIXPART_MAX_EXTRA_CHARS

    default = _manifests("default")
    six = _manifests("sixpart")
    for mode in default:
        for a, b in zip(default[mode]["shots"], six[mode]["shots"]):
            extra = len(b["compiled_prompt"]) - len(a["compiled_prompt"])
            assert 0 < extra <= SIXPART_MAX_EXTRA_CHARS, (mode, b["shot_id"], extra)
            assert len(b["compiled_prompt"]) <= SIXPART_MAX_CHARS, (mode, b["shot_id"])


def test_sixpart_keeps_the_same_content_and_the_qc_preflight_tokens():
    import re

    ws = lambda t: re.sub(r"\s+", " ", t)  # noqa: E731
    default = _manifests("default")
    six = _manifests("sixpart")
    for mode in default:
        for a, b in zip(default[mode]["shots"], six[mode]["shots"]):
            assert a["shot_id"] == b["shot_id"]
            p = ws(b["compiled_prompt"])
            # the verbatim dialogue, the action sentence, the 16:9 declaration and the camera rule survive the re-layout
            if a.get("dialogue"):
                assert a["dialogue"] in p
            assert ws(a["action_summary"]).rstrip(".") in p
            assert "16:9" in p
            if a["allow_camera_motion"]:
                assert "camera motion" in p
            else:
                assert "Locked-off static tripod" in p
            # every shot field except the prompt (and the style tag) is identical to arm A
            ka = {k: v for k, v in a.items() if k != "compiled_prompt"}
            kb = {k: v for k, v in b.items() if k not in ("compiled_prompt", "prompt_style")}
            assert ka == kb
            assert b["prompt_style"] == "sixpart" and "prompt_style" not in a
    assert six["native_drama"]["prompt_style"] == "sixpart" and "prompt_style" not in default["native_drama"]


def test_compile_project_dir_passes_the_style_through(tmp_path):
    import shutil

    from muse_studio.core.screenplay_compiler import ScreenplayCompiler

    for name in ("story_bible.json", "beats.json"):
        shutil.copy(FIXTURES / name, tmp_path / name)
    _, _, manifest = ScreenplayCompiler.compile_project_dir(tmp_path, prompt_style="sixpart")
    assert manifest["prompt_style"] == "sixpart"
    assert manifest["shots"][0]["compiled_prompt"].startswith("Characters: ")
    _, _, manifest = ScreenplayCompiler.compile_project_dir(tmp_path)
    assert "prompt_style" not in manifest
    assert not manifest["shots"][0]["compiled_prompt"].startswith("Characters: ")


def test_cli_compile_has_the_prompt_style_flag():
    from muse_studio import cli

    src = Path(cli.__file__).read_text(encoding="utf-8")
    assert '"--prompt-style"' in src and 'choices=["default", "sixpart"]' in src


# ---------------------------------------------------------------------------------------- ASCII reference guard

def _bible_with_anchor(anchor_name):
    bible = json.loads((FIXTURES / "story_bible.json").read_text(encoding="utf-8"))
    bible["characters"][0]["anchor_image"] = anchor_name
    return bible


def _beats():
    return json.loads((FIXTURES / "beats.json").read_text(encoding="utf-8"))


def test_non_ascii_anchor_file_name_is_a_clear_compile_error(tmp_path):
    import pytest

    from muse_studio.core.screenplay_compiler import ReferenceFileNameError, ScreenplayCompiler

    with pytest.raises(ReferenceFileNameError, match="non-ASCII"):
        ScreenplayCompiler.compile_shots(_bible_with_anchor("Asha_chân_dung.png"), _beats(), anchors_dir=tmp_path)


def test_non_ascii_keyframe_file_name_is_a_clear_compile_error():
    import pytest

    from muse_studio.core.screenplay_compiler import ReferenceFileNameError, ScreenplayCompiler

    bible = json.loads((FIXTURES / "story_bible.json").read_text(encoding="utf-8"))
    with pytest.raises(ReferenceFileNameError, match="S1"):
        ScreenplayCompiler.compile_shots(bible, _beats(), keyframes_map={"S1": "keyframes/S1_cảnh.png"})


def test_non_ascii_secondary_reference_file_name_is_a_clear_compile_error(tmp_path):
    import pytest

    from muse_studio.core.screenplay_compiler import ReferenceFileNameError, ScreenplayCompiler

    anchors = tmp_path / "assets" / "anchors"
    anchors.mkdir(parents=True)
    bible = json.loads((FIXTURES / "story_bible.json").read_text(encoding="utf-8"))
    bible["characters"][1]["anchor_image"] = "Ines_ảnh.png"
    (anchors / "Ines_ảnh.png").write_bytes(b"x")
    two_shot = [{
        "beat_id": "T1", "shot_id": "T1", "chapter_id": "CH01", "location": "OFFICE", "framing": "Medium Two-Shot",
        "characters_present": ["A", "I"], "speaker": "Asha", "dialogue": "Hello.",
    }]
    with pytest.raises(ReferenceFileNameError, match="extra reference"):
        ScreenplayCompiler.compile_shots(bible, two_shot, anchors_dir=anchors)


def test_ascii_names_pass_even_inside_a_non_ascii_folder(tmp_path):
    from muse_studio.core.screenplay_compiler import ScreenplayCompiler

    anchors = tmp_path / "Phim_Việt" / "anchors"
    anchors.mkdir(parents=True)
    manifest = ScreenplayCompiler.compile_shots(_bible_with_anchor("asha_anchor.png"), _beats(), anchors_dir=anchors)
    assert manifest["shots"][0]["first_frame_path"].endswith("asha_anchor.png")
