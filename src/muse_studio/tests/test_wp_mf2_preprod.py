"""WP-MF2 (world_rules.mf_pipeline_v2, default OFF): the pre-production defects WP-MF left open.

1. a segment that holds two speakers' turns (farmer25_s3 L0043, stale pre-D7 segmentation) is a HARD code finding;
2. a director-added `__mf_bridge` shot is restaged as itself (not through its parent), RED_SHOT_OPEN names why, and a
   bridge beat does not read its parent's prop window;
3. the `preprod auto` fingerprint carries the code version.
Flag off: finish output byte-identical. Offline: tmp_path only, fake model callables, no provider, no browser."""

import json
from pathlib import Path

import pytest

from muse_studio.core import causal_state as cs
from muse_studio.core import preprod as pp
from muse_studio.core import preprod_director as pd
from muse_studio.core import preprod_review as rv
from muse_studio.core.screenplay_compiler import ScreenplayCompiler
from muse_studio.core import take_chaining as tc
from muse_studio.core import ref_pack
from muse_studio.core.keyframe_composer import KeyframeComposer
from muse_studio.tests.test_wp_mf_preprod_director import _finished, _load, _prepared, _fake_model, no_fact_audit  # noqa: F401

# farmer25_s3 input/farmer_ch05_06.srt cues 70-71: Bryce's taunt is cut off by Andre's answer (overlapping cue)
L0043_SRT = """70
00:02:44,560 --> 00:02:50,200
Well, well, look who finally

71
00:02:48,000 --> 00:02:51,400
I'll take it. Three words.
"""
STALE_L0043 = {"id": "L0043", "kind": "text", "text": "Well, well, look who finally I'll take it.",
               "start_s": 164.56, "end_s": 169.32, "turn_start": True, "cues": [70, 71]}


def _mf2(on=True):
    return {"world_rules": {pp.MF2_KEY: True}} if on else {"world_rules": {}}


# ------------------------------------------------------------------------------------------------ item 1
def test_current_segmenter_splits_l0043_and_the_stale_segment_is_a_speaker_merge(tmp_path):
    src = tmp_path / "s.srt"
    src.write_text(L0043_SRT, encoding="utf-8")
    fresh, _ = pp.segment_srt(src)
    texts = [s["text"] for s in fresh if s["kind"] == "text"]
    assert texts[0] == "Well, well, look who finally" and texts[1].startswith("I'll take it.")
    assert fresh[1].get("overlap_split") and fresh[1]["turn_start"]
    merges = pp.speaker_turn_merges([STALE_L0043], fresh)
    assert [(m["segment_id"], m["turn_text"], m["cue"], m["overlap"]) for m in merges] == [
        ("L0043", "I'll take it.", 71, True)]
    # the segments the current code writes never merge a turn
    assert pp.speaker_turn_merges([{**s, "id": f"L{i:04d}"} for i, s in enumerate(fresh)], fresh) == []


def _stale_full(P, segs):
    """segments_full.json as a pre-D7 prepare left it: L0002 holds the `>>` turn that opens L0003."""
    full = [dict(s) for s in segs]
    a, b = full[1], full[2]
    assert b["turn_start"] and a["kind"] == b["kind"] == "text"
    a["text"] = f"{a['text']} {b['text']}"
    a["cues"] = sorted(set(a["cues"]) | set(b["cues"]))
    del full[2]
    (P / "preprod" / "segments_full.json").write_text(json.dumps(full), encoding="utf-8")
    return a["id"]


def test_segment_speaker_merge_is_hard_s1_unwaivable_and_flag_gated(tmp_path):
    P, segs, man = _finished(tmp_path)
    merged_id = _stale_full(P, segs)
    beats, bible = _load(P, "beats.json"), _load(P, "story_bible.json")
    assert rv._segment_rows(P, bible, beats) == []                       # flag off: nothing
    bible["world_rules"][pp.MF2_KEY] = True
    rows = rv._segment_rows(P, bible, beats)
    assert [r["class"] for r in rows] == [rv.SEGMENT_SPEAKER_MERGE] and rows[0]["severity"] == "HARD"
    assert merged_id in rows[0]["finding"] and "preprod prepare" in rows[0]["finding"]
    assert pd.severity_of(rows[0]) == "S1"
    key = pd.finding_key(rows[0])
    _, _, _, errs = pd.apply_ops(bible, beats, [{"op": "waive", "finding": key, "reason": "fine"}], segs,
                                 open_keys={key: "S1"})
    assert errs, "an S1 code finding must never be waivable"


