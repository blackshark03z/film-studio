"""3B beat merge v2: gate, business+line timeline, silent chains, refusal reasons, state guards, QC trim window.

Offline: tmp_path only, no provider. The merge is a pure function over beats + bible."""

from copy import deepcopy

import pytest

from muse_studio.core import beat_merge as bm
from muse_studio.core.beat_merge import merge_beats
from muse_studio.core.screenplay_compiler import ScreenplayCompiler as SC

LINE = "I did not take the file."


def _bible(**world):
    rules = {"muse_request_10s": True, "beat_merge_v2": True}
    rules.update(world)
    return {
        "project_title": "T", "world_rules": rules,
        "characters": [
            {"id": "CHAR_A", "name": "Anna Reyes", "look_verbatim": "Anna wears a navy uniform.", "axis_gaze": "looking screen-right"},
            {"id": "CHAR_B", "name": "Ivan Petrov", "look_verbatim": "Ivan wears a gray jacket.", "axis_gaze": "looking screen-left"},
        ],
        "locations": [{"id": "LOC_ROOM", "name": "Office", "look_verbatim": "A small office with a walnut desk."},
                      {"id": "LOC_HALL", "name": "Hall", "look_verbatim": "A long hall."}],
        "props_ledger": [],
    }


def _b(n, action="Anna pours a coffee.", **extra):
    b = {"beat_id": f"B{n:03d}", "shot_id": f"S{n:03d}", "order": n, "chapter_id": "CH01", "scene_id": "C1::S1",
         "location": "LOC_ROOM", "characters_present": ["CHAR_A"], "framing": "Medium Shot", "action_summary": action,
         "opening_state": "Anna stands by the desk, hands empty.", "source_start_s": float(n), "source_end_s": n + 1.0,
         "segment_ids": [f"L{n:04d}"], "source_reference": f"cue {n}", "camera_motion": "static"}
    b.update(extra)
    return b


def _line(n, text=LINE, **extra):
    return _b(n, "Anna looks at Ivan.", speaker="Anna Reyes", dialogue=text, characters_present=["CHAR_A", "CHAR_B"],
              addressee="CHAR_B", listener_anchor="VISIBLE", contract="Anna Reyes -> Ivan; listener VISIBLE; gaze axis",
              framing="Medium Two-Shot", **extra)


def _merge(beats, bible=None, **kw):
    return merge_beats(beats, bible or _bible(), **kw)


# ------------------------------------------------------------------------------------------------ gate (invariant 3)


@pytest.mark.parametrize("world", [
    {"beat_merge_v2": False}, {"muse_request_10s": False}, {"muse_request_10s": False, "beat_merge_v2": False},
])
def test_flag_off_is_the_baseline(world):
    beats = [_b(1), _line(2)]
    out, rep = _merge(beats, _bible(**world))
    assert out == beats and out is not beats and rep["enabled"] is False and rep["beats_after"] == 2


def test_missing_keys_are_off():
    bible = _bible()
    bible["world_rules"] = {}
    assert not bm.enabled(bible)
    bible["world_rules"] = {"beat_merge_v2": True}            # needs the 10 s request too
    assert not bm.enabled(bible)
    assert _merge([_b(1), _line(2)], bible)[0] == [_b(1), _line(2)]


def test_creation_points_do_not_write_the_merge_key():
    import pathlib
    root = pathlib.Path(bm.__file__).parent
    for name in ("preprod.py", "script_ingestor.py"):
        text = (root / name).read_text(encoding="utf-8")
        assert '["beat_merge_v2"]' not in text and '"beat_merge_v2":' not in text


# ------------------------------------------------------------------------------------------------ business + line


