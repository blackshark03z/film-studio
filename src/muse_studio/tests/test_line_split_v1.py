"""line_split_v1: a line too long for one clip is split in the director pass; the rest plays over the listener."""

import copy
import json

import pytest

from muse_studio.core import director_wiring
from muse_studio.core.director_pass import DirectorPassConfig, run_director_pass
from muse_studio.core.screenplay_compiler import ScreenplayCompiler

# one sentence, 30 words, over the 8.5 s speech capacity of a 10 s clip
LONG_SENTENCE = ("I need you to take the ledger from the drawer, walk it down to the clerk before noon, and tell nobody "
                 "on this floor that I was ever here today.")
FIRST_SENTENCE = "I took the money from the safe last night and I have not slept since then."
SECOND_SENTENCE = "You are the only person in this building who can help me return it before the audit."
TWO_SENTENCES = f"{FIRST_SENTENCE} {SECOND_SENTENCE}"


def _bible(flag=True, **rules):
    bible = {
        "characters": [
            {"id": "CHAR_ANNA", "name": "Anna Reyes", "look_verbatim": "Anna wears a navy uniform.",
             "voice_profile": "low dry alto", "axis_gaze": "looking screen-right"},
            {"id": "CHAR_IVAN", "name": "Ivan Petrov", "look_verbatim": "Ivan wears a gray jacket.",
             "voice_profile": "warm tenor", "axis_gaze": "looking screen-left"},
        ],
        "locations": [{"id": "LOC_OFFICE", "name": "Office", "look_verbatim": "A small office with a walnut desk.",
                       "lighting_mood": "flat noon light"}],
        "props_ledger": [],
        "world_rules": dict(rules),
    }
    if flag is not None:
        bible["world_rules"]["line_split_v1"] = flag
    return bible


def _beat(i, action, *, chars=("CHAR_ANNA", "CHAR_IVAN"), speaker=None, line=None, framing="Medium Shot", **extra):
    b = {
        "beat_id": f"B{i}", "shot_id": f"S{i}", "order": i, "chapter_id": "CH01", "scene_id": "SC01",
        "location": "LOC_OFFICE", "characters_present": list(chars), "speaker": speaker, "dialogue": line,
        "framing": framing, "lens_mm": 50, "action_summary": action, "source_start_s": float(i),
        "source_end_s": float(i) + 1,
    }
    b.update(extra)
    return b


def _beats(line, **extra):
    return [
        _beat(1, "Anna and Ivan stand by the walnut desk.", framing="Wide Shot"),
        _beat(2, "Anna leans toward Ivan.", speaker="Anna Reyes", line=line, addressee="CHAR_IVAN", **extra),
        _beat(3, "Ivan closes the drawer."),
    ]


def _pass(beats, bible, **cfg):
    return run_director_pass(beats, bible, DirectorPassConfig(**cfg))


def _by_id(report):
    return {b["beat_id"]: b for b in report["beats"]}


def _fits(text, clip_s=10.0):
    return ScreenplayCompiler.estimate_dialogue_timing(text, clip_s)["status"] == "FITS"


def _split_rows(report):
    return [a for a in report["added"] if a["class"] == "line_split"]


@pytest.mark.parametrize("flag", [None, False, "true", 1])
def test_flag_off_leaves_the_pass_and_the_input_hash_unchanged(flag):
    base = _pass(_beats(LONG_SENTENCE), _bible(None))
    report = _pass(_beats(LONG_SENTENCE), _bible(flag))
    assert json.dumps(report, sort_keys=True) == json.dumps(base, sort_keys=True)
    assert _by_id(report)["B2"]["dialogue"] == LONG_SENTENCE
    assert "line_split" not in _by_id(report)["B2"] and not _split_rows(report)
    assert director_wiring.inputs_sha256(_bible(flag)) == director_wiring.inputs_sha256(_bible(None))
    assert director_wiring.inputs_sha256(_bible(True)) != director_wiring.inputs_sha256(_bible(None))


