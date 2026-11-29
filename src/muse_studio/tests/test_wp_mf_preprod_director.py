"""WP-MF model-first pre-production (core/preprod_director.py): patch ops and their guards, the finish overlay
(flags + replay), the `preprod auto` loop (converge, rejected answer, no progress) and flag-off byte identity.
Offline: tmp_path only, fake model callables, no provider, no browser."""

import copy
import json
import re
from pathlib import Path

import pytest

from muse_studio.core import blocking
from muse_studio.core import preprod as pp
from muse_studio.core import preprod_director as pd
from muse_studio.core import preprod_review as rv
from muse_studio.tests.test_preprod_fast import _bible, _good_beats, _write


# ------------------------------------------------------------------------------------------------ fixtures
MUST = "a red pickup truck parked beside the ring"


def _seeded_bible():
    b = _bible()
    b["must_show"] = [{"what": "Andre and Bryce face each other in the ring", "chapter_id": "CH01"}, {"what": MUST}]
    return b


def _seeded_build(segs):
    """Chunk answers with seeded defects: day/night flip inside one scene, a towel nobody tracks, a must_show row
    no beat shows (S1) and - via the fake continuity lens - Bryce popping in at L0005 without an entry (S1)."""
    base = _good_beats(segs)
    by = {s["id"]: s for s in segs}

    def build(ch):
        out = base(ch)
        for b in out:
            sid = (b.get("narration") or b.get("dialogue") or b.get("sound") or [None])[0]
            text = by[sid]["text"] if sid else ""
            b["action_summary"] = f"Beat on '{text[:30]}'."
            if sid == "L0001":
                b["opening_state"] = "Night over the ring; Andre screen-left, Bryce screen-right, hands empty."
            if sid == "L0002":
                b["opening_state"] = "Bright daylight; Andre screen-left, Bryce screen-right, hands empty."
            if sid == "L0007":
                b["action_summary"] = "Andre wipes his feet, a towel over his shoulder, and waits."
        return out
    return build


def _fake_model(P, segs, man, director=None, lens=None):
    """One callable for every task kind of `preprod auto`."""
    chunks = {c["chunk_id"]: c for c in man["chunks"]}
    build = _seeded_build(segs)

    def call(prompt):
        if "story bible for" in prompt:
            return json.dumps(_seeded_bible())
        m = re.search(r"beats for (chunk_\d+)", prompt)
        if m:
            return json.dumps({"chunk_id": m.group(1), "beats": build(chunks[m.group(1)])})
        m = re.search(r"review_(continuity|story_flow|generability)_(\w+?)\.json", prompt)
        if m:
            findings = (lens or _lens_popin)(P, m.group(1), m.group(2))
            return json.dumps({"lens": m.group(1), "chapter_id": m.group(2), "findings": findings})
        m = re.search(r"Pre-production director, round (\d+)", prompt)
        assert m, prompt[:200]
        return json.dumps((director or _director_fix)(P, int(m.group(1)), prompt))
    return call


def _load(P, name):
    return json.loads((P / name).read_text(encoding="utf-8"))


def _speaker_beat(P, name):
    return next(b for b in _load(P, "beats.json") if b.get("speaker") == name)


def _lens_popin(P, lens, chapter):
    """Continuity lens: Bryce speaks at his first line without an authored entry -> HARD, no patch (the director
    must author it)."""
    if lens != "continuity":
        return []
    b = _speaker_beat(P, "Bryce Holden")
    if "CHAR_BRYCE" in ((b.get("blocking") or {}).get("enters") or []):
        return []
    return [{"beat_id": b["beat_id"], "severity": "HARD", "class": "PRESENCE_POP_IN",
             "finding": "Bryce is in frame with no entry shown"}]