def test_business_then_line_merge_keeps_first_ids_and_carries_pre_action():
    beats = [_b(1, "Anna pours a coffee.", target_trim_duration_s=3.5), _line(2)]
    out, rep = _merge(beats)
    assert len(out) == 1
    m = out[0]
    assert (m["beat_id"], m["shot_id"], m["order"], m["merged_from"]) == ("B001", "S001", 1, ["B001", "B002"])
    assert m["pre_action"] == "Anna pours a coffee." and m["pre_action_s"] == 3.5
    assert m["dialogue"] == LINE and m["speaker"] == "Anna Reyes" and m["action_summary"] == "Anna looks at Ivan."
    assert m["opening_state"] == "Anna stands by the desk, hands empty."
    assert m["framing"] == "Medium Two-Shot"                   # the widest member (a two-shot is wider than a medium)
    assert m["segment_ids"] == ["L0001", "L0002"] and m["source_reference"] == "cue 1 | cue 2"
    assert (m["source_start_s"], m["source_end_s"]) == (1.0, 3.0)
    assert "duration_s" not in m and "target_trim_duration_s" not in m
    assert rep["merges_by_type"] == {"business_line": 1, "silent_chain": 0}
    assert rep["beats_before"] == 2 and rep["beats_after"] == 1


def test_compiled_timeline_starts_speech_after_the_business():
    out, _ = _merge([_b(1, target_trim_duration_s=3.5), _line(2)])
    shot = SC.compile_shots(_bible(), out, strict_bible=False)["shots"][0]
    timing = shot["dialogue_timing"]
    start, end = timing["speech_window_s"]
    assert start == 4.0 and shot["pre_action_s"] == 3.5 and shot["duration_s"] == 10.0
    assert end == round(0.5 + 3.5 + timing["est_speech_s"], 1)
    assert end + SC.SPEECH_TAIL_S <= 10.0 and timing["status"] == "FITS"
    prompt = shot["compiled_prompt"]
    order = [prompt.index(x) for x in ("[0-4s] Before the line, no words yet: Anna pours a coffee.",
                                         f"[4-{end:g}s] Speaking directly", f"[{end:g}-10s] Mouth closes")]
    assert order == sorted(order)
    assert prompt.count("Anna pours a coffee.") == 1           # the business sits in the pre-speech window only
    assert "[0-0.5s]" not in prompt and "[0.5-" not in prompt


def test_two_business_beats_then_a_line_sum_into_the_pre_action():
    beats = [_b(1, "Anna pours a coffee.", target_trim_duration_s=2.5), _b(2, "Anna sips it.", target_trim_duration_s=2.5),
             _line(3, "No.")]
    out, _ = _merge(beats)
    assert len(out) == 1 and out[0]["pre_action"] == "Anna pours a coffee. Then Anna sips it."
    assert out[0]["pre_action_s"] == 5.0 and out[0]["merged_from"] == ["B001", "B002", "B003"]


def test_the_pre_action_fit_includes_the_estimators_speech_tail():
    pre = 3.5
    fits = " ".join(["word"] * 12)                   # est 12/2.5 ... still FITS in the 6.5 s that remain
    over = " ".join(["word"] * 17) + "."
    assert SC.estimate_dialogue_timing(over, 10.0)["status"] == "FITS"            # alone it fits a clip ...
    assert SC.estimate_dialogue_timing(over, 10.0 - pre)["status"] == "OVER_CAPACITY"   # ... not behind the business
    beats = [_b(1, target_trim_duration_s=pre), _line(2, over)]
    out, rep = _merge(beats)
    assert out == beats and rep["refusals"] == {"line_over_capacity": 1}
    assert len(_merge([_b(1, target_trim_duration_s=pre), _line(2, fits)])[0]) == 1


def test_no_business_after_the_line():
    beats = [_line(1), _b(2, "Anna sets the cup down.")]
    assert _merge(beats)[0] == beats


def test_compile_without_pre_action_keeps_the_legacy_window_text():
    shot = SC.compile_shots(_bible(), [_line(1)], strict_bible=False)["shots"][0]
    assert "[0-0.5s] Subtle pre-speech listening reaction and natural breath, clear view of lips" in shot["compiled_prompt"]
    assert "[0.5-" in shot["compiled_prompt"] and "pre_action_s" not in shot
    assert shot["dialogue_timing"]["speech_window_s"][0] == 0.5


