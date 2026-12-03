"""ship1 D63 (dialogue_speech_only_v1): a dialogue field copied from prose keeps its quote marks and attribution; the
model then speaks "she said" and the line check passes that take while the correct take fails. Offline only."""
import copy

import blocking_fixture as fx
import pytest
from muse_studio.core.screenplay_compiler import ScreenplayCompiler as C

S009 = '"I know what I made you promise," she said, "and I know why.'


@pytest.mark.parametrize("field, spoken", [
    (S009, "I know what I made you promise, and I know why."),                    # the real ship1 S009 field
    ('But that boy is not going to stop. You know that."', "But that boy is not going to stop. You know that."),
    ('"Hello," he said.', "Hello."),
    ('"Wait," Andre said quietly to his mother, "please."', "Wait, please."),
    ("“Yes,” she said, “now.”", "Yes, now."),
    ('"Run!"', "Run!"),
    ("No quotes at all.", "No quotes at all."),
    # D71: prose lead-in before one closing quote (real ship1 S007, S015, S051, S055 fields)
    ('Then, "Your daddy kept this land with his back. You can keep it with what God gave you."',
     "Your daddy kept this land with his back. You can keep it with what God gave you."),
    ('He sat on Andre\'s porch steps with red eyes and asked, "Uncle Andre, are we nothing?"',
     "Uncle Andre, are we nothing?"),
    ('Then, quietly, "So, you\'ve decided."', "So, you've decided."),
    ('He exhaled slow and whispered to himself, "Lord have mercy on that boy, Holden."',
     "Lord have mercy on that boy, Holden."),
])
def test_speech_only_keeps_the_spoken_words(field, spoken):
    assert C.speech_only(field) == spoken


@pytest.mark.parametrize("field", [
    'I told him "never" again.',            # a quoted word inside plain speech
    'Okay. "Fine."',                        # speech outside the quotes, no attribution verb
    '"A," then a long run of words that is clearly not an attribution at all, "B."',
])
def test_speech_outside_the_quotes_keeps_the_field(field):
    assert C.speech_only(field) == field


def _shot(flag):
    beat = {"beat_id": "B1", "chapter_id": "CH01", "location": "LOC_YARD", "scene_id": "S1",
            "characters_present": ["CHAR_ANDRE"], "framing": "Medium Shot",
            "action_summary": "Andre faces his mother.", "dialogue": S009}
    bible = fx.bible(extra_rules={"dialogue_speech_only_v1": True}) if flag else fx.bible()
    return C.compile_shots(bible, copy.deepcopy([beat]), strict_bible=False)["shots"][0]


def test_flag_on_the_compiled_shot_and_prompt_carry_only_the_spoken_words():
    shot = _shot(True)
    assert shot["dialogue"] == "I know what I made you promise, and I know why."
    assert "she said" not in shot["compiled_prompt"]
    assert shot["dialogue_timing"]["spoken_words"] == 11


def test_flag_off_the_field_is_unchanged():
    assert _shot(False)["dialogue"] == S009