def _director_fix(P, rnd, prompt):
    """A director that fixes every open finding it is shown, by class."""
    beats = _load(P, "beats.json")
    ops = []
    keys = re.findall(r"^- `([^`]+)` \| (S\d)", prompt, re.M)
    for key, _sev in keys:
        source, cls, beat_id, _shot = key.split("|")
        if cls == "MUST_SHOW_UNSHOWN":
            ops.append({"op": "set", "beat_id": beats[0]["beat_id"],
                        "fields": {"action_summary": f"Wide on the fair: {MUST}; Andre walks to the ring."}})
            ops.append({"op": "must_show", "index": 1, "plant_beat": beats[0]["beat_id"],
                        "payoff_beat": beats[-1]["beat_id"]})
        elif cls == "DAY_NIGHT_CONTRADICTION":
            for b in beats[:3]:
                ops.append({"op": "set", "beat_id": b["beat_id"], "fields": {
                    "opening_state": "Under the floodlights; Andre screen-left, Bryce screen-right, hands empty.",
                    "time_of_day": "night"}})
        elif cls == "PROP_NO_CUSTODY":
            ops.append({"op": "set", "beat_id": beat_id, "fields": {"prop_states": {"PROP_TOWEL": "over Andre's "
                                                                                                 "left shoulder"}}})
        elif cls == "PRESENCE_POP_IN":
            ops.append({"op": "set", "beat_id": beat_id, "fields": {"blocking": {"enters": ["CHAR_BRYCE"]}}})
        elif cls in ("MISSING_CARRIER", "MUST_SHOW_VOICE_ONLY"):
            pass   # neutralised in the fixture (story-fact audit has its own tests)
        else:
            ops.append({"op": "waive", "finding": key, "reason": "fixture: not part of the seeded defects"})
    return {"round": rnd, "ops": ops}


@pytest.fixture
def no_fact_audit(monkeypatch):
    monkeypatch.setattr(rv, "story_fact_findings", lambda project_dir, **kw: [])


def _prepared(tmp_path):
    P = tmp_path / "proj"
    pp.prepare(P, _write(tmp_path))
    segs = _load(P, "preprod/segments.json")
    man = _load(P, "preprod/manifest.json")
    return P, segs, man


def _finished(tmp_path, flag=True):
    P, segs, man = _prepared(tmp_path)
    call = _fake_model(P, segs, man)
    assert not pp.run_with_callable(P, call, max_workers=2)["errors"]
    code, rep = pp.finish(P, flag_overrides={pd.FLAG: True} if flag else None)
    assert code == 0, rep.get("error") or rep.get("validation")
    return P, segs, man


def _state(P):
    return _load(P, "beats.json"), _load(P, "story_bible.json"), _load(P, "preprod/segments.json")


# ------------------------------------------------------------------------------------------------ patch ops
def test_set_whitelisted_field_applies_and_rebuilds_contract(tmp_path):
    P, _, _ = _finished(tmp_path, flag=False)
    beats, bible, segs = _state(P)
    andre = next(b for b in beats if b.get("speaker") == "Andre Quinn")
    nb, nbeats, rec, errs = pd.apply_ops(bible, beats, [
        {"op": "set", "beat_id": andre["beat_id"], "fields": {"listener_anchor": "OFF_FRAME", "time_of_day": "night",
                                                              "prop_states": {"PROP_TOWEL": "folded on the rope"}}}],
        segs)
    assert errs == [] and rec["applied"] == 1
    got = next(b for b in nbeats if b["beat_id"] == andre["beat_id"])
    assert got["listener_anchor"] == "OFF_FRAME" and got["time_of_day"] == "night"
    assert "listener OFF_FRAME" in got["contract"] and "PROP_TOWEL: folded on the rope" in got["contract"]
    towel = next(p for p in nb["props_ledger"] if p["id"] == "PROP_TOWEL")
    assert towel["state_tracking"][andre["beat_id"]] == "folded on the rope"
    assert beats == _state(P)[0]   # inputs untouched


@pytest.mark.parametrize("fields", [{"dialogue": "Mr. Holden, I am here for the money."},
                                    {"narration": "Something else."}, {"sound_cues": ["boos"]},
                                    {"speaker": "Bryce Holden"}, {"segment_ids": []}, {"source_start_s": 0.0}])