@pytest.mark.parametrize("beat_extra", [
    {"pre_action_s": 3.5}, {"pre_action": "Anna pours."}, {"pre_action_s": 9, "pre_action": "x"},
    {"pre_action_s": 0, "pre_action": "x"}, {"pre_action_s": True, "pre_action": "x"},
])
def test_invalid_or_orphan_pre_action_is_ignored_with_a_warning(beat_extra):
    manifest = SC.compile_shots(_bible(), [_line(1, **beat_extra)], strict_bible=False)
    assert any(w.startswith("PRE_ACTION_IGNORED") for w in manifest["coverage_warnings"])
    assert manifest["shots"][0]["dialogue_timing"]["speech_window_s"][0] == 0.5


def test_pre_action_needs_the_10s_request():
    out, _ = _merge([_b(1, target_trim_duration_s=3.5), _line(2)])
    legacy = SC.compile_shots(_bible(muse_request_10s=False), out, strict_bible=False)
    assert any(w.startswith("PRE_ACTION_IGNORED") for w in legacy["coverage_warnings"])
    assert legacy["shots"][0]["dialogue_timing"]["speech_window_s"][0] == 0.5


# ------------------------------------------------------------------------------------------------ silent chains


def test_silent_chain_lists_actions_in_order_and_sums_trims():
    beats = [_b(1, "Anna opens the drawer.", target_trim_duration_s=3.0),
             _b(2, "Anna lifts a folder.", target_trim_duration_s=3.0),
             _b(3, "Anna reads the first page.", target_trim_duration_s=3.0)]
    out, rep = _merge(beats)
    assert len(out) == 1
    m = out[0]
    assert m["action_summary"] == "Anna opens the drawer. Then Anna lifts a folder. Then Anna reads the first page."
    assert (m["duration_s"], m["target_trim_duration_s"], m["merged_from"]) == (10, 9.0, ["B001", "B002", "B003"])
    assert rep["merges_by_type"]["silent_chain"] == 2
    shot = SC.compile_shots(_bible(), out, strict_bible=False)["shots"][0]
    assert (shot["duration_s"], shot["target_trim_duration_s"]) == (10.0, 9.0) and "short_use" not in shot


def test_silent_chain_is_capped_at_3_beats_and_9_5_seconds():
    four = [_b(n, f"Anna does thing {n}.", target_trim_duration_s=2.5) for n in range(1, 5)]
    out, rep = _merge(four)
    assert [b.get("merged_from") for b in out] == [["B001", "B002", "B003"], None]
    assert rep["refusals"] == {"over_3_beats": 1}
    over = [_b(1, target_trim_duration_s=5.0), _b(2, target_trim_duration_s=4.6)]       # 9.6 > 9.5
    assert _merge(over)[0] == over
    edge = [_b(1, target_trim_duration_s=5.0), _b(2, target_trim_duration_s=4.5)]       # exactly 9.5
    assert _merge(edge)[0][0]["target_trim_duration_s"] == 9.5


def test_a_chain_followed_by_a_line_gives_the_line_the_last_two_beats_and_chains_the_rest():
    beats = [_b(n, f"Anna does thing {n}.", target_trim_duration_s=2.5) for n in range(1, 4)] + [_line(4, "Go.")]
    out, _ = _merge(beats)
    assert [b.get("merged_from") for b in out] == [None, ["B002", "B003", "B004"]]
    assert out[1]["pre_action_s"] == 5.0 and out[0]["beat_id"] == "B001"


def test_medium_close_up_is_not_a_close_up():
    beats = [_b(1, framing="Medium Close-up"), _b(2, "Anna sips.", framing="Medium Close-up")]
    out, _ = _merge(beats)
    assert len(out) == 1 and out[0]["framing"] == "Medium Close-up"


