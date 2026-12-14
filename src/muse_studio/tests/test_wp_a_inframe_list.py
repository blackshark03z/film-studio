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


def test_only_the_prompt_text_changes_not_cast_keys_dialogue_or_timing(monkeypatch):
    on = _compile(True)
    monkeypatch.setattr(ScreenplayCompiler, "_inframe_cast_clause", classmethod(lambda cls, clause, *a, **k: clause))
    base = _compile(True)   # same flag-on compile with the helper switched off
    for bid in on:
        assert {k: v for k, v in on[bid].items() if k != "compiled_prompt"} ==                {k: v for k, v in base[bid].items() if k != "compiled_prompt"}, bid
    assert on["D2"]["compiled_prompt"] != base["D2"]["compiled_prompt"]


def test_in_frame_not_the_beat_cast_is_the_source():
    beats = BEATS[:1] + [_beat("W6", [B], "Wide Shot", action="Bryce turns to the gate.")]
    s = _compile(True, beats)["W6"]
    assert s["blocking"]["in_frame"][0] == B and set(s["blocking"]["in_frame"]) == {A, B, K}
    p = s["compiled_prompt"]
    assert "Andre (" in p and "Kid (" in p and SOLO not in p      # present in the scene, not in the beat's own cast


def test_authored_mouth_action_belongs_to_the_primary_listeners_stay_closed():
    beats = [_beat("M1", [B, A, K], "Medium Two-Shot", A, "Go.", "Andre parts his lips.")]
    p = _compile(True, beats)["M1"]["compiled_prompt"]
    assert "listen, mouths closed, no lip movement." in p and "without speaking" not in p


def test_clause_does_not_freeze_positions_and_dedups_ids():
    p = _compile(True)["S4"]["compiled_prompt"]
    assert "keeps the positions" not in p and "Show only the people in this shot" in p
    cm = {c["id"]: c for c in fx.bible()["characters"]}
    dup = ScreenplayCompiler._inframe_cast_clause(SOLO, {"in_frame": [A, B, B]}, A, cm)
    assert dup.count("Bryce") == 1 and "listens, mouth closed" in dup
    assert ScreenplayCompiler._inframe_cast_clause(SOLO, {"in_frame": [A]}, A, cm) == SOLO


def test_primary_outside_in_frame_or_empty_in_frame_never_emits_the_solo_clause():
    """WP-O (a) replaced the WP-A "leave the legacy clause" rule: the solo lock is never true for these lists."""
    cm = {c["id"]: c for c in fx.bible()["characters"]}
    assert ScreenplayCompiler._inframe_cast_clause(SOLO, {"in_frame": []}, A, cm) == ""      # an insert: no person clause
    for frame in ([B], [B, K]):
        got = ScreenplayCompiler._inframe_cast_clause(SOLO, {"in_frame": frame}, A, cm)
        assert SOLO not in got and "Bryce (" in got and "mouth" in got
    got = ScreenplayCompiler._inframe_cast_clause(SOLO, {"in_frame": [A, B]}, None, cm)   # nobody speaks: both named
    assert SOLO not in got and "Andre (" in got and "Bryce (" in got and "off screen" not in got
    # end to end: the speaker is not in the beat's cast / an insert has nobody in frame
    beats = [_beat("X1", [B, K], "Medium Two-Shot", A, "Wait.", "They look at the gate."),
             _beat("X2", [A], "Detail Insert", None, None, "The watch ticks.")]
    on, off = _compile(True, beats), _compile(False, beats)
    assert SOLO not in on["X1"]["compiled_prompt"] and "off screen" in on["X1"]["compiled_prompt"]
    assert on["X2"]["blocking"]["in_frame"] == [] and SOLO not in on["X2"]["compiled_prompt"]


