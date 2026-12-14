"""WP-O prompt consistency (H21, H26, H08 + three WP-A Codex leftovers), all behind blocking_v1.

Flag off: byte-identical compile (the WP-A snapshot test pins it). Flag on: the keyframe and the video prompt agree on
who is in frame, an at-rest director prop insert keeps every hand out, the routed model's cast cap trims a wide with a
WARN, a silent unstaged beat is about the actor its action names, and the in-frame clause is never the solo lock for a
list that is empty or excludes the speaker."""
from __future__ import annotations

import copy
from typing import Any, Dict, List

import blocking_fixture as fx
from muse_studio.core.keyframe_composer import KeyframeComposer
from muse_studio.core.screenplay_compiler import ScreenplayCompiler

A, B, D, K = "CHAR_ANDRE", "CHAR_BRYCE", "CHAR_DEB", "CHAR_KID"
SOLO = ScreenplayCompiler.SOLO_CAST_CLAUSE
REST = "Insert: the watch. Framed tight on the object; no hands, no face in frame."


def _beat(bid: str, chars: List[str], framing: str, speaker: str | None = None, line: str | None = None,
          action: str = "He holds still.", **extra: Any) -> Dict[str, Any]:
    b: Dict[str, Any] = {"beat_id": bid, "chapter_id": "CH01", "location": "LOC_YARD", "characters_present": chars,
                         "framing": framing, "action_summary": action}
    if speaker:
        b.update(speaker=speaker, dialogue=line)
    b.update(extra)
    return b


def _manifest(flag: bool, beats: List[Dict[str, Any]], **rules: Any) -> Dict[str, Any]:
    bible = fx.bible(blocking=flag, extra_rules=rules) if rules else fx.bible(blocking=flag)
    return ScreenplayCompiler.compile_shots(bible, copy.deepcopy(beats), strict_bible=False)