def test_source_text_and_non_whitelisted_fields_are_rejected(tmp_path, fields):
    P, _, _ = _finished(tmp_path, flag=False)
    beats, bible, segs = _state(P)
    bid = next(b for b in beats if b.get("dialogue"))["beat_id"]
    nb, nbeats, _, errs = pd.apply_ops(bible, beats, [{"op": "set", "beat_id": bid, "fields": fields}], segs)
    assert errs and nbeats is beats and nb is bible


def test_source_guard_catches_changed_words_and_order(tmp_path):
    P, _, _ = _finished(tmp_path, flag=False)
    beats, _, segs = _state(P)
    edited = copy.deepcopy(beats)
    d = next(b for b in edited if b.get("dialogue"))
    d["dialogue"] = d["dialogue"].rstrip(".") + " again."
    assert any("source text changed" in e for e in pd.source_guard(beats, edited, segs))
    swapped = copy.deepcopy(beats)
    swapped[0], swapped[1] = swapped[1], swapped[0]
    assert any("segment order" in e for e in pd.source_guard(beats, swapped, segs))
    assert pd.source_guard(beats, copy.deepcopy(beats), segs) == []


def test_merge_then_split_keep_text_and_segments(tmp_path):
    P, _, _ = _finished(tmp_path, flag=False)
    beats, bible, segs = _state(P)
    a, b = beats[1]["beat_id"], beats[2]["beat_id"]
    _, merged, _, errs = pd.apply_ops(bible, beats, [{"op": "merge", "beat_ids": [a, b],
                                                      "fields": {"action_summary": "One push."}}], segs)
    assert errs == []
    m = merged[1]
    assert m["beat_id"] == f"{a}__mf_merge" and m["shot_id"].endswith("__mf_merge")
    assert m["segment_ids"] == beats[1]["segment_ids"] + beats[2]["segment_ids"]
    assert m["narration"] == f"{beats[1]['narration']} {beats[2]['narration']}"
    assert m["mf_merged_from"] == [a, b] and len(merged) == len(beats) - 1
    # unchanged beats keep their ids
    assert [x["beat_id"] for x in merged if "__mf_" not in x["beat_id"]] == [x["beat_id"] for x in beats
                                                                            if x["beat_id"] not in (a, b)]
    _, split, _, errs = pd.apply_ops(bible, merged, [{"op": "split", "beat_id": m["beat_id"], "parts": [
        {"segment_ids": beats[1]["segment_ids"]}, {"segment_ids": beats[2]["segment_ids"],
                                                   "fields": {"framing": "close-up"}}]}], segs)
    assert errs == []
    assert [x["narration"] for x in split[1:3]] == [beats[1]["narration"], beats[2]["narration"]]
    assert split[2]["framing"] == "Close-up" and split[1]["beat_id"].endswith("__mf_split1")


def test_merge_refuses_two_speakers_and_non_adjacent(tmp_path):
    P, _, _ = _finished(tmp_path, flag=False)
    beats, bible, segs = _state(P)
    ids = [b["beat_id"] for b in beats]
    dlg = [b["beat_id"] for b in beats if b.get("dialogue")]
    _, _, _, errs = pd.apply_ops(bible, beats, [{"op": "merge", "beat_ids": dlg}], segs)
    assert errs and "speaker" in errs[0]
    _, _, _, errs = pd.apply_ops(bible, beats, [{"op": "merge", "beat_ids": [ids[0], ids[2]]}], segs)
    assert errs and "adjacent" in errs[0]


def test_split_must_partition_in_order(tmp_path):
    P, _, _ = _finished(tmp_path, flag=False)
    beats, bible, segs = _state(P)
    a, b = beats[1]["beat_id"], beats[2]["beat_id"]
    _, merged, _, _ = pd.apply_ops(bible, beats, [{"op": "merge", "beat_ids": [a, b]}], segs)
    rev = [{"segment_ids": beats[2]["segment_ids"]}, {"segment_ids": beats[1]["segment_ids"]}]
    _, _, _, errs = pd.apply_ops(bible, merged, [{"op": "split", "beat_id": merged[1]["beat_id"], "parts": rev}], segs)
    assert errs and "partition" in errs[0]


