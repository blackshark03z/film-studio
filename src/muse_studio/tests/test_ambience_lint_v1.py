"""``ambience_lint_v1``: the ambience of a dialogue shot names no human voice (AP1 S522 / S523 spoke "shouted counts"),
and a PHONE / OFFSCREEN addressee or an off-screen speaker sets the sound perspective. Offline compile only."""
import copy

import blocking_fixture as fx
import pytest
from muse_studio.core import ambience_lint
from muse_studio.core.screenplay_compiler import ScreenplayCompiler

ACADEMY = "mat thuds, kicks on pads, shouted counts, air conditioning hum"   # AP1 academy, before the hand fix
CLEANED = "mat thuds, kicks on pads, air conditioning hum"
LINE = "Well, well, look who finally showed up."


def _beat(**extra):
    return {"beat_id": "B1", "chapter_id": "CH01", "location": "LOC_YARD", "scene_id": "S1",
            "characters_present": ["CHAR_ANDRE"], "framing": "Medium Shot", "action_summary": "Andre looks up.",
            "speaker": "Andre", "dialogue": LINE, **extra}


def _compile(beat, *, flag=True, ambient=ACADEMY, style="default", **rules):
    if flag is not None:
        rules["ambience_lint_v1"] = flag
    bible = fx.bible(extra_rules=rules)
    for loc in bible["locations"].values() if isinstance(bible["locations"], dict) else bible["locations"]:
        loc["ambient_sound"] = ambient
    manifest = ScreenplayCompiler.compile_shots(bible, copy.deepcopy([beat]), strict_bible=False, prompt_style=style)
    return manifest["shots"][0]["compiled_prompt"], manifest


def _warnings(manifest):
    return [w for w in manifest.get("coverage_warnings") or [] if "AMBIENCE_VOCAL_REMOVED" in str(w)]


@pytest.mark.parametrize("style", ["default", "sixpart"])
def test_the_dialogue_prompt_loses_the_vocal_ambience_item(style):
    prompt, manifest = _compile(_beat(), style=style)
    assert CLEANED in prompt and "shouted" not in prompt
    assert LINE in prompt
    assert len(_warnings(manifest)) == 1 and "'shouted counts'" in str(_warnings(manifest)[0])


@pytest.mark.parametrize("style", ["default", "sixpart"])
@pytest.mark.parametrize("value", [None, False, "true", 1])
def test_flag_off_the_prompt_is_unchanged(style, value):
    off, manifest = _compile(_beat(addressee="PHONE:CHAR_BRYCE"), flag=value, style=style)
    base, _ = _compile(_beat(addressee="PHONE:CHAR_BRYCE"), flag=None, style=style)
    assert off == base and f"{ACADEMY}, no background music." in off
    assert "phone call" not in off and not _warnings(manifest)


def test_a_clean_ambience_changes_nothing_with_the_flag_on():
    clean = "muffled mat thuds and pad kicks from the far end of the room, air conditioning hum, no voices"
    on, manifest = _compile(_beat(), ambient=clean)
    off, _ = _compile(_beat(), ambient=clean, flag=None)
    assert on == off and not _warnings(manifest)


def test_a_silent_shot_keeps_its_ambience():
    beat = _beat()
    del beat["dialogue"], beat["speaker"]
    on, manifest = _compile(beat)
    off, _ = _compile(beat, flag=None)
    assert on == off and "shouted counts" in on and not _warnings(manifest)


@pytest.mark.parametrize("addressee,sentence", [
    ("PHONE:CHAR_BRYCE", ambience_lint.PHONE_SPOKEN),
    ("OFFSCREEN:the referee", ambience_lint.TO_OFF_SCREEN),
])
@pytest.mark.parametrize("style", ["default", "sixpart"])
def test_the_addressee_tag_adds_the_sound_perspective(addressee, sentence, style):
    prompt, _ = _compile(_beat(addressee=addressee), style=style)
    assert f"{CLEANED}, no background music. {sentence}" in prompt


def test_a_contract_addressee_tag_counts_too():
    prompt, _ = _compile(_beat(contract={"addressee": "PHONE:CHAR_BRYCE"}))
    assert ambience_lint.PHONE_SPOKEN in prompt


@pytest.mark.parametrize("addressee", [None, "CHAR_BRYCE", "CROWD", "SELF", "Andre off screen-right"])
def test_an_ordinary_line_gets_no_perspective_sentence(addressee):
    prompt, _ = _compile(_beat(**({"addressee": addressee} if addressee else {})))
    for sentence in (ambience_lint.PHONE_SPOKEN, ambience_lint.PHONE_HEARD, ambience_lint.OFF_SCREEN,
                     ambience_lint.TO_OFF_SCREEN):
        assert sentence not in prompt