def test_merged_framing_is_the_widest_member():
    beats = [_b(1, framing="Medium Close-up", target_trim_duration_s=3.0), _b(2, "Anna sips.", framing="Wide Shot", target_trim_duration_s=3.0)]
    assert _merge(beats)[0][0]["framing"] == "Wide Shot"


def test_a_close_two_shot_member_never_tightens_medium_members():
    # 3C probe arm C2 (farmer25 B748-B750): MS, Close Two-shot, MS -> the merge picked the close two-shot
    two = ["CHAR_A", "CHAR_B"]
    beats = [_b(1, framing="Medium Shot", characters_present=two, target_trim_duration_s=3.0),
             _b(2, "Anna sips.", framing="Close Two-shot", characters_present=two, target_trim_duration_s=3.0),
             _b(3, "Anna sets the cup down.", framing="Medium Shot", characters_present=two, target_trim_duration_s=3.0)]
    out, _ = _merge(beats)
    assert len(out) == 1 and out[0]["framing"] == "Medium Shot"


@pytest.mark.parametrize("framing, rank", [
    ("Close Two-shot", "MCU"), ("Medium Close Two-shot", "MCU"), ("Extreme Close Two-shot", "ECU"),
    ("Two-shot", "TWO"), ("Medium Two-shot", "TWO"), ("Wide Two-shot", "WS"), ("Full Two-shot", "TWO"),
    ("Close Over-the-shoulder", "MCU"), ("Over-the-shoulder", "OTS"),
    ("Extreme Close Over-the-shoulder", "ECU"), ("Extreme Wide Over-the-shoulder", "EWS"),
    ("Extreme Long Over-the-shoulder", "EWS"), ("Extreme Wide Two-shot", "EWS"),
    ("Close-up Two-shot", "CU"), ("CU Over-the-shoulder", "CU"), ("ECU Over-the-shoulder", "ECU"),
    ("MCU Over-the-shoulder", "MCU"), ("Medium Close Over-the-shoulder", "MCU"), ("Wide Over-the-shoulder", "WS"),
    ("Over-the-shoulder Medium Shot", "OTS"), ("Medium Two-Shot", "TWO"), ("Wide Group Shot", "WS"),
    ("Close-up OTS", "CU"), ("Medium Wide Two-shot", "MWS"),
    ("Medium Shot", "MS"), ("Wide Shot", "WS"), ("Close-up", "CU"),
])
def test_tightness_reads_the_size_qualifier_of_two_shots_and_ots(framing, rank):
    from muse_studio.core.director_pass import TIGHTNESS, tightness
    assert tightness(framing) == TIGHTNESS[rank]


def test_director_pass_never_sets_a_framing_tighter_than_a_close_two_shot_member():
    from muse_studio.core.director_pass import _set_framing
    b = {"beat_id": "B1", "framing": "Medium Shot"}
    assert _set_framing(b, "Close Two-shot", "test", []) is False and b["framing"] == "Medium Shot"
    c = {"beat_id": "B2", "framing": "Close Two-shot"}
    assert _set_framing(c, "Medium Shot", "test", []) is True and c["framing"] == "Medium Shot"


# ------------------------------------------------------------------------------------------------ refusal reasons


_PAIR = [
    ({"scene_id": "C1::S2"}, "different_scene_id"), ({"location": "LOC_HALL"}, "different_location"),
    ({"chapter_id": "CH02"}, "different_chapter_id"), ({"wardrobe_override": "red coat"}, "different_wardrobe_override"),
    ({"prop_states": {"P": "open"}}, "different_prop_states"),
    ({"transition_in": "dissolve"}, "protected:transition_in"), ({"is_flashback": True}, "protected:flashback"),
    ({"framing": "Close-up"}, "protected:close_up"), ({"framing": "Extreme Close-up"}, "protected:close_up"),
    ({"framing": "Insert Shot"}, "protected:insert"), ({"cutaway_type": "prop_insert"}, "protected:staging"),
    ({"state_insert": True}, "protected:staging"), ({"source_action": "x"}, "protected:staging"),
    ({"listener_reaction": "nods"}, "protected:staging"), ({"staging": {"kind": "reaction"}}, "protected:staging"),
    ({"is_peak": True}, "protected:peak_or_cutaway_role"), ({"shot_role": "reaction"}, "protected:peak_or_cutaway_role"),
    ({"duration_s": 10}, "protected:authored_duration"), ({"duration_s": 5}, "protected:authored_duration"),
    ({"characters_present": ["CHAR_B"]}, "cast_differs"), ({"characters_present": []}, "cast_differs"),
    ({"characters_present": ["CHAR_A", "CHAR_B"]}, "cast_differs"),
    ({"speaker": "Anna Reyes"}, "speaker_without_line"),
    ({"director_pass": {"inserted": True}}, "protected:director_pass_fill"),
    ({"merged_from": ["B002", "B009"]}, "protected:already_merged"),
]