@pytest.mark.parametrize("text,turn", [("Hello Hello", "Hello"),
                                      ("Hello Hello again and more words", "Hello again and more words than fit.")])
def test_speaker_merge_does_not_depend_on_unique_or_complete_turn_text(text, turn):
    stale = [{"id": "L1", "kind": "text", "text": text, "cues": [1, 2], "start_s": 0, "end_s": 3}]
    fresh = [{"kind": "text", "text": "Hello", "turn_start": True, "cues": [1], "start_s": 0, "end_s": 1},
             {"kind": "text", "text": turn, "turn_start": True,
              "cues": [2], "start_s": 1, "end_s": 5}]
    found = pp.speaker_turn_merges(stale, fresh)
    assert len(found) == 1 and found[0]["cue"] == 2
    assert pp.speaker_turn_merges(fresh, fresh) == []


def test_legitimate_repeated_phrase_in_one_cue_does_not_block_review(tmp_path):
    P, _, man = _finished(tmp_path)
    src = Path(man["source_path"])
    src.write_text("1\n00:00:00,000 --> 00:00:06,000\nI agree. Yes, I agree.\n", encoding="utf-8")
    fresh, _ = pp.segment_srt(src)
    assert [s["text"] for s in fresh] == ["I agree.", "Yes, I agree."]
    for name in ("segments.json", "segments_full.json"):
        pp._write_json(P / "preprod" / name, fresh)
    assert pp.speaker_turn_merges(fresh, fresh) == []
    assert rv._segment_rows(P, _mf2(), []) == []


def test_condensed_out_stale_segment_does_not_block(tmp_path):
    P, segs, _ = _finished(tmp_path)
    merged_id = _stale_full(P, segs)
    selected = [s for s in segs if s["id"] != merged_id]
    pp._write_json(P / "preprod/segments.json", selected)
    bible = _load(P, "story_bible.json")
    bible["world_rules"][pp.MF2_KEY] = True
    assert rv._segment_rows(P, bible, _load(P, "beats.json")) == []


def test_unreadable_segment_source_blocks_without_crashing(tmp_path, monkeypatch):
    P, _, _ = _finished(tmp_path)
    bible = _load(P, "story_bible.json")
    bible["world_rules"][pp.MF2_KEY] = True
    monkeypatch.setattr(pp, "segment_srt", lambda src, **_: (_ for _ in ()).throw(OSError("cannot read source")))
    rows = rv._segment_rows(P, bible, _load(P, "beats.json"))
    assert len(rows) == 1 and rows[0]["class"] == "SEGMENT_SOURCE_UNREADABLE"
    assert rows[0]["severity"] == "HARD" and pd.severity_of(rows[0]) == "S1"


@pytest.mark.parametrize("name", ["segments.json", "segments_full.json"])
@pytest.mark.parametrize("bad", [[{}], {}, [None], [{"id": []}]])
def test_invalid_segment_schema_blocks_instead_of_crashing(tmp_path, name, bad):
    P, _, _ = _finished(tmp_path)
    pp._write_json(P / "preprod" / name, bad)
    rows = rv._segment_rows(P, _mf2(), _load(P, "beats.json"))
    assert len(rows) == 1 and rows[0]["class"] == "SEGMENT_SOURCE_UNREADABLE"
    assert rows[0]["severity"] == "HARD"


def test_auto_stops_on_a_speaker_merge_instead_of_spending_director_rounds(tmp_path, no_fact_audit):
    P, segs, man = _prepared(tmp_path)
    _stale_full(P, segs)
    story = P / "story_bible.json"
    story.write_text(json.dumps({"world_rules": {pp.MF2_KEY: True}}), encoding="utf-8")   # flags-only seed
    code, info = pd.auto_run(P, _fake_model(P, segs, man))
    assert code == pd.EXIT_BLOCKED, info["summary"]
    assert "stale segmentation" in info["summary"] and "re-run `preprod prepare`" in info["summary"]
    rep = _load(P, "preprod/director/MODEL_FIRST_REPORT.json")
    assert rep["rounds"] == 0 and any(f["class"] == rv.SEGMENT_SPEAKER_MERGE for f in rep["open"])