def test_thirty_word_sentence_is_cut_at_a_comma_and_the_rest_plays_over_the_listener():
    assert len(LONG_SENTENCE.split()) == 30 and not _fits(LONG_SENTENCE)
    report = _pass(_beats(LONG_SENTENCE), _bible())
    ids = [b["beat_id"] for b in report["beats"]]
    assert ids[ids.index("B2") + 1] == "B2__dp_split1"
    head, tail = _by_id(report)["B2"], _by_id(report)["B2__dp_split1"]
    assert head["dialogue"].endswith("before noon,") and _fits(head["dialogue"]) and _fits(tail["dialogue"])
    assert f"{head['dialogue']} {tail['dialogue']}" == LONG_SENTENCE
    assert head["line_split"] == {"full_dialogue": LONG_SENTENCE, "parts": 2}
    assert head["framing"] == "Medium Shot" and head["characters_present"] == ["CHAR_ANNA", "CHAR_IVAN"]
    assert tail["speaker"] == "Anna Reyes" and tail["on_camera_listener"] == "CHAR_IVAN"
    assert tail["addressee"] == "CHAR_IVAN" and tail["characters_present"] == ["CHAR_IVAN"]
    assert tail["framing"] == "Medium Shot" and "without speaking" in tail["action_summary"]
    assert tail["director_pass"]["class"] == "line_split" and tail["director_pass"]["new_dialogue"] is False
    assert "target_trim_duration_s" not in tail and "duration_s" not in tail and "cutaway_type" not in tail
    assert [a["beat_id"] for a in _split_rows(report)] == ["B2__dp_split1"]
    assert [b["order"] for b in report["beats"]] == list(range(1, len(report["beats"]) + 1))
    positions = [ids.index(a["beat_id"]) for a in report["added"]]
    assert positions == sorted(positions)


def test_two_sentences_split_at_the_sentence_boundary():
    assert _fits(FIRST_SENTENCE) and _fits(SECOND_SENTENCE) and not _fits(TWO_SENTENCES)
    beats = _beats(TWO_SENTENCES, wardrobe_override="a torn raincoat", subtext="ashamed", gaze="looking at the safe")
    got = _by_id(_pass(beats, _bible()))
    assert got["B2"]["dialogue"] == FIRST_SENTENCE
    tail = got["B2__dp_split1"]
    assert tail["dialogue"] == SECOND_SENTENCE and tail["subtext"] == "ashamed"
    assert "wardrobe_override" not in tail and "gaze" not in tail   # both belong to the speaker
    assert "B2__dp_split2" not in got


def test_a_rebuild_over_its_own_output_gives_the_same_list_and_flag_off_restores_the_line():
    first = _pass(_beats(LONG_SENTENCE), _bible())
    sources = [b for b in first["beats"] if not (b.get("director_pass") or {}).get("inserted")]
    again = _pass(copy.deepcopy(sources), _bible())
    assert again["beats"] == first["beats"]
    off = _pass(copy.deepcopy(sources), _bible(False))
    assert _by_id(off)["B2"]["dialogue"] == LONG_SENTENCE and "line_split" not in _by_id(off)["B2"]
    assert not any("__dp_split" in b["beat_id"] for b in off["beats"])


def test_a_beat_with_a_take_is_never_newly_split_and_a_split_one_stays_split():
    left = _pass(_beats(LONG_SENTENCE), _bible(), take_beat_ids=frozenset({"B2"}))
    assert _by_id(left)["B2"]["dialogue"] == LONG_SENTENCE and not _split_rows(left)
    assert any(r["class"] == "line_split" and r["anchor_beat_id"] == "B2" for r in left["rejected"])
    first = _pass(_beats(LONG_SENTENCE), _bible())
    sources = [b for b in first["beats"] if not (b.get("director_pass") or {}).get("inserted")]
    kept = _pass(sources, _bible(False), take_beat_ids=frozenset({"B2"}))
    assert _by_id(kept)["B2"] == _by_id(first)["B2"] and "B2__dp_split1" in _by_id(kept)