@pytest.mark.parametrize("change, reason", _PAIR)
def test_silent_pair_refusal_reasons(change, reason):
    beats = [_b(1), _b(2, "Anna sips.", **change)]
    out, rep = _merge(beats)
    assert out == beats and rep["refusals"] == {reason: 1}, rep


@pytest.mark.parametrize("change, reason", _PAIR[:3] + _PAIR[3:5] + [
    ({"framing": "Close-up"}, "protected:close_up"), ({"duration_s": 10}, "protected:authored_duration"),
    ({"characters_present": ["CHAR_Z"]}, "cast_not_in_line_shot"), ({"characters_present": []}, "cast_not_in_line_shot"),
    ({"is_peak": True}, "protected:peak_or_cutaway_role"),
])
def test_business_line_refusal_reasons_on_the_business_side(change, reason):
    beats = [_b(1, **change), _line(2)]
    out, rep = _merge(beats)
    assert out == beats
    if reason.startswith("protected"):
        assert rep["refusals"] == {}                    # a protected business beat never starts a group
    else:
        assert rep["refusals"] == {reason: 1}, rep


@pytest.mark.parametrize("change, reason", [
    ({"framing": "Close-up"}, "protected:close_up"), ({"dialogue": LINE, "speaker": None}, "line_without_speaker"),
    ({"characters_present": ["CHAR_A", "CHAR_B", "CHAR_C"]}, "cast_over_2"), ({"scene_id": "C1::S9"}, "different_scene_id"),
    ({"duration_s": 10}, "protected:authored_duration"),
])
def test_business_line_refusal_reasons_on_the_line_side(change, reason):
    line = {**_line(2), **change}
    beats = [_b(1), line]
    out, rep = _merge(beats)
    assert out == beats and rep["refusals"] == {reason: 1}, rep


def test_hybrid_narration_beats_are_barriers_in_hybrid_mode_only():
    beats = [_b(1, narration="He waited."), _b(2, "Anna sips.", narration="Then drank.")]
    assert len(_merge(beats)[0]) == 1
    assert _merge(beats, audio_mode="hybrid_narrated")[0] == beats


def test_frozen_beats_are_barriers():
    beats = [_b(1), _b(2, "Anna sips.")]
    out, rep = _merge(beats, frozen_beat_ids={"B002"})
    assert out == beats and rep["refusals"] == {"protected:frozen": 1}
    assert _merge(beats, frozen_beat_ids={"B001"})[0] == beats
    assert len(_merge(beats, frozen_beat_ids={"B009"})[0]) == 1


# ------------------------------------------------------------------------------------------------ resolved state guards


def _wardrobe_bible(window):
    bible = _bible()
    bible["characters"][0]["wardrobe_by_chapter"] = window
    return bible


def test_resolved_wardrobe_that_changes_between_members_refuses_the_merge():
    bible = _wardrobe_bible({"CH01": "navy uniform", "B002": "wet raincoat"})      # B002 has its own window
    beats = [_b(1), _b(2, "Anna sips.")]
    out, rep = _merge(beats, bible)
    assert out == beats and rep["refusals"] == {"wardrobe_differs": 1}