# farmer25_s3 input/farmer_ch05_06.srt cues 8-11: one narrator's rolling captions, every cue on screen with the last
ROLLING_NARRATOR_SRT = """8
00:00:20,840 --> 00:00:25,520
Three generations, 80 acres,

9
00:00:23,640 --> 00:00:28,120
Andre's father had worked that land

10
00:00:25,520 --> 00:00:29,560
until his hands bled. His grandfather

11
00:00:28,120 --> 00:00:31,960
before that.
"""
STALE_NARRATOR = {"id": "L0001", "kind": "text", "start_s": 20.84, "end_s": 27.0, "turn_start": True, "cues": [8, 9, 10],
                  "text": "Three generations, 80 acres, Andre's father had worked that land until his hands bled."}
# cues 34-35 / 40-41 (same track): a quote the narrator opened and the next cue closes, a quote after a speech verb
QUOTE_SRT = """34
00:01:16,000 --> 00:01:20,000
"Your uncle's that scared farmer on

35
00:01:18,000 --> 00:01:22,000
TikTok," the kid said.

40
00:01:30,000 --> 00:01:33,000
He looked up and asked,

41
00:01:31,000 --> 00:01:35,000
"Uncle Andre, are we nothing?"
"""


def test_single_narrator_rolling_caption_is_one_speaker_under_mf2(tmp_path):
    src = tmp_path / "s.srt"
    src.write_text(ROLLING_NARRATOR_SRT, encoding="utf-8")
    off, _ = pp.segment_srt(src)                                        # flag off: D7 split unchanged
    assert [s["text"] for s in off if s.get("overlap_split")] == [
        "Andre's father had worked that land until his hands bled."]
    on, _ = pp.segment_srt(src, mf2=True)
    assert not any(s.get("overlap_split") for s in on)
    assert [s["text"] for s in on] == [STALE_NARRATOR["text"], "His grandfather before that."]
    assert pp.speaker_turn_merges([STALE_NARRATOR], on) == []
    src.write_text(QUOTE_SRT, encoding="utf-8")
    on, _ = pp.segment_srt(src, mf2=True)
    assert not any(s.get("overlap_split") for s in on)
    assert [s["text"] for s in on] == ["\"Your uncle's that scared farmer on TikTok,\" the kid said.",
                                       "He looked up and asked, \"Uncle Andre, are we nothing?\""]


@pytest.mark.parametrize("first,second", [
    ("Well, well, look who finally", "I'll take it. Three words."),     # s3 L0043: cut off, no clause comma
    ("Well, well, look who fin-", "I'll take it."),                     # an interruption dash
    ('"Well, well, look who finally', '"Get out," he said.'),            # the next cue opens its own quote
    ('"Well, well, look who finally"', "Nobody asked you."),             # the quote closed in the previous cue
    ("The clerk handed the envelope to", "Mr. Holden, wait."),
])
def test_mf2_punctuation_rule_still_splits_an_unproven_second_voice(tmp_path, first, second):
    cues = [("00:00:05,000 --> 00:00:09,000", first), ("00:00:07,000 --> 00:00:11,000", second)]
    src = tmp_path / "s.srt"
    src.write_text("\n".join(f"{i}\n{t}\n{x}\n" for i, (t, x) in enumerate(cues, 1)), encoding="utf-8")
    segs, _ = pp.segment_srt(src, mf2=True)
    split = [s for s in segs if s.get("overlap_split")]
    assert len(split) == 1 and second.startswith(split[0]["text"]) and split[0]["turn_start"]


def _stale_project(tmp_path, srt, stale):
    tmp_path.mkdir()
    P, _, man = _finished(tmp_path)
    Path(man["source_path"]).write_text(srt, encoding="utf-8")
    for name in ("segments.json", "segments_full.json"):
        pp._write_json(P / "preprod" / name, [stale])
    return P, [{"beat_id": "B001", "segment_ids": [stale["id"]]}]


def test_review_passes_a_narrator_rolling_caption_and_still_blocks_a_real_two_speaker_merge(tmp_path):
    P, beats = _stale_project(tmp_path / "narr", ROLLING_NARRATOR_SRT, STALE_NARRATOR)
    assert rv._segment_rows(P, _mf2(), beats) == []
    P, beats = _stale_project(tmp_path / "duo", L0043_SRT, STALE_L0043)
    rows = rv._segment_rows(P, _mf2(), beats)
    assert [(r["class"], r["severity"], r["beat_id"]) for r in rows] == [(rv.SEGMENT_SPEAKER_MERGE, "HARD", "B001")]
    assert rv._segment_rows(P, _mf2(False), beats) == []