def test_insert_bridge_is_silent_and_keeps_coverage(tmp_path):
    P, _, _ = _finished(tmp_path, flag=False)
    beats, bible, segs = _state(P)
    anchor = beats[3]["beat_id"]
    _, nbeats, _, errs = pd.apply_ops(bible, beats, [{"op": "insert_bridge", "after": anchor, "why": "Bryce walks in",
                                                      "fields": {"action_summary": "Bryce ducks through the ropes.",
                                                                 "opening_state": "Bryce outside the ropes.",
                                                                 "characters_present": ["CHAR_BRYCE"],
                                                                 "blocking": {"enters": ["CHAR_BRYCE"]}}}], segs)
    assert errs == []
    br = nbeats[4]
    assert br["beat_id"] == f"{anchor}__mf_bridge1" and br["segment_ids"] == []
    assert not br.get("dialogue") and not br.get("narration") and br["blocking"] == {"enters": ["CHAR_BRYCE"]}
    assert pp.coverage_check(segs, nbeats)["passed"]


def test_bible_ops_location_graph_character_state_must_show(tmp_path):
    P, _, _ = _finished(tmp_path, flag=False)
    beats, bible, segs = _state(P)
    bid = beats[2]["beat_id"]
    good = {"locations": {"LOC_RING": {"time_variants": {"night": "white floodlights"}}}, "edges": []}
    nb, _, _, errs = pd.apply_ops(bible, beats, [
        {"op": "location_graph", "location_graph": good},
        {"op": "character_state", "character_id": "CHAR_ANDRE", "window": bid, "attrs": {"dirty": "dust on feet"}},
        {"op": "must_show", "index": 0, "plant_beat": beats[0]["beat_id"], "payoff_beat": bid}], segs)
    assert errs == []
    assert nb["location_graph"] == good
    assert next(c for c in nb["characters"] if c["id"] == "CHAR_ANDRE")["character_state"][bid] == {
        "dirty": "dust on feet"}
    assert nb["must_show"][0]["plant_beat"] == beats[0]["beat_id"]
    bad = {"locations": {"LOC_NOWHERE": {}}, "edges": []}
    _, _, _, errs = pd.apply_ops(bible, beats, [{"op": "location_graph", "location_graph": bad}], segs)
    assert errs and "location_graph invalid" in errs[0]
    _, _, _, errs = pd.apply_ops(bible, beats, [{"op": "character_state", "character_id": "CHAR_ANDRE",
                                                 "window": "B999", "attrs": {"wet": "soaked"}}], segs)
    assert errs


def test_prop_locations_and_scene_blocking_ops(tmp_path):
    P, _, _ = _finished(tmp_path, flag=False)
    beats, bible, segs = _state(P)
    pid = bible["props_ledger"][0]["id"]
    loc = bible["locations"][0]["id"]
    key = blocking.scene_keys(beats)[0]
    cid = bible["characters"][0]["id"]
    nb, _, _, errs = pd.apply_ops(bible, beats, [
        {"op": "prop", "prop_id": pid, "locations": [loc, loc]},
        {"op": "scene_blocking", "scene_id": key, "present": [cid],
         "marks": {cid: {"side": "screen-left", "depth": "mid"}}}], segs)
    assert errs == []
    assert next(p for p in nb["props_ledger"] if p["id"] == pid)["locations"] == [loc]
    assert nb["scene_blocking"][key] == {"present": [cid], "marks": {cid: {"side": "left", "depth": "mid"}}}
    assert "locations" not in next(p for p in bible["props_ledger"] if p["id"] == pid)  # input untouched
    for bad in ({"op": "prop", "prop_id": "PROP_NOPE", "locations": [loc]},
                {"op": "prop", "prop_id": pid, "locations": []},
                {"op": "prop", "prop_id": pid, "locations": ["LOC_NOWHERE"]},
                {"op": "scene_blocking", "scene_id": "NOPE", "present": [cid]},
                {"op": "scene_blocking", "scene_id": key, "present": ["CHAR_NOPE"]},
                {"op": "scene_blocking", "scene_id": key, "present": [cid], "marks": {cid: {"side": "up"}}}):
        _, _, _, errs = pd.apply_ops(bible, beats, [bad], segs)
        assert errs, bad