def test_resolved_wardrobe_that_is_equal_after_resolution_still_merges():
    bible = _wardrobe_bible({"B001-B004": "navy uniform", "CH01": "navy uniform"})   # different keys, same wardrobe
    assert len(_merge([_b(1), _b(2, "Anna sips.")], bible)[0]) == 1


def _prop_bible(tracking):
    bible = _bible()
    bible["props_ledger"] = [{"id": "PROP_FILE", "name": "red file", "description": "a red file", "state_tracking": tracking}]
    return bible


def test_prop_window_state_that_changes_refuses_the_merge():
    beats = [_b(1), _b(2, "Anna sips.")]
    out, rep = _merge(beats, _prop_bible({"B001": "on the desk", "B002": "in Anna's hand"}))
    assert out == beats and rep["refusals"] == {"prop_window_anchor": 1}


def test_a_removed_beat_that_anchors_a_prop_window_is_never_dropped():
    """CarriedProps maps a window's first beat number to a chapter through a SURVIVING beat; dropping B002 would lose the
    'thrown away' state of every later beat."""
    beats = [_b(1), _b(2, "Anna throws the file away."), _b(3, "Anna sits.")]
    bible = _prop_bible({"B002": "thrown into the bin, gone"})
    out, rep = _merge(beats, bible)
    assert any(b["beat_id"] == "B002" or "B002" in (b.get("merged_from") or [])[:1] for b in out)
    assert rep["refusals"].get("prop_window_anchor", 0) >= 1


def test_carried_prop_state_of_every_surviving_beat_is_unchanged_by_the_merge():
    from muse_studio.core import kf_staging

    bible = _prop_bible({"B002": "thrown into the bin, gone"})
    beats = [_b(1), _b(2, "Anna throws the file away."), _b(3, "Anna sits."), _b(4, "Anna sips.")]
    before = {b["beat_id"]: kf_staging.CarriedProps(bible["props_ledger"], beats).at(b["beat_id"], "CH01") for b in beats}
    out, _ = _merge(beats, bible)
    after = kf_staging.CarriedProps(bible["props_ledger"], out)
    for b in out:
        assert after.at(b["beat_id"], "CH01") == before[b["beat_id"]], b["beat_id"]


def test_resolved_wardrobe_and_props_of_every_survivor_equal_the_pre_merge_state():
    bible = _wardrobe_bible({"CH01": "navy uniform"})
    bible["props_ledger"] = [{"id": "PROP_CUP", "name": "cup", "description": "a white cup", "state_tracking": {"CH01": "full"}}]
    beats = [_b(1, target_trim_duration_s=2.5), _b(2, "Anna sips.", target_trim_duration_s=2.5), _line(3, "Go."), _b(4)]
    out, _ = _merge(beats, bible)
    assert len(out) < len(beats)
    ctx = bm._Ctx(bible, (), "native_drama", beats)
    by_id = {b["beat_id"]: b for b in beats}
    for m in out:
        ids = m.get("merged_from") or [m["beat_id"]]
        chars = sorted(m["characters_present"])
        assert ids[0] == m["beat_id"]
        after = ctx._state(m, chars)
        for mid in ids:
            assert ctx._state(by_id[mid], chars) == after


# ------------------------------------------------------------------------------------------------ purity, idempotence


def test_pure_idempotent_and_survivors_are_not_renumbered():
    beats = [_b(1, target_trim_duration_s=2.5), _b(2, "Anna sips.", target_trim_duration_s=2.5), _line(3, "Go."),
             _b(4, framing="Close-up"), _b(5, "Anna rests.", target_trim_duration_s=2.5),
             _b(6, "Anna reads.", target_trim_duration_s=2.5)]
    original = deepcopy(beats)
    out, rep = _merge(beats)
    assert beats == original
    ids = [b["beat_id"] for b in out]
    assert ids == ["B001", "B004", "B005"] and [b["shot_id"] for b in out] == ["S001", "S004", "S005"]
    assert [b["order"] for b in out] == [1, 4, 5]
    again, rep2 = _merge(out)
    assert again == out and rep2["merges_by_type"] == {"business_line": 0, "silent_chain": 0}
    out[0]["characters_present"].append("CHAR_Z")
    assert beats == original
    assert rep["beats_by_type_before"] == {"silent": 5, "dialogue": 1}
    assert rep["beats_by_type_after"] == {"business_line": 1, "silent": 1, "silent_chain": 1}


