"""gap_g1_v1 Q12: character_state emotion_in / emotion_out, carried into the persona cue of later beats."""

import json

import causal_fixture as cf
from muse_studio.core import causal_state as cs
from muse_studio.core import gap_g1 as g1
from muse_studio.core import preprod_director as pd
from muse_studio.core.screenplay_compiler import ScreenplayCompiler
from muse_studio.tests.test_wp_mf_preprod_director import _finished, _state

BEHAVIOUR = "goes still, jaw tight, never shouts"


def _beats3():
    return [{"beat_id": "B1", "chapter_id": "CH01"}, {"beat_id": "B2", "chapter_id": "CH01"},
            {"beat_id": "B3", "chapter_id": "CH01"}, {"beat_id": "B4", "chapter_id": "CH02"}]


def _carry(state):
    return g1.emotion_carry({"characters": [{"id": "CHAR_A", "character_state": state}]}, _beats3())


def test_emotion_out_carries_until_another_window_sets_one():
    carry = _carry({"B1": {"emotion_in": "calm", "emotion_out": "anger"}, "B3": {"emotion_in": "fear"}})
    assert [carry.get((b, "CHAR_A")) for b in ("B1", "B2", "B3", "B4")] == ["calm", "anger", "fear", "anger"]


def test_a_chapter_window_resets_at_the_chapters_first_beat():
    carry = _carry({"B1": {"emotion_out": "anger"}, "CH02": {"emotion_in": "relief", "emotion_out": "relief"}})
    assert [carry.get((b, "CHAR_A")) for b in ("B1", "B2", "B3", "B4")] == [None, "anger", "anger", "relief"]


def test_cue_uses_the_emotion_line_else_names_the_emotion():
    char = {"emotion_line": f"anger: {BEHAVIOUR}"}
    carry = {("B2", "CHAR_A"): "anger", ("B3", "CHAR_A"): "grief"}
    assert g1.carried_cue(carry, "B2", "CHAR_A", char) == BEHAVIOUR
    assert g1.carried_cue(carry, "B3", "CHAR_A", char) == "carrying grief"
    assert g1.carried_cue(carry, "B1", "CHAR_A", char) == ""


def test_character_state_op_takes_emotion_attrs_only_with_the_flag(tmp_path):
    P, _, _ = _finished(tmp_path, flag=False)
    beats, bible, segs = _state(P)
    op = {"op": "character_state", "character_id": "CHAR_ANDRE", "window": beats[0]["beat_id"],
          "attrs": {"emotion_in": "calm", "emotion_out": "anger"}}
    _, _, _, errs = pd.apply_ops(bible, beats, [op], segs, open_keys={})
    assert errs and "character_state attrs" in errs[0]
    bible["world_rules"]["gap_g1_v1"] = True
    nb, _, _, errs = pd.apply_ops(bible, beats, [op], segs, open_keys={})
    assert errs == []
    andre = next(c for c in nb["characters"] if c["id"] == "CHAR_ANDRE")
    assert andre["character_state"][beats[0]["beat_id"]]["emotion_out"] == "anger"


def _compile(tmp_path, name, *, flag=True, performance=None, emotion="anger"):
    beats = cf.beats()
    if performance:
        beats[3]["performance"] = performance
    rules = {"persona_v1": True, **({"gap_g1_v1": True} if flag else {})}
    p = cf.make_project(tmp_path / name, extra_rules=rules, beats_doc=beats)
    bible = json.loads((p / "story_bible.json").read_text(encoding="utf-8"))
    andre = next(c for c in bible["characters"] if c["id"] == "CHAR_ANDRE")
    andre["emotion_line"] = f"anger: {BEHAVIOUR}"
    andre["character_state"] = {"B1": {"emotion_out": emotion}}
    (p / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    _, _, manifest = ScreenplayCompiler.compile_project_dir(p)
    return {s["beat_id"]: s for s in manifest["shots"]}


def test_a_later_beat_is_acted_in_the_carried_emotion(tmp_path):
    on = _compile(tmp_path, "on")
    assert on["B4"]["primary_character_id"] == "CHAR_ANDRE"
    assert f"Performance: {BEHAVIOUR}." in on["B4"]["compiled_prompt"]
    off = _compile(tmp_path, "off", flag=False)
    assert BEHAVIOUR not in off["B4"]["compiled_prompt"]


def test_an_authored_performance_wins_over_the_carried_emotion(tmp_path):
    by = _compile(tmp_path, "p", performance="taps the post twice")
    assert "Performance: taps the post twice." in by["B4"]["compiled_prompt"]
    assert BEHAVIOUR not in by["B4"]["compiled_prompt"]


def test_an_emotion_without_a_line_is_still_carried(tmp_path):
    by = _compile(tmp_path, "g", emotion="grief")
    assert "Performance: carrying grief." in by["B4"]["compiled_prompt"]


def _compile_toned(tmp_path, name, *, rules, emotion=None):
    """B4: tone text says "calm" while Andre carries anger from B1."""
    beats = cf.beats()
    beats[3]["subtext"] = "calm on the surface"
    if emotion:
        beats[3]["emotion"] = emotion
    p = cf.make_project(tmp_path / name, extra_rules={"gap_g1_v1": True, **rules}, beats_doc=beats)
    bible = json.loads((p / "story_bible.json").read_text(encoding="utf-8"))
    andre = next(c for c in bible["characters"] if c["id"] == "CHAR_ANDRE")
    andre["emotion_line"] = f"anger: {BEHAVIOUR}\ncalm: breathes slowly"
    andre["character_state"] = {"B1": {"emotion_out": "anger"}}
    (p / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    _, _, manifest = ScreenplayCompiler.compile_project_dir(p)
    return next(s for s in manifest["shots"] if s["beat_id"] == "B4")["compiled_prompt"]


def test_the_carried_emotion_wins_over_a_tone_text_cue(tmp_path):
    prompt = _compile_toned(tmp_path, "t", rules={"persona_v1": True})
    assert f"Performance: {BEHAVIOUR}." in prompt and "breathes slowly" not in prompt


def test_the_beats_own_emotion_wins_over_the_carried_one(tmp_path):
    prompt = _compile_toned(tmp_path, "own", rules={"persona_v1": True, "craft_s2_v1": True}, emotion="calm")
    assert "Performance: breathes slowly." in prompt and BEHAVIOUR not in prompt


def test_the_causal_ledger_ignores_the_emotion_keys():
    bible = cf.bible(causal=True, extra_rules={"character_state_v1": True, "gap_g1_v1": True})
    andre = next(c for c in bible["characters"] if c["id"] == "CHAR_ANDRE")
    andre["character_state"] = {"B1": {"emotion_in": "calm", "emotion_out": "anger"}}
    res = cs.resolve(bible, cf.beats(), ScreenplayCompiler._match_window_key)
    assert not any("emotion" in k for row in res for k in {**row["state_in"], **row["state_out"]})