def test_carry_flag_keeps_written_flag_only(tmp_path):
    (tmp_path / "story_bible.json").write_text(json.dumps({"world_rules": {pd.FLAG: True}}), encoding="utf-8")
    bible = {"world_rules": {}}
    pd.carry_flag(tmp_path, bible)
    assert bible["world_rules"][pd.FLAG] is True
    (tmp_path / "story_bible.json").write_text(json.dumps({"world_rules": {}}), encoding="utf-8")
    bible = {"world_rules": {}}
    pd.carry_flag(tmp_path, bible)
    assert pd.FLAG not in bible["world_rules"]
    pd.carry_flag(tmp_path / "missing", bible)
    assert bible == {"world_rules": {}}


def test_waive_never_s1_and_only_open_keys(tmp_path):
    P, _, _ = _finished(tmp_path, flag=False)
    beats, bible, segs = _state(P)
    keys = {"code|MUST_SHOW_UNSHOWN|-|-": "S1", "code|DUPLICATE_ACTION|B002|-": "S2"}
    _, _, rec, errs = pd.apply_ops(bible, beats, [{"op": "waive", "finding": "code|DUPLICATE_ACTION|B002|-",
                                                   "reason": "two different pushes"}], segs, open_keys=keys)
    assert errs == [] and rec["waived"]
    _, _, _, errs = pd.apply_ops(bible, beats, [{"op": "waive", "finding": "code|MUST_SHOW_UNSHOWN|-|-",
                                                 "reason": "x"}], segs, open_keys=keys)
    assert errs and "S1" in errs[0]
    _, _, _, errs = pd.apply_ops(bible, beats, [{"op": "waive", "finding": "code|NOPE|-|-", "reason": "x"}], segs,
                                 open_keys=keys)
    assert errs


# ------------------------------------------------------------------------------------------------ finish overlay
def test_flag_on_writes_directing_flags_but_keeps_explicit_false():
    bible = {"world_rules": {pd.FLAG: True, "payoff_v1": False}}
    added = pd.write_directing_flags(bible)
    assert "payoff_v1" not in added and bible["world_rules"]["payoff_v1"] is False
    assert all(bible["world_rules"][k] is True for k in added) and "blocking_v1" in added


def test_patch_files_order_and_pending_director_excluded(tmp_path):
    P, _, _ = _prepared(tmp_path)
    adir = pd.answers_dir(P)
    for n in ("director_patch_r02.json", "lens_patch_r01.json", "director_patch_r01.json", "lens_patch_r00.json",
              "director_patch_r01.rejected1.json"):
        (adir / n).write_text('{"ops": []}', encoding="utf-8")
    assert [p.name for p in pd.patch_files(P)] == ["lens_patch_r00.json", "director_patch_r01.json",
                                                   "lens_patch_r01.json", "director_patch_r02.json"]
    pd.director_dir(P).mkdir(parents=True, exist_ok=True)
    (pd.director_dir(P) / "auto_state.json").write_text('{"round": 1}', encoding="utf-8")
    assert "director_patch_r02.json" not in [p.name for p in pd.patch_files(P)]


def test_flag_off_finish_is_byte_identical_with_patch_files_present(tmp_path):
    P, _, _ = _finished(tmp_path, flag=False)
    before = {n: (P / n).read_bytes() for n in ("beats.json", "story_bible.json", "shots_manifest.json")}
    beats = _load(P, "beats.json")
    pd.director_answer(P, 1).write_text(json.dumps({"round": 1, "ops": [
        {"op": "set", "beat_id": beats[0]["beat_id"], "fields": {"time_of_day": "night"}}]}), encoding="utf-8")
    code, rep = pp.finish(P)
    assert code == 0 and "model_first" not in rep
    after = {n: (P / n).read_bytes() for n in before}
    assert after["beats.json"] == before["beats.json"] and after["story_bible.json"] == before["story_bible.json"]
    assert pd.FLAG not in _load(P, "story_bible.json").get("world_rules", {})