def test_the_split_is_not_dropped_by_the_fill_cap():
    got = _by_id(_pass(_beats(LONG_SENTENCE), _bible(), max_fill_ratio=0.0))
    assert "B2__dp_split1" in got


@pytest.mark.parametrize("extra", [
    {"chars": ("CHAR_ANNA",), "addressee": None},                    # alone, spoken to no one
    {"addressee": "PHONE:Ivan"},                                       # remote line
])
def test_without_an_on_screen_listener_the_speaker_goes_on_and_is_not_framed_tighter(extra):
    beats = _beats(LONG_SENTENCE)
    beats[1].update(framing="Close-up", characters_present=list(extra.get("chars", ("CHAR_ANNA",))),
                    addressee=extra["addressee"])
    got = _by_id(_pass(beats, _bible(addressee_v1=True), adjust_framing=False))
    tail = got["B2__dp_split1"]
    assert "on_camera_listener" not in tail and tail["framing"] == "Medium Shot"
    assert tail["characters_present"] == got["B2"]["characters_present"] and tail["speaker"] == "Anna Reyes"
    assert f"{got['B2']['dialogue']} {tail['dialogue']}" == LONG_SENTENCE


def test_the_first_part_leaves_room_for_the_business_before_the_line():
    beats = _beats(TWO_SENTENCES, pre_action="Anna shuts the safe.", pre_action_s=4.0)
    got = _by_id(run_director_pass(beats, _bible(), DirectorPassConfig.for_request_10s()))
    parts = [got[k]["dialogue"] for k in sorted(got) if k == "B2" or k.startswith("B2__dp_split")]
    assert _fits(parts[0], 6.0) and all(_fits(p) for p in parts[1:])
    assert " ".join(parts) == TWO_SENTENCES and len(parts) >= 3
    assert all("pre_action" not in got[k] for k in got if k.startswith("B2__dp_split"))


def test_wiring_splits_a_still_only_beat_and_refuses_to_reword_an_approved_part():
    bible, beats = _bible(), _beats(LONG_SENTENCE)
    first = director_wiring.direct(bible, copy.deepcopy(beats), {"B2": "still bound to S2"})
    assert "B2__dp_split1" in _by_id(first)
    frozen = {"B2": "still bound to S2", "B2__dp_split1": "fill still bound to S2__dp_split1"}
    again = director_wiring.direct(bible, copy.deepcopy(beats), frozen, first["beats"])
    assert again["beats"] == first["beats"]
    stale = copy.deepcopy(first["beats"])
    next(b for b in stale if b["beat_id"] == "B2__dp_split1")["dialogue"] = "Something else entirely."
    with pytest.raises(director_wiring.DirectorPassError, match="splits the line differently"):
        director_wiring.direct(bible, copy.deepcopy(beats), frozen, stale)
    with pytest.raises(director_wiring.DirectorPassError, match="drops fill"):
        director_wiring.direct(_bible(False), copy.deepcopy(beats), frozen, first["beats"])


def test_a_flag_change_never_keeps_an_approved_split_part_it_no_longer_plans():
    """Only the flags changed (same source beats): a dropped fill is kept next to its anchor, but a split part carries
    words of its anchor's line, so it is never put back: the refusal names it and the flag to turn back."""
    bible, beats = _bible(), _beats(LONG_SENTENCE)
    first = director_wiring.direct(bible, copy.deepcopy(beats), {"B2": "still bound to S2"})
    frozen = {"B2": "still bound to S2", "B2__dp_split1": "fill still bound to S2__dp_split1"}
    with pytest.raises(director_wiring.DirectorPassError, match="drops fill") as exc:
        director_wiring.direct(_bible(False), copy.deepcopy(beats), frozen, first["beats"], source_same=True)
    assert "B2__dp_split1 (line_split after B2; fill still bound to S2__dp_split1)" in str(exc.value)
    assert "turn the changed flag(s) back off" in str(exc.value)