def test_prepare_uses_the_mf2_segmenter_only_when_the_project_has_the_flag(tmp_path):
    src = tmp_path / "s.srt"
    src.write_text(ROLLING_NARRATOR_SRT, encoding="utf-8")
    off = pp.prepare(tmp_path / "off", src)
    assert len(off["overlap_splits"]) == 1                              # flag off: unchanged D7 output
    on_dir = tmp_path / "on"
    on_dir.mkdir()
    (on_dir / "story_bible.json").write_text(json.dumps({"world_rules": {pp.MF2_KEY: True}}), encoding="utf-8")
    assert pp.prepare(on_dir, src)["overlap_splits"] == []


# ------------------------------------------------------------------------------------------------ item 2
RED_BRIDGE = {"action_summary": "Deborah places the steaming mug into Andre's hands and sits.",
              "opening_state": "Deborah beside the bench, the mug in her hands.",
              "characters_present": ["CHAR_ANDRE"]}


def _bridge_finish(P, mf2):
    beats = _load(P, "beats.json")
    anchor = beats[3]["beat_id"]
    pd.director_answer(P, 1).write_text(json.dumps({"round": 1, "ops": [
        {"op": "insert_bridge", "after": anchor, "why": "the mug reaches Andre", "fields": RED_BRIDGE}]}),
        encoding="utf-8")
    code, rep = pp.finish(P, flag_overrides={pp.MF2_KEY: True} if mf2 else None)
    assert code == 0, rep.get("error")
    return anchor, rep


def _worked(P):
    """The beat list restage works on: beats.directed.json under director_pass (a model-first film), else beats.json."""
    d = P / "beats.directed.json"
    data = _load(P, "beats.directed.json") if d.is_file() else _load(P, "beats.json")
    return data.get("beats") if isinstance(data, dict) else data


def test_red_bridge_is_restaged_as_itself_and_the_parent_is_left_alone(tmp_path):
    P, _, _ = _finished(tmp_path)
    parent_before = {b["beat_id"]: b for b in _worked(P)}
    anchor, rep = _bridge_finish(P, mf2=True)
    bridge_id = f"{anchor}__mf_bridge1"
    beats = {b["beat_id"]: b for b in _worked(P)}
    assert [r["beat_id"] for r in rep["restaged"] if "mf_bridge" in r["shot_id"]] == [bridge_id]
    assert beats[bridge_id].get("restage_from") and "mug" not in beats[bridge_id]["action_summary"].split("hands")[0]
    assert beats[anchor].get("restage_from") == parent_before[anchor].get("restage_from")
    assert beats[anchor]["action_summary"] == parent_before[anchor]["action_summary"]
    shot = next(s for s in _load(P, "shots_manifest.json")["shots"] if s["beat_id"] == bridge_id)
    assert pp.rating_level(shot["generability"]) != "RED"


def test_flag_off_keeps_the_old_parent_restage(tmp_path):
    P, _, _ = _finished(tmp_path)
    anchor, rep = _bridge_finish(P, mf2=False)
    # the old bug, kept with the flag off: each restage round rewrites the parent and the bridge stays RED
    assert {r["beat_id"] for r in rep["restaged"] if "mf_bridge" in r["shot_id"]} == {anchor}
    shot = next(s for s in _load(P, "shots_manifest.json")["shots"] if s["beat_id"] == f"{anchor}__mf_bridge1")
    assert pp.rating_level(shot["generability"]) == "RED"


@pytest.mark.parametrize("source", [None, "B005__mf_bridge1"])
def test_dp_insert_on_mf_bridge_keeps_legacy_restage_target(source):
    bid = "B005__mf_bridge1__dp_listener1"
    shot = {"beat_id": bid, "staging": {"source_beat_id": source} if source else {}}
    assert pp._restage_beat_id(shot, {bid: {}}, True) == pp._source_beat_id(shot)