def test_finish_replays_patches_and_stops_on_a_stale_one(tmp_path):
    P, _, _ = _finished(tmp_path)
    beats = _load(P, "beats.json")
    assert all(_load(P, "story_bible.json")["world_rules"].get(k) is True for k in ("blocking_v1", "payoff_v1"))
    pd.director_answer(P, 1).write_text(json.dumps({"round": 1, "ops": [
        {"op": "set", "beat_id": beats[0]["beat_id"], "fields": {"time_of_day": "night"}}]}), encoding="utf-8")
    code, rep = pp.finish(P)
    assert code == 0, rep.get("error")
    assert _load(P, "beats.json")[0]["time_of_day"] == "night"
    assert rep["model_first"]["patches"] == [{"file": "director_patch_r01.json", "ops": 1}]
    pd.director_answer(P, 1).write_text(json.dumps({"round": 1, "ops": [
        {"op": "set", "beat_id": "B999", "fields": {"time_of_day": "night"}}]}), encoding="utf-8")
    code, rep = pp.finish(P)
    assert code == 5 and "director_patch_r01.json no longer applies" in rep["error"]


# ------------------------------------------------------------------------------------------------ auto loop
def test_auto_loop_converges_on_seeded_s1(tmp_path, no_fact_audit):
    P, segs, man = _prepared(tmp_path)
    code, info = pd.auto_run(P, _fake_model(P, segs, man))
    rep = _load(P, "preprod/director/MODEL_FIRST_REPORT.json")
    first = rep["reviews"][0]["keys"]
    assert any("MUST_SHOW_UNSHOWN" in k for k in first) and any("PRESENCE_POP_IN" in k for k in first)
    assert any("DAY_NIGHT_CONTRADICTION" in k for k in first) and any("PROP_NO_CUSTODY" in k for k in first)
    assert code in (pd.EXIT_PASS, pd.EXIT_WARN), info["summary"]
    assert not [f for f in rep["open"] if f["s"] == "S1"], rep["open"]
    seeded = ("MUST_SHOW_UNSHOWN", "PRESENCE_POP_IN", "DAY_NIGHT_CONTRADICTION", "PROP_NO_CUSTODY")
    assert not [f for f in rep["open"] if f["class"] in seeded]
    assert info["summary"].startswith("preprod auto: ")
    # the fixes live in answer files, so a plain re-finish rebuilds the same beats
    beats = _load(P, "beats.json")
    assert "CHAR_BRYCE" in _speaker_beat(P, "Bryce Holden")["blocking"]["enters"]
    code, _ = pp.finish(P)
    assert code == 0 and _load(P, "beats.json") == beats


def test_auto_rejects_source_text_patch_then_accepts_fix(tmp_path, no_fact_audit):
    P, segs, man = _prepared(tmp_path)
    tries = []

    def director(P, rnd, prompt):
        tries.append(prompt)
        if len(tries) == 1:
            bid = next(b for b in _load(P, "beats.json") if b.get("dialogue"))["beat_id"]
            return {"round": rnd, "ops": [{"op": "set", "beat_id": bid, "fields": {"dialogue": "New words."}}]}
        return _director_fix(P, rnd, prompt)

    code, info = pd.auto_run(P, _fake_model(P, segs, man, director=director))
    assert "REJECTED" in tries[1] and "source text" in tries[1]
    assert (pd.answers_dir(P) / "director_patch_r01.rejected1.json").is_file()
    assert code in (pd.EXIT_PASS, pd.EXIT_WARN), info["summary"]


def test_auto_stops_when_a_round_makes_no_progress(tmp_path, no_fact_audit):
    P, segs, man = _prepared(tmp_path)

    def lazy(P, rnd, prompt):
        b = _load(P, "beats.json")[0]
        return {"round": rnd, "ops": [{"op": "set", "beat_id": b["beat_id"], "fields": {"subtext": f"r{rnd}"}}]}

    code, info = pd.auto_run(P, _fake_model(P, segs, man, director=lazy), max_rounds=3)   # cap 1 would stop first
    rep = _load(P, "preprod/director/MODEL_FIRST_REPORT.json")
    assert code == pd.EXIT_BLOCKED and rep["verdict"] == "BLOCKED"
    assert "no progress" in rep["reason"] and rep["rounds"] == 1
    assert "BLOCKED" in info["summary"] and "S1" in info["summary"]


