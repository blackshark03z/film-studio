"""S1 compiler fixes from the 2026-11-27 gap re-measure (docs/production/GAP_REMEASURE_20261127.md section 0).
Offline: compile_shots on in-memory bibles only."""
import copy

import blocking_fixture as fx
import pytest
from muse_studio.core.screenplay_compiler import ScreenplayCompiler

SILENT_MOUTH = "any mouth movement stays silent"
LIPS_CLOSED = "Lips remain completely closed"


def _silent_prompt(action, opening_state=None):
    beat = {"beat_id": "B1", "chapter_id": "CH01", "location": "LOC_YARD", "scene_id": "S1",
            "characters_present": ["CHAR_ANDRE"], "framing": "Medium Shot", "action_summary": action}
    if opening_state:
        beat["opening_state"] = opening_state
    shots = ScreenplayCompiler.compile_shots(fx.bible(), copy.deepcopy([beat]), strict_bible=False)["shots"]
    return shots[0]["compiled_prompt"]


# ---------------------------------------------------------------------------------- group 1: silent mouth (H19, N6, L39)
@pytest.mark.parametrize("action", [
    "Andre stares at the horizon, lips pressed together.",
    "Andre watches the road, no mouth movement.",
    "Andre stands with a closed-mouth smile.",
    "Andre does not open his mouth.",
    "Andre waits, jaw clenched.",
])
def test_a_held_or_negated_mouth_keeps_the_strict_lip_lock(action):
    prompt = _silent_prompt(action)
    assert LIPS_CLOSED in prompt and SILENT_MOUTH not in prompt


@pytest.mark.parametrize("action,opening", [
    ("Andre mouths a word to himself.", None),
    ("Andre waits.", "mouth open mid-breath"),
    ("Andre's jaw drops.", None),
    ("Andre whispers nothing, lips parting.", None),
])
def test_authored_mouth_movement_still_gets_the_silent_mouth_clause(action, opening):
    prompt = _silent_prompt(action, opening)
    assert SILENT_MOUTH in prompt and LIPS_CLOSED not in prompt


def test_beats_with_no_mouth_wording_are_unchanged():
    prompt = _silent_prompt("Andre walks to the fence and rests a hand on the post.")
    assert LIPS_CLOSED in prompt and SILENT_MOUTH not in prompt