def test_red_shot_open_names_the_red_reasons_only_with_the_flag():
    gen = {"level": "RED", "reasons": [
        {"level": "RED", "phase": "action", "family": "hands on small object", "evidence": "places the steaming mug"},
        {"level": "AMBER", "phase": "action", "family": "walks in/out", "evidence": "walks"}]}
    beats = [{"beat_id": "B005__mf_bridge1", "chapter_id": "CH01", "characters_present": []}]
    manifest = {"shots": [{"shot_id": "S005__mf_bridge1", "beat_id": "B005__mf_bridge1", "generability": gen}]}
    for on in (False, True):
        bible = {"characters": [], "locations": [], **_mf2(on)}
        red = [f for f in rv.code_checks(beats, bible, manifest) if f["class"] == "RED_SHOT_OPEN"]
        assert len(red) == 1
        if on:
            assert 'hands on small object (action: "places the steaming mug")' in red[0]["finding"]
            assert "walks in/out" not in red[0]["finding"]
        else:
            assert red[0]["finding"] == "shot is still RED after restage"


def test_bridge_beat_reads_only_its_own_window_and_carries_the_parent_state():
    m = cs.window_matcher(_mf2(), ScreenplayCompiler._match_window_key)
    raw = ScreenplayCompiler._match_window_key
    assert cs.window_matcher(_mf2(False), raw) is raw
    assert m("B005", "CH01", "B005__mf_bridge1") == (False, False)
    assert m("B005__mf_bridge1", "CH01", "B005__mf_bridge1") == (True, False)
    assert m("B003-B010", "CH01", "B005__mf_bridge1") == (True, False)
    assert m("B003-B005", "CH01", "B005__mf_bridge1") == (False, False)
    assert m("CH01", "CH01", "B005__mf_bridge1") == (False, True)
    for key in ("B005", "B003-B005", "CH01", "B005__mf_bridge1"):   # every other beat: exactly as before
        assert m(key, "CH01", "B005") == raw(key, "CH01", "B005")
        assert m(key, "CH01", "B005__mf_split1") == raw(key, "CH01", "B005__mf_split1")

    def bible(on):
        return {**_mf2(on), "props_ledger": [{"id": "PROP_MUG", "name": "mug", "keywords": ["mug"], "state_tracking": {
            "B005": "on the tray in Deborah's hands", "B005__mf_bridge1": "in Andre's hands"}}]}
    beats = [{"beat_id": "B005", "chapter_id": "CH01"}, {"beat_id": "B005__mf_bridge1", "chapter_id": "CH01"},
             {"beat_id": "B006", "chapter_id": "CH01"}]
    off = cs.resolve(bible(False), beats, raw)
    on = cs.resolve(bible(True), beats, raw)
    assert off[1]["state_out"]["PROP_MUG"] == "on the tray in Deborah's hands"     # the parent window leaked in
    assert on[1]["state_in"]["PROP_MUG"] == "on the tray in Deborah's hands"       # carried from B005
    assert on[1]["state_out"]["PROP_MUG"] == "in Andre's hands" and "PROP_MUG" in on[1]["changed"]
    assert on[2]["state_in"]["PROP_MUG"] == "in Andre's hands"
    beats2 = [beats[0], beats[1]]
    b2 = bible(True)
    del b2["props_ledger"][0]["state_tracking"]["B005__mf_bridge1"]
    st = cs.resolve(b2, beats2, raw)
    assert st[1]["state_in"] == st[1]["state_out"] == {"PROP_MUG": "on the tray in Deborah's hands"}


@pytest.mark.parametrize("on", [False, True])
def test_bridge_prop_windows_agree_in_take_chaining_and_keyframe_refs(on):
    bible = _mf2(on)
    prop = {"id": "PROP_MUG", "name": "mug", "state_tracking": {
        "B005": "in Deborah's hands", "B005__mf_bridge1": "in Andre's hands"}}
    shot = {"beat_id": "B005__mf_bridge1", "chapter_id": "CH01"}
    expected = "in Andre's hands" if on else "in Deborah's hands"
    _, match = KeyframeComposer._pack_callables(bible)
    assert ref_pack.prop_state_in_shot(prop, shot, match) == expected
    bible.update(characters=[{"id": "C1", "name": "Deborah"}, {"id": "C2", "name": "Andre"}],
                 props_ledger=[prop])
    shot.update(shot_id="S1", order=1, location="LOC", characters_present=["C1", "C2"])
    state = tc.continuity_states(bible, [], [shot])["S1"]
    assert "mug" in state["characters"]["C2" if on else "C1"]["held_props"]
    assert state["derivation"] == tc.DERIVATION + int(on)
    bible["world_rules"][pp.MF2_KEY] = False
    old = tc.continuity_states(bible, [], [shot])["S1"]
    previous = {"continuity": {**old, "sentence": tc.continuity_sentence(old)}}
    assert tc._stale_derivation(previous, state) is on