def test_auto_refuses_when_takes_exist(tmp_path, no_fact_audit, monkeypatch):
    P, _, _ = _prepared(tmp_path)
    monkeypatch.setattr(pd._dw, "_takes_shot_ids", lambda project_dir: ["S001"])
    code, info = pd.auto_step(P)
    assert code == pd.EXIT_ERROR and "takes exist" in info["summary"]


def test_auto_wait_lists_tasks_for_subagents(tmp_path):
    P, _, _ = _prepared(tmp_path)
    code, info = pd.auto_step(P)
    assert code == pd.EXIT_WAIT and info["tasks"]
    lines = pd.wait_lines(info)
    assert lines[0].startswith("preprod auto: WAIT") and "Read the task file" in lines[2]


# farmer25_s3 2026-11-27: restage split lines into narration + dialogue out of source order, and apply_ops failed
# its coverage guard even for an empty patch ("missing [] text ['L0010','L0013','L0023']")
_SPLIT_SEGS = [
    {"id": "L1", "text": 'Then, "Your daddy kept this land with his back.'},
    {"id": "L2", "text": '"I know what I made you promise," she said, "and I know why.'},
]


def _split_beats():
    return [
        {"beat_id": "B1", "segment_ids": ["L1"], "speaker": "CHAR_D", "narration": "Then,",
         "dialogue": '"Your daddy kept this land with his back."'},
        {"beat_id": "B2", "segment_ids": ["L2"], "speaker": "CHAR_D", "narration": "she said,",
         "dialogue": '"I know what I made you promise," "and I know why.'},
    ]


def test_coverage_accepts_a_restaged_line_split_out_of_source_order_and_still_catches_a_dropped_word():
    beats = _split_beats()
    assert pp.coverage_check(_SPLIT_SEGS, beats)["passed"] is True
    beats[0]["dialogue"] = '"Your daddy kept this land with his."'
    cov = pp.coverage_check(_SPLIT_SEGS, beats)
    assert cov["passed"] is False and cov["text_missing_ids"] == ["L1"]


def test_source_guard_blocks_only_what_the_patch_introduces():
    before = _split_beats()
    before[1]["dialogue"] = '"I know what I made you," "and I know why.'   # pre-existing drop: L2 already fails
    before.append({"beat_id": "B3", "narration": "promise"})                # (word kept elsewhere: bag unchanged)
    assert pp.coverage_check(_SPLIT_SEGS, before)["text_missing_ids"] == ["L2"]
    assert pd.source_guard(before, copy.deepcopy(before), _SPLIT_SEGS) == []         # empty patch passes
    after = copy.deepcopy(before)
    after[0]["dialogue"] = '"Your daddy kept this land with his."'                  # the patch drops "back"
    errs = pd.source_guard(before, after, _SPLIT_SEGS)
    assert any("lost ['back']" in e for e in errs) and any("text ['L1']" in e for e in errs)
    assert not any("L2" in e for e in errs)


def test_coverage_fallback_still_fails_words_swapped_between_lines():
    """Codex r4: a multiset-only fallback passed "He kept the farm. She sold the house." for the source lines
    "He sold the farm." / "She kept the house."; each field must keep the source word order."""
    segs = [{"id": "L1", "text": "He sold the farm."}, {"id": "L2", "text": "She kept the house."}]
    beat = {"beat_id": "B1", "segment_ids": ["L1", "L2"], "narration": "He kept the farm. She sold the house."}
    assert pp.coverage_check(segs, [beat])["text_missing_ids"] == ["L1", "L2"]
    beat["narration"] = "She kept the house."
    beat["dialogue"] = '"He sold the farm."'
    assert pp.coverage_check(segs, [beat])["passed"] is True      # two fields, each in source order