def test_report_is_written_as_json(tmp_path):
    import json
    _, rep = _merge([_b(1), _line(2)])
    path = bm.write_report(tmp_path, rep)
    assert path.name == "beat_merge_report.json" and json.loads(path.read_text(encoding="utf-8"))["beats_after"] == 1


# ------------------------------------------------------------------------------------------------ QC trim window


def _qc_trim(tmp_path, monkeypatch, name, **extra):
    from muse_studio.core.film_qc_engine import FilmQCEngine
    from muse_studio.core.video_processor import VideoProcessor

    clip = tmp_path / f"{name}.mp4"
    VideoProcessor.create_synthetic_test_clip(clip, duration_s=10.0, text="QC")

    def fake_asr(cls, clip_path, expected):
        return {"passed": True, "wer": 0.0, "words": [], "pauses": [], "speech_start_s": 4.0, "speech_end_s": 6.0}

    monkeypatch.setattr(FilmQCEngine, "verify_native_dialogue", classmethod(fake_asr))
    spec = {"id": "S1", "dialogue": LINE, "audio_mode": "NATIVE_DIALOGUE", "duration_s": 10.0, **extra}
    return FilmQCEngine.evaluate_generated_clip(clip, spec, min_duration_s=2.0)["metrics"]["trim_window"]


def test_qc_trim_window_keeps_the_whole_business(tmp_path, monkeypatch):
    with_pre = _qc_trim(tmp_path, monkeypatch, "pre", pre_action_s=3.5)
    assert with_pre["trim_in_s"] == 0.0                              # opens at the business start, not speech - 0.25
    assert with_pre["trim_out_s"] >= 6.6 - 0.01                      # and ends after the speech (+0.6)
    plain = _qc_trim(tmp_path, monkeypatch, "plain")
    assert plain["trim_in_s"] >= 3.75 - 0.01                         # unchanged: speech start - 0.25


def test_qc_engine_version_was_bumped_for_the_business_window():
    from muse_studio.core.film_qc_engine import QC_ENGINE_VERSION
    assert QC_ENGINE_VERSION >= "2026-11-25.8"


@pytest.mark.parametrize("framings, widest", [
    (["Extreme Close Over-the-shoulder", "Medium Close-up"], "Medium Close-up"),
    (["Wide Shot", "Extreme Wide Over-the-shoulder"], "Extreme Wide Over-the-shoulder"),
])
def test_extreme_qualified_ots_never_tightens_a_merge(framings, widest):
    beats = [_b(1, framing=framings[0], target_trim_duration_s=3.0),
             _b(2, "Anna sips.", framing=framings[1], target_trim_duration_s=3.0)]
    out, _ = _merge(beats)
    assert len(out) == 1 and out[0]["framing"] == widest


@pytest.mark.parametrize("framings, widest", [
    (["Close-up Two-shot", "Medium Close-up"], "Medium Close-up"),
    (["CU Over-the-shoulder", "Medium Shot"], "Medium Shot"),
    (["ECU Over-the-shoulder", "Medium Close-up"], "Medium Close-up"),
])
def test_cu_and_ecu_qualified_two_shots_and_ots_never_tighten_a_merge(framings, widest):
    beats = [_b(1, framing=framings[0], target_trim_duration_s=3.0),
             _b(2, "Anna sips.", framing=framings[1], target_trim_duration_s=3.0)]
    out, _ = _merge(beats)
    assert all(b["framing"] != framings[0] or len(out) == 2 for b in out)
    if len(out) == 1:
        assert out[0]["framing"] == widest