def test_wiring_leaves_a_beat_with_a_take_whole():
    report = director_wiring.direct(_bible(), _beats(LONG_SENTENCE), {"B2": "take recorded for S2"})
    assert _by_id(report)["B2"]["dialogue"] == LONG_SENTENCE and "B2__dp_split1" not in _by_id(report)


def _compile(beats, bible, **kw):
    bible = copy.deepcopy(bible)
    for c in bible["characters"]:
        c["anchor_image"] = c["id"].lower() + ".png"
    manifest = ScreenplayCompiler.compile_shots(bible, copy.deepcopy(beats), **kw)
    return manifest, {s["beat_id"]: s for s in manifest["shots"]}


@pytest.mark.parametrize("prompt_style", ["default", "sixpart"])
@pytest.mark.parametrize("rules", [
    {}, {"blocking_v1": True}, {"addressee_v1": True}, {"blocking_v1": True, "addressee_v1": True, "persona_v1": True},
])
def test_the_listener_is_drawn_while_the_speaker_voice_finishes_the_line_off_screen(rules, prompt_style):
    bible = _bible(**rules)
    report = _pass(_beats(TWO_SENTENCES, subtext="ashamed"), bible)
    _, shots = _compile(report["beats"], bible, prompt_style=prompt_style)
    head, tail = shots["B2"], shots["B2__dp_split1"]
    assert head["primary_character_id"] == "CHAR_ANNA" and head["dialogue"] == FIRST_SENTENCE
    assert "off screen" not in head["compiled_prompt"]
    assert tail["primary_character_id"] == "CHAR_IVAN" and tail["speaker"] == "Anna Reyes"
    assert tail["dialogue"] == SECOND_SENTENCE and tail["audio_mode"] == "NATIVE_DIALOGUE"
    prompt = tail["compiled_prompt"]
    assert "In English (low dry alto; emotional subtext: ashamed), Anna Reyes, off screen, says verbatim:" in prompt
    assert SECOND_SENTENCE in prompt and "warm tenor" not in prompt and "the character says verbatim" not in prompt
    assert "Subject: Ivan wears a gray jacket." in prompt and "Anna wears" not in prompt
    assert "Anna Reyes speaks from off screen and is never shown." in prompt
    assert "Ivan Petrov listens with lips resting closed." in prompt
    assert "looking screen-left" in prompt and "looking screen-right" not in prompt.split("says verbatim")[0]
    if rules.get("addressee_v1"):
        assert "Anna Reyes speaks to Ivan Petrov." in prompt and "Ivan Petrov looks at Anna Reyes" in prompt


@pytest.mark.parametrize("rules", [{}, {"blocking_v1": True, "addressee_v1": True, "persona_v1": True}])
def test_flag_off_compile_is_byte_identical(rules, monkeypatch):
    """The compiler change is reachable only through `on_camera_listener`, which only a split line writes."""
    outputs = []
    for flag in (None, False):
        bible = _bible(flag, **rules)
        report = _pass(_beats(TWO_SENTENCES, subtext="ashamed"), bible)
        assert all(ScreenplayCompiler.listener_shot_cast(b, {c["id"]: c for c in bible["characters"]}) is None
                   for b in report["beats"])
        outputs.append(_compile(report["beats"], bible)[0]["shots"])
    monkeypatch.setattr(ScreenplayCompiler, "listener_shot_cast", staticmethod(lambda beat, char_map: None))
    bible = _bible(None, **rules)
    outputs.append(_compile(_pass(_beats(TWO_SENTENCES, subtext="ashamed"), bible)["beats"], bible)[0]["shots"])
    assert len({json.dumps(o, sort_keys=True) for o in outputs}) == 1