@pytest.mark.parametrize("on", [False, True])
@pytest.mark.parametrize("carried,bridge_state,want_ref", [
    ("on the table", None, True),
    ("on the table", "gone", True),
    ("gone", "on the table", False),
])
def test_bridge_prop_sheet_uses_inherited_start_state(tmp_path, on, carried, bridge_state, want_ref):
    bible = _mf2(on)
    bible["world_rules"].update(ref_pack_v2=True, causal_state_v1=True)
    tracking = {"B005": carried}
    if bridge_state is not None:
        tracking["B005__mf_bridge1"] = bridge_state
    prop = {"id": "PROP_MUG", "name": "mug", "keywords": ["mug"], "state_tracking": tracking}
    bible["props_ledger"] = [prop]
    beats = [{"beat_id": "B005", "chapter_id": "CH01"},
             {"beat_id": "B005__mf_bridge1", "chapter_id": "CH01",
              "action_summary": "The mug stays on the table."}]
    state = cs.resolve(bible, beats, ScreenplayCompiler._match_window_key)[1]
    assert state["state_in"] == {"PROP_MUG": carried}
    sheet = tmp_path / "PROP_MUG__sheet.png"
    sheet.write_bytes(b"prop sheet fixture")
    _, match = KeyframeComposer._pack_callables(bible)
    refs = ref_pack.select_refs(bible, {**beats[1], **state}, tmp_path, tmp_path, match=match)
    assert [r.path for r in refs] == ([sheet] if want_ref else [])


