"""WP-A one in-frame list (H09, H19): with blocking_v1 on, the prompt's cast comes from blocking.in_frame.

The solo clause ("Only this character in frame") is kept only for exactly one person in frame; every other in-frame
character is named as listening, mouth closed. With the flag off the compile is byte-identical (snapshot taken on the
pre-change source)."""
from __future__ import annotations

import copy
import hashlib
import json
from typing import Any, Dict, List

import pytest

import blocking_fixture as fx
from muse_studio.core.screenplay_compiler import ScreenplayCompiler

A, B, D, K = "CHAR_ANDRE", "CHAR_BRYCE", "CHAR_DEB", "CHAR_KID"
SOLO = "Only this character in frame, same cast and wardrobe as the reference."


def _beat(bid: str, chars: List[str], framing: str, speaker: str | None = None, line: str | None = None,
          action: str = "He holds still.") -> Dict[str, Any]:
    b: Dict[str, Any] = {"beat_id": bid, "chapter_id": "CH01", "location": "LOC_YARD", "characters_present": chars,
                         "framing": framing, "action_summary": action}
    if speaker:
        b.update(speaker=speaker, dialogue=line)
    return b


BEATS = [
    _beat("W1", [A, B, K], "Wide Shot", action="They stand in the yard."),
    _beat("D2", [B, A], "Medium Shot", B, "You call this a farm?", "Bryce sneers at Andre."),     # 2 people, no multi keyword
    _beat("D3", [A], "Medium Close-up", A, "It is my farm.", "Andre does not move."),             # one person
    _beat("S4", [A, B], "Close-up", None, None, "Andre waits while Bryce circles him."),          # silent, 2 people
    _beat("T5", [B, A, K], "Medium Two-Shot", B, "Leave.", "Bryce points at the gate."),          # 3 people, two-shot
]


def _compile(flag: bool, beats=None) -> Dict[str, Dict[str, Any]]:
    bible = fx.bible(blocking=flag)
    m = ScreenplayCompiler.compile_shots(bible, copy.deepcopy(beats or BEATS), strict_bible=False)
    return {s["beat_id"]: s for s in m["shots"]}


def test_speaker_and_listener_in_frame_have_no_solo_clause_and_both_are_named():
    s = _compile(True)["D2"]
    assert s["blocking"]["in_frame"] == [B, A]
    p = s["compiled_prompt"]
    assert SOLO not in p
    assert "Andre (" in p and "listens, mouth closed, no lip movement." in p
    assert "Bryce" not in p.split("listens")[0].rsplit(".", 1)[-1]   # the speaker is not the listener
    assert f'verbatim: "You call this a farm?"' in p                 # dialogue text untouched
    assert s["dialogue_timing"] == _compile(False)["D2"]["dialogue_timing"]


def test_single_person_in_frame_keeps_the_solo_clause():
    s = _compile(True)["D3"]
    assert s["blocking"]["in_frame"] == [A]
    assert SOLO in s["compiled_prompt"] and "listen" not in s["compiled_prompt"].split("Sound design")[1]


def test_silent_two_person_beat_names_the_listener_too():
    s = _compile(True)["S4"]
    assert len(s["blocking"]["in_frame"]) == 2 and s["audio_mode"] == "SILENT_ACTION"
    p = s["compiled_prompt"]
    assert SOLO not in p and "Bryce (" in p and "mouth closed" in p


def test_three_people_all_others_listen():
    s = _compile(True)["T5"]
    p = s["compiled_prompt"]
    assert SOLO not in p and "Both characters" not in p and "All characters stay in their locked screen sides" in p
    assert " and " in p.split("Sound design")[1] and "listen, mouths closed, no lip movement." in p


def test_wide_group_shot_names_every_non_primary_in_frame():
    s = _compile(True)["W1"]
    assert len(s["blocking"]["in_frame"]) == 3
    assert SOLO not in s["compiled_prompt"] and "mouths closed" in s["compiled_prompt"]


def test_cast_cap_and_shot_cast_fields_unchanged_by_the_clause():
    on, off = _compile(True), _compile(False)
    for bid in on:
        assert on[bid]["primary_character_id"] == off[bid]["primary_character_id"]
        assert on[bid]["duration_s"] == off[bid]["duration_s"]
        assert on[bid]["dialogue"] == off[bid]["dialogue"]
        assert on[bid]["is_multi_person"] == off[bid]["is_multi_person"]
        assert len(on[bid]["characters_present"]) >= len(off[bid]["characters_present"])


def test_sixpart_style_carries_the_listener_clause_in_characters():
    bible = fx.bible(blocking=True)
    m = ScreenplayCompiler.compile_shots(bible, copy.deepcopy(BEATS), strict_bible=False, prompt_style="sixpart")
    p = {s["beat_id"]: s for s in m["shots"]}["D2"]["compiled_prompt"]
    assert "listens, mouth closed" in p and SOLO not in p


def test_flag_off_prompts_are_byte_identical_to_the_pre_change_source():
    off = _compile(False)
    assert SOLO in off["D2"]["compiled_prompt"] and "listens" not in off["D2"]["compiled_prompt"]
    text = json.dumps({k: v["compiled_prompt"] for k, v in off.items()}, sort_keys=True)
    assert hashlib.sha256(text.encode("utf-8")).hexdigest() == SNAPSHOT_OFF   # taken on HEAD before WP-A


def test_flag_off_never_calls_the_helper(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("in-frame helper ran with blocking_v1 off")

    monkeypatch.setattr(ScreenplayCompiler, "_inframe_cast_clause", boom)
    _compile(False)


@pytest.mark.parametrize("value", ["true", 1])
def test_non_boolean_flag_is_off(value):
    bible = fx.bible(blocking=False, extra_rules={"blocking_v1": value})
    m = ScreenplayCompiler.compile_shots(bible, copy.deepcopy(BEATS), strict_bible=False)
    assert all("blocking" not in s for s in m["shots"])


SNAPSHOT_OFF = "4d4534ad63535ea3b2625fc5d033c0b4bf8b86a9f8289a11e2993c9fbe782d1b"