def _compile(flag: bool, beats: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    return {s["beat_id"]: s for s in _manifest(flag, beats)["shots"]}


def _kf(tmp_path, beats: List[Dict[str, Any]]) -> Dict[str, str]:
    project = fx.make_project(tmp_path / "p", blocking=True)
    bible = fx.bible(blocking=True)
    manifest = ScreenplayCompiler.compile_shots(bible, copy.deepcopy(beats), strict_bible=False)
    items = {k.kf_id: k.prompt for k in KeyframeComposer.plan_missing_scene_keyframes(bible, manifest, project)}
    return {s["beat_id"]: items[s["keyframe_key"]] for s in manifest["shots"] if s["keyframe_key"] in items}


# ------------------------------------------------------------------------------------------------ 1. prop at rest
def test_at_rest_prop_insert_keeps_the_hand_out_of_video_and_keyframe(tmp_path):
    beats = [_beat("P1", [A], "Extreme Close-up", action=REST, cutaway_type="prop_insert")]
    on, off = _compile(True, beats)["P1"], _compile(False, beats)["P1"]
    # G09 protects an explicitly untouched insert even with optional blocking disabled.
    assert "The hand settles" not in off["compiled_prompt"]
    assert "No hand, finger or person enters the frame" in off["compiled_prompt"]
    p = on["compiled_prompt"]
    assert on["prop_at_rest"] is True and "showing only the prop, no hands" in p
    assert "The hand settles" not in p and "hovering" not in p and "one hand" not in p and "fingers in focus" not in p
    assert "No hand, finger or person enters the frame" in p and "out of frame for the entire take" in p
    kf_on = _kf(tmp_path, beats)["P1"]
    assert "No hands, no people, no faces in frame" in kf_on
    assert "single hand" not in kf_on and "fingertips hover" not in kf_on and "sleeve" not in kf_on
    assert "Five distinct fingers" not in kf_on


def test_prop_insert_that_does_not_say_no_hands_keeps_the_legacy_hand_wording(tmp_path):
    beats = [_beat("P2", [A], "Extreme Close-up", action="Insert: the watch ticks.", cutaway_type="prop_insert")]
    on = _compile(True, beats)["P2"]
    assert "prop_at_rest" not in on and "The hand settles" in on["compiled_prompt"]
    assert "single hand" in _kf(tmp_path, beats)["P2"]


def test_at_rest_insert_flag_off_is_unchanged_and_staged_inserts_are_not_at_rest():
    beats = [_beat("P1", [A], "Extreme Close-up", action=REST, cutaway_type="prop_insert")]
    assert "prop_at_rest" not in _compile(False, beats)["P1"]
    assert not ScreenplayCompiler.prop_insert_at_rest("prop_insert", {"kind": "source_action"}, REST)
    assert not ScreenplayCompiler.prop_insert_at_rest(None, None, REST)
    assert not ScreenplayCompiler.prop_insert_at_rest("prop_insert", None, "Insert: the watch, no handsome clerk.")


def test_at_rest_key_differs_from_the_legacy_hand_still():
    beats = [_beat("P1", [A], "Extreme Close-up", action=REST, cutaway_type="prop_insert")]
    on, off = _compile(True, beats)["P1"], _compile(False, beats)["P1"]
    assert "rest1" in on["keyframe_key"].split("__") and "rest1" not in off["keyframe_key"].split("__")


# ------------------------------------------------------------------------------------------ 2. in-frame cast order
def test_in_frame_is_the_beat_cast_first_then_the_scene_by_depth():
    beats = [_beat("W1", [A, B, K], "Wide Shot", action="They stand in the yard."),
             _beat("W6", [B], "Wide Shot", action="Bryce turns to the gate.")]
    blk = _compile(True, beats)["W6"]["blocking"]
    in_frame, marks = blk["in_frame"], blk["marks"]
    assert in_frame[0] == B and set(in_frame) == {A, B, K}
    rank = {"front": 0, "mid": 1, "back": 2}
    tail = [rank[marks[c].get("depth", "front")] for c in in_frame[1:]]
    assert tail == sorted(tail)


# ------------------------------------------------------------------------------------------ 3. routed cast cap
class _Cap:
    def __init__(self, n):
        self.max_cast_in_frame = n


def _route(monkeypatch, caps: Dict[Any, int]):
    seen: List[Any] = []

    def fake(provider, model=None):
        seen.append((provider, model))
        if provider not in caps:
            raise KeyError(provider)
        return _Cap(caps[provider])

    monkeypatch.setattr(ScreenplayCompiler, "capability_lookup", staticmethod(fake))
    return seen


def test_cast_cap_trims_a_wide_names_who_was_dropped_and_keeps_the_primary(monkeypatch):
    seen = _route(monkeypatch, {"muse": 2})
    beats = [_beat("W1", [A, B, K], "Wide Shot", action="They stand in the yard.")]
    m = _manifest(True, beats)
    blk = m["shots"][0]["blocking"]
    assert len(blk["in_frame"]) == 2 and blk["cast_cap"] == 2 and blk["cast_dropped"] == [K]
    assert K in blk["off_frame"] and A in blk["in_frame"] and B in blk["in_frame"]
    assert m["shots"][0]["characters_present"] == [A, B]
    warn = [w for w in m["coverage_warnings"] if w.startswith("CAST_CAP_TRIMMED (")]
    assert len(warn) == 1 and "Kid" in warn[0] and "at most 2" in warn[0]
    assert "Kid (" not in m["shots"][0]["compiled_prompt"].split("Blocking")[1]
    assert seen and seen[0][0] == "muse"


def test_cast_cap_is_read_per_route_not_from_a_shared_constant(monkeypatch):
    beats = [_beat("W1", [A, B, K], "Wide Shot", action="They stand in the yard.")]
    _route(monkeypatch, {"muse": 3})
    assert "cast_dropped" not in _compile(True, beats)["W1"]["blocking"]
    _route(monkeypatch, {"muse": 1})
    assert _compile(True, beats)["W1"]["blocking"]["cast_dropped"]
    seen = _route(monkeypatch, {"minimax": 2})
    m = _manifest(True, beats, video_provider="minimax", video_model="hailuo")
    assert m["shots"][0]["blocking"]["cast_cap"] == 2 and seen[-1] == ("minimax", "hailuo")


def test_cast_cap_keeps_a_primary_that_would_fall_outside_the_cap(monkeypatch):
    _route(monkeypatch, {"muse": 2})
    beats = [_beat("W1", [A, B, K], "Wide Shot", K, "Hello.", "They stand.")]
    blk = _compile(True, beats)["W1"]["blocking"]
    assert K in blk["in_frame"] and len(blk["in_frame"]) == 2


def test_no_registry_entry_or_flag_off_means_no_trim(monkeypatch):
    beats = [_beat("W1", [A, B, K], "Wide Shot", action="They stand in the yard.")]
    assert "cast_dropped" not in _compile(True, beats)["W1"]["blocking"]    # the shipped registry has no Muse cap yet
    _route(monkeypatch, {"muse": 1})
    off = _compile(False, beats)["W1"]
    assert "blocking" not in off and off["characters_present"] == [A, B, K]


# ------------------------------------------------------------------------------------ 4. silent subject (H26)
def test_silent_unstaged_beat_is_about_the_actor_the_action_names():
    beats = [_beat("S1", [A, B], "Medium Shot", action="Bryce circles Andre while Andre waits.")]
    on, off = _compile(True, beats)["S1"], _compile(False, beats)["S1"]
    assert off["primary_character_id"] == A                       # legacy: characters_present[0]
    assert on["primary_character_id"] == B
    assert "muscular blond man" in on["compiled_prompt"].split("Subject:")[1].split("[0")[0]


def test_silent_subject_unchanged_for_a_solo_a_speaker_and_an_action_that_names_nobody():
    beats = [_beat("S2", [A], "Medium Shot", action="Andre waits."),
             _beat("S3", [A, B], "Medium Shot", A, "Hi.", "Bryce circles Andre."),
             _beat("S4", [A, B], "Medium Shot", action="They wait by the gate.")]
    on, off = _compile(True, beats), _compile(False, beats)
    for bid in ("S2", "S3", "S4"):
        assert on[bid]["primary_character_id"] == off[bid]["primary_character_id"], bid


# ------------------------------------------------------------------------------ 5(a). off-frame speaker / empty list
def test_off_frame_speaker_names_the_people_in_frame_and_says_the_line_is_off_screen():
    beats = [_beat("X1", [B, K], "Medium Two-Shot", A, "Wait.", "They look at the gate.")]
    s = _compile(True, beats)["X1"]
    assert A not in s["blocking"]["in_frame"]
    p = s["compiled_prompt"]
    assert SOLO not in p and "Bryce (" in p and "Kid (" in p and "mouths closed, no lip movement." in p
    assert "The line is spoken by Andre off screen" in p and "heard from outside the frame" in p
    assert 'verbatim: "Wait."' in p


def test_empty_in_frame_gets_no_person_clause_and_never_the_solo_lock():
    cm = {c["id"]: c for c in fx.bible()["characters"]}
    assert ScreenplayCompiler._inframe_cast_clause(SOLO, {"in_frame": []}, A, cm) == ""
    other = "Keep the prop in frame."
    assert ScreenplayCompiler._inframe_cast_clause(other, {"in_frame": []}, A, cm) == other


def test_speaker_in_frame_is_unchanged_by_wp_o():
    cm = {c["id"]: c for c in fx.bible()["characters"]}
    got = ScreenplayCompiler._inframe_cast_clause(SOLO, {"in_frame": [B, A]}, B, cm, spoken=True)
    assert got.endswith("listens, mouth closed, no lip movement.") and "off screen" not in got
    assert ScreenplayCompiler._inframe_cast_clause(SOLO, {"in_frame": [A]}, A, cm, spoken=True) == SOLO


# ------------------------------------------------------------------------------------ 5(b). listener's own lips
def test_a_listener_whose_own_action_moves_the_lips_loses_the_mouth_closed_line_only():
    cm = {c["id"]: c for c in fx.bible()["characters"]}
    clause = ScreenplayCompiler._inframe_cast_clause(SOLO, {"in_frame": [B, A, K]}, B, cm, spoken=True,
                                                     action_text="Bryce points. Kid whispers to Andre.")
    assert "Andre (" in clause and "listens, mouth closed, no lip movement." in clause
    assert "Also in frame: Kid (" in clause
    assert clause.count("mouth closed") == 1


def test_an_authored_lip_action_of_the_primary_does_not_free_the_listeners():
    cm = {c["id"]: c for c in fx.bible()["characters"]}
    clause = ScreenplayCompiler._inframe_cast_clause(SOLO, {"in_frame": [B, A, K]}, A, cm, spoken=True,
                                                     action_text="Andre parts his lips.")
    assert "listen, mouths closed" in clause and "Also in frame" not in clause


def test_lip_action_end_to_end_in_the_video_prompt():
    beats = [_beat("T1", [B, A, K], "Medium Two-Shot", B, "Leave.", "Bryce points. Kid whispers to Andre.")]
    p = _compile(True, beats)["T1"]["compiled_prompt"]
    assert "Also in frame: Kid" in p and "Andre (" in p and "listens, mouth closed" in p


# ------------------------------------------------------------------------------------ 5(c). group framing label
def test_three_people_turn_two_shot_into_group_shot_in_video_and_keyframe(tmp_path):
    beats = [_beat("T5", [B, A, K], "Medium Two-Shot", B, "Leave.", "Bryce points at the gate.")]
    on, off = _compile(True, beats)["T5"], _compile(False, beats)["T5"]
    assert "Medium Group Shot" in on["compiled_prompt"] and "Two-Shot" not in on["compiled_prompt"]
    assert "Two-Shot" in off["compiled_prompt"] and "Group Shot" not in off["compiled_prompt"]
    kf = _kf(tmp_path, beats)["T5"]
    assert "Medium Group Shot" in kf and "Two-Shot" not in kf
    assert on["framing"] == "Medium Two-Shot"                       # the authored label itself is untouched
    assert "gl1" in on["keyframe_key"].split("__")


def test_two_people_keep_the_two_shot_label():
    beats = [_beat("T6", [B, A], "Medium Two-Shot", B, "Leave.", "Bryce points at the gate.")]
    p = _compile(True, beats)["T6"]["compiled_prompt"]
    assert "Two-Shot" in p and "Group Shot" not in p
    assert ScreenplayCompiler.group_framing_label("two-shot", [A, B, K]) == "group shot"
    assert ScreenplayCompiler.group_framing_label("Wide Shot", [A, B, K]) == "Wide Shot"


# ------------------------------------------------------------------- Codex round 1 (registry field + small fixes)
def test_the_real_registry_schema_carries_max_cast_in_frame(tmp_path, monkeypatch):
    import json
    import film_pipeline.providers.capability as capability
    src = capability.REGISTRY_DIR / "minimax.json"
    data = json.loads(src.read_text(encoding="utf-8"))
    model = data["entries"][0]["model"]
    data["entries"][0]["max_cast_in_frame"] = 2
    folder = tmp_path / "reg"
    folder.mkdir()
    (folder / "minimax.json").write_text(json.dumps(data), encoding="utf-8")
    # cross-package contract (allow-listed in tests/test_m3_import_boundary.py): the host injects the AFP lookup
    monkeypatch.setattr(ScreenplayCompiler, "capability_lookup", staticmethod(capability.get_capability))
    shipped = capability.REGISTRY_DIR
    capability.REGISTRY_DIR = folder
    capability.load_registry.cache_clear()
    try:
        bible = fx.bible(blocking=True, extra_rules={"video_provider": "minimax", "video_model": model})
        assert ScreenplayCompiler.routed_cast_cap(bible) == 2
    finally:
        capability.REGISTRY_DIR = shipped   # restore before anything reloads, so later tests see the shipped registry
        capability.load_registry.cache_clear()
    assert ScreenplayCompiler.routed_cast_cap(bible) is None   # the shipped registry sets no cap: no trim
    monkeypatch.undo()
    assert ScreenplayCompiler.routed_cast_cap(bible) is None   # nothing injected: no registry, no trim


def test_a_cap_trimmed_actor_is_also_out_of_the_video_prompt(monkeypatch):
    _route(monkeypatch, {"muse": 1})
    beats = [_beat("W9", [A, B], "Wide Shot", A, "Hold.", "Andre waits in the yard.")]
    p = _manifest(True, beats)["shots"][0]["compiled_prompt"]
    assert "Both characters" not in p and "Other character" not in p


def test_hearing_or_a_closed_mouth_is_not_a_lip_movement():
    cm = {c["id"]: c for c in fx.bible()["characters"]}
    f = ScreenplayCompiler._lips_move
    assert not f("Kid hears a whisper.", K, cm[K], cm)
    assert not f("Kid keeps his mouth closed.", K, cm[K], cm)
    assert f("Kid whispers to Bryce.", K, cm[K], cm) and f("Kid's lips part.", K, cm[K], cm)


def test_action_subject_prefers_the_longer_name_and_skips_ids_missing_from_the_bible():
    cm = {"A1": {"name": "Alex Smith"}, "A2": {"name": "Alex Jones"}}
    assert ScreenplayCompiler.action_subject("Alex Jones walks in.", ["A1", "A2"], cm) == "A2"
    assert ScreenplayCompiler.action_subject("CHAR_GUEST waits.", ["CHAR_GUEST", "A1"], cm) is None


def test_at_rest_still_keeps_the_authored_prop_and_takes_no_portrait(tmp_path):
    beats = [_beat("P9", [A], "Detail Insert", None, None, "Insert: the watch hangs on its hook. No hands in frame.",
                   cutaway_type="prop_insert")]
    kf = _kf(tmp_path, beats)["P9"]
    assert "hangs on its hook" in kf and "No hands" in kf


def test_off_frame_speaker_gets_no_lip_sync_lines():
    beats = [_beat("X1", [B, K], "Medium Two-Shot", A, "Wait.", "They look at the gate.")]
    for style in ("default", "sixpart"):
        bible = fx.bible(blocking=True)
        s = ScreenplayCompiler.compile_shots(bible, copy.deepcopy(beats), strict_bible=False,
                                             prompt_style=style)["shots"][0]
        p = s["compiled_prompt"]
        for bad in ("clear view of lips", "Speaking directly", "the character says", "Mouth closes cleanly",
                    "Primary speaker", "Subject: "):
            assert bad not in p, (style, bad)
        assert 'Andre, off screen, says verbatim: "Wait."' in p
        assert "Andre speaks from off screen and is never shown." in p
        assert "No one in frame mouths the line." in p