@pytest.mark.parametrize("addressee,off_screen,expected", [
    ("PHONE:CHAR_A", True, ambience_lint.PHONE_HEARD),       # the voice comes out of the phone A holds in frame
    ("PHONE:CHAR_OUT", True, ambience_lint.OFF_SCREEN),      # nobody in frame holds the phone
    ("PHONE:the bank", True, ambience_lint.OFF_SCREEN),
    ("PHONE:CHAR_A", False, ambience_lint.PHONE_SPOKEN),
    ("CHAR_A", True, ambience_lint.OFF_SCREEN),
    ("OFFSCREEN:CHAR_A", True, ambience_lint.OFF_SCREEN),
    ("OFFSCREEN:CHAR_A", False, ambience_lint.TO_OFF_SCREEN),
    (None, False, ""),
])
def test_perspective_table(addressee, off_screen, expected):
    assert ambience_lint.perspective(addressee, off_screen, ["CHAR_A"]) == expected


def test_the_off_screen_phone_voice_agrees_with_the_off_screen_clause():
    assert "outside the frame" in ambience_lint.PHONE_HEARD and "phone speaker" in ambience_lint.PHONE_HEARD


@pytest.mark.parametrize("addressee,sentence", [
    (None, ambience_lint.OFF_SCREEN), ("PHONE:CHAR_BRYCE", ambience_lint.PHONE_HEARD),
])
@pytest.mark.parametrize("style", ["default", "sixpart"])
def test_an_off_screen_speaker_sets_the_perspective(addressee, sentence, style):
    # blocking_v1: Andre speaks a two-shot of Bryce and the kid, so the voice has no face in the picture
    beat = _beat(characters_present=["CHAR_BRYCE", "CHAR_KID"], framing="Medium Two-Shot",
                 **({"addressee": addressee} if addressee else {}))
    prompt, _ = _compile(beat, blocking_v1=True, style=style)
    assert "Andre speaks from off screen and is never shown." in prompt
    assert f"{CLEANED}, no background music. {sentence}" in prompt


@pytest.mark.parametrize("item", [
    "a radio murmur", "murmur of students", "children laughing", "a distant PA voice", "dense crowd roar in a barn",
    "murmuring congregation", "gallery murmur", "a man counting reps", "someone calling out", "a TV in the next room",
    "people chatting", "hushed voices", "babble of voices", "low hubbub of the market", "mumbling from the next table",
    "jeers from the stands", "gym banter", "hawkers calling", "people arguing", "a muffled argument next door",
    "a coach barking orders", "orders barked across the yard", "a podcast playing", "documentary narration",
    "a post-match interview", "a man whispering from the trees", "people singing from the river boat",
    "a man humming", "playground noise", "children's voices",
])
def test_vocal_items_are_dropped(item):
    cleaned, dropped = ambience_lint.lint(f"chain creak, {item}, a fan")
    assert dropped == [item] and cleaned == "chain creak, a fan"


@pytest.mark.parametrize("ambient", [
    "birdsong, light wind through soybean leaves, distant tractor idle",
    "birds singing, whispering wind, murmur of the stream, insect chatter",
    "old radio static, engine roar, loudspeaker hum, a PA hum, bag impacts",
    "leather thuds, chain creak, breath, crickets outside, a distant dog bark",
    "air conditioning hum with no voices or chatter",
    "fuel pump click, road traffic passing, a store door bell",
    "pigs grunting, grunting hogs, a babbling brook",
    "singing bowls, a singing saw, a barking dog",
    "audience chairs creaking, children's footsteps, crowd shoes on bleachers, audience applause",
    "radio crackle, a radio crackling",
    "no human voices, no background chatter, without any audible conversation",
])
def test_non_vocal_ambience_is_returned_unchanged(ambient):
    assert ambience_lint.lint(ambient) == (ambient, [])


def test_nothing_left_falls_back_to_a_neutral_tone():
    assert ambience_lint.lint("crowd chanting")[0] == ambience_lint.NEUTRAL_AMBIENCE
    assert ambience_lint.lint("no voices, crowd noise")[0] == f"{ambience_lint.NEUTRAL_AMBIENCE}, no voices"


@pytest.mark.parametrize("ambient", [
    "murmur from the stream, crickets", "no intelligible speech", "without any additional voices",
    "no discernible chatter, wind",
])
def test_round_two_non_vocal_and_negated_items_stay(ambient):
    assert ambience_lint.lint(ambient) == (ambient, [])


def test_a_named_person_still_voices_a_nature_phrase():
    assert ambience_lint.lint("a man whispering from the trees, crickets") == ("crickets", ["a man whispering from the trees"])