def _kf_prompts(tmp_path, beats):
    from muse_studio.core.keyframe_composer import KeyframeComposer
    project = fx.make_project(tmp_path / "p", blocking=True)
    bible = fx.bible(blocking=True)
    manifest = ScreenplayCompiler.compile_shots(bible, copy.deepcopy(beats), strict_bible=False)
    kfs = KeyframeComposer.plan_missing_scene_keyframes(bible, manifest, project)
    return manifest, kfs


def test_keyframe_draws_the_same_people_the_video_names(tmp_path):
    manifest, kfs = _kf_prompts(tmp_path, [BEATS[1], BEATS[4]])
    prompts = {k.prompt for k in kfs}
    assert len(kfs) == 2
    by_beat = {s["beat_id"]: s for s in manifest["shots"]}
    assert "listens" in by_beat["D2"]["compiled_prompt"] and "listen," in by_beat["T5"]["compiled_prompt"]
    joined = "\n".join(prompts)
    assert "Single character matching the reference image exactly" not in joined    # D2: two in frame
    assert "Two characters in frame facing each other" not in joined                # T5: three in frame
    assert joined.count("Group shot, 2 people") == 1 and joined.count("Group shot, 3 people") == 1
    assert "brown buzz cut" in joined   # the third in-frame person (the video names Kid) is drawn too


def test_keyframe_keeps_legacy_subject_for_one_person_and_a_clean_pair(tmp_path):
    clean_pair = _beat("P1", [A, B], "Two-Shot", A, "Hi.", "They face off.")
    manifest, kfs = _kf_prompts(tmp_path, [BEATS[2], clean_pair])
    joined = "\n".join(k.prompt for k in kfs)
    assert "Single character matching the reference image exactly" in joined
    assert "Two characters in frame facing each other" in joined and "Group shot" not in joined


def test_keyframe_key_changes_only_where_the_keyframe_subject_changes():
    on = _compile(True)
    assert "ig1" in on["D2"]["keyframe_key"].split("__")
    assert "ig1" in on["T5"]["keyframe_key"].split("__")
    for bid in ("D3", "W1"):                       # one person / wide group: subject unchanged, key unchanged
        assert "ig1" not in on[bid]["keyframe_key"].split("__")
    off = _compile(False)
    assert all("ig1" not in s["keyframe_key"].split("__") for s in off.values())


def test_group_subject_names_a_duplicate_id_once(tmp_path):
    beat = _beat("DUP", [A, B, B], "Medium Shot", A, "Hi.", "He nods.")
    _, kfs = _kf_prompts(tmp_path, [beat])
    joined = "\n".join(k.prompt for k in kfs)
    assert "Group shot, 2 people" in joined


def test_keyframe_legacy_when_primary_not_in_frame(tmp_path):
    beat = _beat("X1", [B, K], "Medium Two-Shot", A, "Wait.", "They look at the gate.")
    _, kfs = _kf_prompts(tmp_path, [beat])
    assert "Group shot" not in "\n".join(k.prompt for k in kfs)


def test_sixpart_style_carries_the_listener_clause_in_characters():
    bible = fx.bible(blocking=True)
    m = ScreenplayCompiler.compile_shots(bible, copy.deepcopy(BEATS), strict_bible=False, prompt_style="sixpart")
    p = {s["beat_id"]: s for s in m["shots"]}["D2"]["compiled_prompt"]
    assert "listens, mouth closed" in p and SOLO not in p


def test_flag_off_prompts_are_byte_identical_to_the_pre_change_source():
    off = _compile(False)
    assert SOLO in off["D2"]["compiled_prompt"] and "listens" not in off["D2"]["compiled_prompt"]
    prompts = {k: v["compiled_prompt"] for k, v in off.items()}
    # The pre-WP-A fixture had a double stop at this single dialogue join.
    join = "faded plaid work shirt. [0-0.5s]"
    assert prompts["T5"].count(join) == 1
    prompts["T5"] = prompts["T5"].replace(join, "faded plaid work shirt.. [0-0.5s]")
    text = json.dumps(prompts, sort_keys=True)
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