# ------------------------------------------------------------------------------------------------ item 3
def test_fingerprint_carries_the_code_version_only_with_the_flag(tmp_path, monkeypatch):
    P, _, _ = _finished(tmp_path)
    extra = {"audio": "native_drama", "cut": False, "director": True}
    off = pd._fingerprint(P, extra)
    monkeypatch.setattr(pd, "_CODE_VERSION", "code-a")
    assert pd._fingerprint(P, extra) == off                 # flag off: no code in the fingerprint
    bible = _load(P, "story_bible.json")
    bible["world_rules"][pp.MF2_KEY] = True
    (P / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    a = pd._fingerprint(P, extra)
    monkeypatch.setattr(pd, "_CODE_VERSION", "code-b")
    assert a != off and pd._fingerprint(P, extra) != a      # a code change -> finish + review again
    monkeypatch.setattr(pd, "_CODE_VERSION", None)
    assert len(pd.code_version()) == 64 and pd.code_version() == pd.code_version()


def test_mf2_fingerprint_tracks_source_and_selected_segments(tmp_path):
    P, _, man = _finished(tmp_path)
    bible = _load(P, "story_bible.json")
    extra = {"audio": "native_drama", "cut": False, "director": True}
    for on in (False, True):
        bible["world_rules"][pp.MF2_KEY] = on
        pp._write_json(P / "story_bible.json", bible)
        for path in (P / "preprod/segments.json", P / "preprod/segments_full.json",
                     Path(man["source_path"])):
            before = pd._fingerprint(P, extra)
            with path.open("a", encoding="utf-8") as fh:
                fh.write("\n")
            assert (pd._fingerprint(P, extra) != before) is on


def test_auto_reviews_again_after_a_code_change(tmp_path, monkeypatch, no_fact_audit):
    P, segs, man = _prepared(tmp_path)
    (P / "story_bible.json").write_text(json.dumps({"world_rules": {pp.MF2_KEY: True}}), encoding="utf-8")
    call = _fake_model(P, segs, man)
    monkeypatch.setattr(pd, "_CODE_VERSION", "code-a")
    code, info = pd.auto_run(P, call)
    assert code in (pd.EXIT_PASS, pd.EXIT_WARN), info["summary"]
    finishes = []
    real = pp.finish
    monkeypatch.setattr(pp, "finish", lambda *a, **k: finishes.append(1) or real(*a, **k))
    pd.auto_run(P, call)
    assert finishes == []                                   # same code, same answers: the PASS stands
    monkeypatch.setattr(pd, "_CODE_VERSION", "code-b")
    code, info = pd.auto_run(P, call)
    assert finishes == [1] and code in (pd.EXIT_PASS, pd.EXIT_WARN), info["summary"]


# ------------------------------------------------------------------------------------------------ flag off
def test_flag_off_finish_is_byte_identical_with_the_mf2_paths_disabled(tmp_path, monkeypatch):
    P, _, _ = _finished(tmp_path)
    _bridge_finish(P, mf2=False)
    names = ("beats.json", "story_bible.json", "shots_manifest.json", "preprod_report.json")
    monkeypatch.setattr(pp, "_now_iso", lambda: "2026-11-28T00:00:00Z")
    monkeypatch.setattr(rv.time, "perf_counter", lambda: 1.0)
    pp.finish(P)
    before = {n: (P / n).read_bytes() for n in names}
    # the new paths replaced by the old code: the flag-off output must not move
    monkeypatch.setattr(pp, "_restage_beat_id", lambda shot, by_id, mf2: pp._source_beat_id(shot))
    monkeypatch.setattr(cs, "window_matcher", lambda bible, match: match)
    monkeypatch.setattr(pp, "speaker_turn_merges", lambda *a: pytest.fail("speaker check ran with the flag off"))
    pp.finish(P)
    after = {n: (P / n).read_bytes() for n in names}
    assert after == before
    assert pp.MF2_KEY not in json.loads(after["story_bible.json"])["world_rules"]
    rev = rv.code_checks(json.loads(after["beats.json"]), json.loads(after["story_bible.json"]),
                         json.loads(after["shots_manifest.json"]))
    assert all(f["finding"] == "shot is still RED after restage" for f in rev if f["class"] == "RED_SHOT_OPEN")


@pytest.mark.parametrize("flag", [None, False])
def test_flag_off_review_auto_and_fingerprint_match_legacy_bytes(tmp_path, monkeypatch, no_fact_audit, flag):
    import hashlib
    P, segs, man = _prepared(tmp_path)
    if flag is False:
        pp._write_json(P / "story_bible.json", {"world_rules": {pp.MF2_KEY: False}})
    monkeypatch.setattr(pp, "_now_iso", lambda: "2026-11-28T00:00:00Z")
    monkeypatch.setattr(rv.time, "perf_counter", lambda: 1.0)
    call = _fake_model(P, segs, man)
    result = pd.auto_run(P, call)
    paths = [P / rv.REPORT_FILE, P / "PREPROD_REVIEW.md", pd.director_dir(P) / "MODEL_FIRST_REPORT.json"]
    before = {p: p.read_bytes() for p in paths}
    extra = {"audio": "native_drama", "cut": False, "director": True}
    legacy = hashlib.sha256(json.dumps(extra, sort_keys=True).encode())
    files = [pp.resolve_preprod_path(P, man["bible"]["answer"])] + [
        pp.resolve_preprod_path(P, c["answer"]) for c in man["chunks"]] + pd.patch_files(P)
    for f in files:
        legacy.update(f.name.encode())
        legacy.update(f.read_bytes() if f.is_file() else b"-")
    assert pd._fingerprint(P, extra) == legacy.hexdigest()
    rv.review_gate(P, code_only=True)
    review = (P / rv.REPORT_FILE).read_bytes()
    # Restore the full review before checking the cached auto path.
    rv.review_gate(P)
    before = {p: p.read_bytes() for p in paths}
    monkeypatch.setattr(pd, "_mf2_project", lambda p: False)
    monkeypatch.setattr(rv, "_segment_rows", lambda *args: [])
    monkeypatch.setattr(cs, "window_matcher", lambda bible, match: match)
    assert pd.auto_run(P, call) == result
    assert {p: p.read_bytes() for p in paths} == before
    rv.review_gate(P, code_only=True)
    assert (P / rv.REPORT_FILE).read_bytes() == review


def test_same_start_cues_merged_into_one_segment_still_block():
    # Two cues that start together, merged into one old segment, are still a speaker merge.
    old = [{"id": "SEG_001", "text": "Please wait I'll take it.", "start_s": 0.0, "end_s": 3.0, "cues": [1, 2]}]
    fresh = [{"id": "SEG_001", "text": "Please wait", "start_s": 0.0, "end_s": 3.0, "cues": [1]},
             {"id": "SEG_002", "text": "I'll take it.", "start_s": 0.0, "end_s": 3.0, "cues": [2],
              "turn_start": True}]
    assert [m["turn_text"] for m in pp.speaker_turn_merges(old, fresh)] == ["I'll take it."]
