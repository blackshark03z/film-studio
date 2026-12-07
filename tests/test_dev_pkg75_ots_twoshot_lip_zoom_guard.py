from __future__ import annotations

import pytest

from muse_studio.core.screenplay_compiler import ScreenplayCompiler


def _bible(*, cinema_v2: bool = True) -> dict:
    return {
        "project_title": "Cello OTS Lip Guard",
        "world_rules": {"muse_request_10s": True, "cinema_v2": cinema_v2},
        "characters": [
            {
                "id": "CHAR_PRESTON",
                "name": "Preston Caldwell",
                "look_verbatim": "54-year-old Black man in a charcoal wool vest and white shirt.",
                "axis_gaze": "looking screen-right",
            },
            {
                "id": "CHAR_ESTHER",
                "name": "Esther Bramwell",
                "look_verbatim": "67-year-old Black woman in a forest-green wool coat.",
                "axis_gaze": "looking screen-left",
            },
        ],
        "locations": [
            {
                "id": "LOC_OFFICE",
                "name": "Conservatory Office",
                "look_verbatim": "Warm oak office with brass lamp and ledger desk.",
            }
        ],
        "props_ledger": [],
    }


@pytest.mark.parametrize(
    "framing,expected_phrase",
    [
        ("Over-the-Shoulder Shot", "holding the exact opening camera distance"),
        ("Medium OTS", "holding the exact opening camera distance"),
        ("Medium Two-Shot", "holding the exact opening camera distance"),
        ("Medium Wide Shot", "holding the exact opening wide camera distance"),
    ],
)
def test_ots_twoshot_and_wide_dialogue_avoid_clear_view_of_lips_zoom_trigger(
    framing: str, expected_phrase: str
) -> None:
    beats = [
        {
            "beat_id": "B102",
            "chapter_id": "CH06",
            "location": "LOC_OFFICE",
            "framing": framing,
            "characters_present": ["CHAR_PRESTON", "CHAR_ESTHER"],
            "primary_character_id": "CHAR_PRESTON",
            "speaker": "CHAR_PRESTON",
            "addressee": "CHAR_ESTHER",
            "dialogue": "Every receipt since October sits in that drawer.",
            "action_summary": "Preston speaks steadily across the oak desk.",
            "duration_s": 10,
        },
        {
            "beat_id": "B103",
            "chapter_id": "CH06",
            "location": "LOC_OFFICE",
            "framing": "Medium Close-up",
            "characters_present": ["CHAR_PRESTON"],
            "primary_character_id": "CHAR_PRESTON",
            "speaker": "CHAR_PRESTON",
            "dialogue": "Check the signature yourself.",
            "action_summary": "Preston holds her gaze.",
            "duration_s": 10,
        },
    ]
    shots = ScreenplayCompiler.compile_shots(_bible(cinema_v2=True), beats, strict_bible=False)["shots"]
    p_multi = shots[0]["compiled_prompt"].lower()
    p_mcu = shots[1]["compiled_prompt"].lower()

    assert "clear view of lips" not in p_multi
    assert expected_phrase in p_multi
    assert "clear view of lips" in p_mcu


def test_legacy_mode_without_cinema_flags_keeps_clear_view_of_lips_on_twoshot() -> None:
    beats = [
        {
            "beat_id": "B01",
            "chapter_id": "CH01",
            "location": "LOC_OFFICE",
            "framing": "Medium Two-Shot",
            "characters_present": ["CHAR_PRESTON", "CHAR_ESTHER"],
            "primary_character_id": "CHAR_PRESTON",
            "speaker": "CHAR_PRESTON",
            "addressee": "CHAR_ESTHER",
            "dialogue": "Wait right here.",
            "action_summary": "Preston looks at Esther.",
            "duration_s": 10,
        }
    ]
    shots = ScreenplayCompiler.compile_shots(_bible(cinema_v2=False), beats, strict_bible=False)["shots"]
    assert "clear view of lips" in shots[0]["compiled_prompt"].lower()