def test_a_split_kept_for_its_take_still_compiles_on_the_listener_with_the_flag_off():
    first = _pass(_beats(LONG_SENTENCE), _bible())
    sources = [b for b in first["beats"] if not (b.get("director_pass") or {}).get("inserted")]
    kept = _pass(sources, _bible(False), take_beat_ids=frozenset({"B2"}))
    tail = _compile(kept["beats"], _bible(False))[1]["B2__dp_split1"]
    assert tail["primary_character_id"] == "CHAR_IVAN" and "Anna Reyes, off screen" in tail["compiled_prompt"]


def test_listener_shot_cast_needs_a_known_listener_who_is_not_the_speaker():
    chars = {c["id"]: c for c in _bible()["characters"]}
    beat = {"speaker": "Anna", "dialogue": "Wait.", "on_camera_listener": "CHAR_IVAN"}
    assert ScreenplayCompiler.listener_shot_cast(beat, chars) == (chars["CHAR_IVAN"], chars["CHAR_ANNA"])
    assert ScreenplayCompiler.listener_shot_cast({**beat, "speaker": "The Clerk"}, chars) == (chars["CHAR_IVAN"], {})
    for bad in ({"speaker": "Ivan Petrov"}, {"speaker": None}, {"dialogue": None}, {"on_camera_listener": "CHAR_X"},
                {"on_camera_listener": None}):
        assert ScreenplayCompiler.listener_shot_cast({**beat, **bad}, chars) is None

def test_a_beat_with_a_still_and_a_take_keeps_the_take_marker(tmp_path):
    P = tmp_path / "p"
    (P / "assets" / "keyframes").mkdir(parents=True)
    (P / "assets" / "keyframes" / "keyframes_index.json").write_text(json.dumps({"S2": "a.png"}), encoding="utf-8")
    (P / "shots_manifest.json").write_text(json.dumps({"shots": [{"shot_id": "S2", "beat_id": "B2"}]}), encoding="utf-8")
    (P / "qc_audit_report.json").write_text(json.dumps({"passed_clips": {"S2": "c.mp4"}}), encoding="utf-8")
    frozen = director_wiring.frozen_beat_ids(P, _beats(LONG_SENTENCE))
    assert director_wiring._has_take(frozen["B2"]) and "still bound" in frozen["B2"]
    report = director_wiring.direct(_bible(), _beats(LONG_SENTENCE), frozen)
    assert _by_id(report)["B2"]["dialogue"] == LONG_SENTENCE and "B2__dp_split1" not in _by_id(report)


def test_a_take_keeps_its_split_head_when_the_budget_changes():
    bible, beats = _bible(muse_request_10s=True), _beats(TWO_SENTENCES, pre_action="Anna shuts the safe.", pre_action_s=4.0)
    first = director_wiring.direct(bible, copy.deepcopy(beats), {"B2": "still bound to S2"})
    assert "B2__dp_split1" in _by_id(first)
    frozen = {"B2": "take recorded for S2", "B2__dp_split1": "fill still bound to S2__dp_split1"}
    again = director_wiring.direct(bible, copy.deepcopy(beats), frozen, first["beats"])
    assert again["beats"] == first["beats"]
    other = _bible(muse_request_10s=False)   # the same beat now has another room before its line
    with pytest.raises(director_wiring.DirectorPassError, match="re-splits the line"):
        director_wiring.direct(other, copy.deepcopy(beats), frozen, first["beats"])


def test_an_approved_split_fill_is_not_rebound_to_another_speaker():
    bible, beats = _bible(), _beats(LONG_SENTENCE)
    first = director_wiring.direct(bible, copy.deepcopy(beats), {"B2": "still bound to S2"})
    frozen = {"B2__dp_split1": "fill still bound to S2__dp_split1"}   # the head is still free to follow its source
    changed = copy.deepcopy(beats)
    changed[1].update(speaker="Ivan Petrov", addressee="CHAR_ANNA")
    with pytest.raises(director_wiring.DirectorPassError, match="splits the line differently"):
        director_wiring.direct(bible, changed, frozen, first["beats"])


def test_the_split_tail_keeps_its_prop_source_and_no_listener_who_leaves():
    beats = _beats(LONG_SENTENCE, prop_source_beat_id="B1")
    assert _by_id(_pass(beats, _bible()))["B2__dp_split1"]["prop_source_beat_id"] == "B1"
    beats = _beats(LONG_SENTENCE, blocking={"exits": ["CHAR_IVAN"]})
    tail = _by_id(_pass(beats, _bible()))["B2__dp_split1"]
    assert "on_camera_listener" not in tail and tail["framing"] == "Medium Shot"


def test_the_listener_shot_names_the_voice_character_and_the_assembler_uses_it():
    bible = _bible()
    report = _pass(_beats(TWO_SENTENCES), bible)
    _, shots = _compile(report["beats"], bible)
    assert shots["B2__dp_split1"]["voice_character_id"] == "CHAR_ANNA" and "voice_character_id" not in shots["B2"]
    assert shots["B2__dp_split1"]["primary_character_id"] == "CHAR_IVAN"
    stranger = _beats(TWO_SENTENCES)
    stranger[1]["speaker"] = "The Clerk"
    rep = _pass(stranger, bible)
    assert _compile(rep["beats"], bible)[1]["B2__dp_split1"]["voice_character_id"] == ""   # unknown voice: no timbre match


def test_the_repair_agent_does_not_ask_the_listener_to_speak():
    from muse_studio.core.prompt_repair_agent import PromptRepairAgent
    bible = _bible()
    _, shots = _compile(_pass(_beats(TWO_SENTENCES), bible)["beats"], bible)
    fixed = PromptRepairAgent.repair_shot(shots["B2__dp_split1"], ["DEFECT_DIALOGUE_MISMATCH"])
    assert "Character speaks" not in fixed["compiled_prompt"]
    on_cam = PromptRepairAgent.repair_shot(shots["B2"], ["DEFECT_DIALOGUE_MISMATCH"])
    assert "Character speaks" in on_cam["compiled_prompt"]


def test_an_exact_name_wins_over_a_longer_name_that_contains_it():
    chars = {"CHAR_ANN": {"id": "CHAR_ANN", "name": "Ann"}, "CHAR_ANNA": {"id": "CHAR_ANNA", "name": "Anna"}}
    beat = {"speaker": "Ann", "dialogue": "Wait.", "on_camera_listener": "CHAR_ANNA"}
    assert ScreenplayCompiler.listener_shot_cast(beat, chars) == (chars["CHAR_ANNA"], chars["CHAR_ANN"])

def test_a_short_speaker_name_matches_whole_words_only():
    chars = {"CHAR_ANN_SMITH": {"id": "CHAR_ANN_SMITH", "name": "Ann Smith"},
             "CHAR_ANNA_JONES": {"id": "CHAR_ANNA_JONES", "name": "Anna Jones"}}
    beat = {"speaker": "Ann", "dialogue": "Wait.", "on_camera_listener": "CHAR_ANNA_JONES"}
    assert ScreenplayCompiler.listener_shot_cast(beat, chars) == (chars["CHAR_ANNA_JONES"], chars["CHAR_ANN_SMITH"])


def test_a_speaker_tail_without_a_listener_does_not_bring_back_who_left():
    beats = _beats(LONG_SENTENCE, blocking={"exits": ["CHAR_IVAN"]})
    tail = _by_id(_pass(beats, _bible(blocking_v1=True)))["B2__dp_split1"]
    assert "on_camera_listener" not in tail and "CHAR_IVAN" not in tail["characters_present"]
