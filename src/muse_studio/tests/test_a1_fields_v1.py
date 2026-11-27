"""world_rules.a1_fields_v1 (NEXT-12 A1+): story_day / value_shift per scene, knows / reveals per beat.

Offline: tmp_path only, fake model callables, no provider, no browser.
"""

import copy
import json
import re

import pytest

from muse_studio.core import a1_fields as a1
from muse_studio.core import beat_merge as bm
from muse_studio.core import director_wiring as wiring
from muse_studio.core import preprod as pp
from muse_studio.core import preprod_director as pd
from muse_studio.core import preprod_review as rv
from muse_studio.core.director_pass import DirectorPassConfig, run_director_pass
from muse_studio.tests.test_beat_merge import _b as _merge_beat
from muse_studio.tests.test_beat_merge import _bible as _merge_bible
from muse_studio.tests.test_director_pass import _beat as _dp_beat
from muse_studio.tests.test_director_pass import _bible as _dp_bible
from muse_studio.tests.test_director_pass import _setup_gap_beats
from muse_studio.tests.test_preprod_fast import _bible, _good_beats, _write
from muse_studio.tests.test_preprod_review import _finished
from muse_studio.tests.test_wp_mf_preprod_director import _director_fix, _fake_model, no_fact_audit  # noqa: F401

SHIFT = {"from": "doubted", "to": "respected"}
FACT = {"id": "FACT_BET", "text": "Andre came for the bet."}
KNOW = {"character": "CHAR_BRYCE", "fact": "FACT_BET"}


def _load(P, name):
    return json.loads((P / name).read_text(encoding="utf-8"))


def _save(P, name, data):
    (P / name).write_text(json.dumps(data), encoding="utf-8")


def _seed(P, **rules):
    P.mkdir(parents=True, exist_ok=True)
    _save(P, "story_bible.json", {"world_rules": rules})


def _story_bible_answer():
    b = _bible()
    b[a1.LEDGER] = [dict(FACT)]
    b[a1.CALENDAR] = [{"chapter_id": "CH01", "story_day": 1}]
    return b


def _with_story(beats, reveal_on=()):
    """One chunk answer with its `scenes` list; `reveal_on` = segment ids whose beat reveals the fact."""
    for beat in beats:
        ids = (beat.get("narration") or []) + (beat.get("dialogue") or []) + (beat.get("sound") or [])
        if set(ids) & set(reveal_on):
            beat["reveals"] = [dict(KNOW)]
    scenes = sorted({b["scene_id"] for b in beats})
    return {"scenes": [{"scene_id": s, "story_day": 1, "value_shift": dict(SHIFT)} for s in scenes], "beats": beats}


def _answered(tmp_path, flag=True, reveal_on=("L0003",)):
    """prepare + fake answers that carry the story fields -> (project, manifest, segments)."""
    P = tmp_path / "proj"
    if flag is not None:
        _seed(P, **{a1.FLAG: flag})
    pp.prepare(P, _write(tmp_path), title="T")
    segs = _load(P, "preprod/segments.json")
    man = _load(P, "preprod/manifest.json")
    build = _good_beats(segs)
    _save(P, "preprod/answers/bible.json", _story_bible_answer())
    for ch in man["chunks"]:
        _save(P, f"preprod/answers/{ch['chunk_id']}.json",
              {"chunk_id": ch["chunk_id"], **_with_story(build(ch), reveal_on)})
    return P, man, segs


# ------------------------------------------------------------------------------------------------ flag + flag off
@pytest.mark.parametrize("value", [None, False, "true", 1])
def test_only_json_true_turns_the_fields_on(value):
    assert not a1.enabled({"world_rules": {a1.FLAG: value}})
    assert not a1.enabled({}) and a1.enabled({"world_rules": {a1.FLAG: True}})


def test_flag_off_schemas_have_no_story_fields():
    for schema in (pp.bible_schema(), pp.chunk_schema()):
        text = json.dumps(schema)
        for word in (a1.LEDGER, a1.CALENDAR, "story_day", "value_shift", "knows", "reveals", '"scenes"'):
            assert word not in text
    assert pp.bible_schema(a1=False) == pp.bible_schema() and pp.chunk_schema(a1=False) == pp.chunk_schema()


def _tasks(tmp_path, name, **rules):
    P = tmp_path / name
    if rules:
        _seed(P, **rules)
    pp.prepare(P, _write(tmp_path), title="T")
    root = P.resolve().as_posix()
    return {f.name: f.read_text(encoding="utf-8").replace(root, "<P>")
            for f in sorted((P / "preprod").rglob("*")) if f.suffix == ".md" or f.name.endswith("schema.json")}


def test_task_files_change_only_with_the_flag(tmp_path):
    absent = _tasks(tmp_path, "a")
    off = _tasks(tmp_path, "b", **{a1.FLAG: False})
    on = _tasks(tmp_path, "c", **{a1.FLAG: True})
    assert off == absent
    assert not [n for n, t in off.items() if a1.FLAG in t or "story_day" in t]
    bible_task, chunk_task = on["bible_task.md"], next(t for n, t in on.items() if n.startswith("chunk_"))
    assert a1.BIBLE_RULES in bible_task and a1.LEDGER in bible_task
    assert a1.CHUNK_RULES in chunk_task and '"scenes": [...]' in chunk_task


def test_flag_off_finish_drops_story_fields_and_validates_nothing_new(tmp_path):
    P, man, segs = _answered(tmp_path, flag=None)
    result = pp.validate_answers(P)
    assert not result["rejected"] and not result["missing"]
    bible, beats, _ = pp.merge_answers(P, man, segs)
    assert a1.LEDGER not in bible and a1.CALENDAR not in bible
    assert not [k for b in beats for k in b if k in ("story_day", "value_shift", "knows", "reveals", "_story", "_a1")]


# ------------------------------------------------------------------------------------------------ answers
def test_valid_answers_pass_and_finish_puts_the_fields_on_the_beats(tmp_path):
    P, man, segs = _answered(tmp_path)
    result = pp.validate_answers(P)
    assert not result["rejected"] and not result["missing"], result["rejected"]
    bible, beats, _ = pp.merge_answers(P, man, segs)
    assert bible[a1.LEDGER] == [FACT] and bible[a1.CALENDAR] == [{"chapter_id": "CH01", "story_day": 1}]
    assert all(b["story_day"] == 1 and b["value_shift"] == SHIFT for b in beats)
    assert [b["reveals"] for b in beats if "reveals" in b] == [[KNOW]]
    assert not [b for b in beats if "knows" in b or "_story" in b or "_a1" in b]


def test_bad_bible_ledger_is_rejected():
    ans = {**_bible(), "world_rules": {a1.FLAG: True}}
    chapters = [{"chapter_id": "CH01"}]
    base, _ = pp.validate_bible({**ans, a1.LEDGER: []}, chapters)
    assert not [e for e in base if "fact" in e.lower()]
    errors, _ = pp.validate_bible(ans, chapters)
    assert any(a1.LEDGER in e for e in errors)
    errors, _ = pp.validate_bible({**ans, a1.LEDGER: [{"id": "bet", "text": "x"}, FACT, FACT,
                                                      {"id": "FACT_B", "text": " "}]}, chapters)
    for part in ("bad fact id 'bet'", "duplicate id FACT_BET", "FACT_B missing text"):
        assert any(part in e for e in errors), (part, errors)


def test_chunk_story_errors():
    bible = {"characters": [{"id": "CHAR_BRYCE"}], a1.LEDGER: [FACT]}
    entry = {"scene_id": "S1", "story_day": 1, "value_shift": dict(SHIFT)}
    good = {"scenes": [entry], "beats": [{"scene_id": "S1", "reveals": [dict(KNOW)], "knows": []}]}
    assert a1.chunk_issues(good, "chunk_01", bible) == []
    for ans, part in (
            ({"beats": good["beats"]}, "scenes must be a list"),
            ({"scenes": [entry, entry], "beats": []}, "listed twice"),
            ({"scenes": [{**entry, "story_day": True}], "beats": []}, "story_day must be an integer"),
            ({"scenes": [{**entry, "value_shift": {"from": "x"}}], "beats": []}, "value_shift needs"),
            ({"scenes": [entry], "beats": [{"scene_id": "S2"}]}, "no entry for scene_id 'S2'"),
            ({"scenes": [entry], "beats": [{"scene_id": "S1", "knows": [{"character": "CHAR_NO",
                                                                        "fact": "FACT_BET"}]}]}, "needs a bible"),
            ({"scenes": [entry], "beats": [{"scene_id": "S1", "reveals": [{"character": "CHAR_BRYCE",
                                                                          "fact": "FACT_NO"}]}]}, "needs a bible"),
            ({"scenes": [entry], "beats": [{"scene_id": "S1", "reveals": "FACT_BET"}]}, "must be a list")):
        errors = a1.chunk_issues(ans, "chunk_01", bible)
        assert any(part in e for e in errors), (part, errors)


def test_a_scene_cut_at_a_chunk_edge_turns_from_the_first_part_to_the_last():
    first = {"scene_id": "x", "story_day": 1, "value_shift": {"from": "safe", "to": "unsure"}}
    last = {"scene_id": "y", "story_day": 2, "value_shift": {"from": "unsure", "to": "exposed"}}
    raw = [{"_scene": "S", "_story": first}, {"_scene": "S", "_story": last, "knows": [dict(KNOW), dict(KNOW)]}]
    a1.attach(raw)
    assert [r["_a1"]["story_day"] for r in raw] == [1, 2]   # kept apart: the review reports the conflict
    assert all(r["_a1"]["value_shift"] == {"from": "safe", "to": "exposed"} for r in raw)
    assert raw[1]["_a1"]["knows"] == [KNOW] and "knows" not in raw[0]["_a1"]


def test_a_split_line_learns_the_fact_once(tmp_path):
    P, man, segs = _answered(tmp_path, reveal_on=())
    long = ("I came here with nothing but these hands, and I will leave with my land, my name, and the respect "
            "my father never got from any of you, no matter how long it takes or what it costs me tonight.")
    target = None
    for ch in man["chunks"]:
        ans = _load(P, f"preprod/answers/{ch['chunk_id']}.json")
        for beat in ans["beats"]:
            if target is None and beat.get("dialogue"):
                target = beat["dialogue"][0]
                beat["reveals"] = [dict(KNOW)]
        _save(P, f"preprod/answers/{ch['chunk_id']}.json", ans)
    segs = [{**s, "text": long} if s["id"] == target else s for s in segs]
    _, beats, _ = pp.merge_answers(P, man, segs)
    parts = [b for b in beats if target in (b.get("segment_ids") or [])]
    assert len(parts) >= 2
    assert [b.get("reveals") for b in parts] == [[KNOW]] + [None] * (len(parts) - 1)
    assert all(b["value_shift"] == SHIFT for b in parts)


# ------------------------------------------------------------------------------------------------ review rules
def _s(bid, scene, day, **kw):
    return {"beat_id": bid, "scene_id": scene, "story_day": day, "value_shift": dict(SHIFT), **kw}


def _classes(beats):
    return [(r["class"], r["beat_id"]) for r in a1.review_rows(beats)]


def test_days_never_go_back_unless_the_scene_is_a_flashback():
    assert _classes([_s("B1", "S1", 1), _s("B2", "S2", 1), _s("B3", "S3", 4)]) == []
    assert _classes([_s("B1", "S1", 3), _s("B2", "S2", 2)]) == [(a1.DAY_ORDER, "B2")]
    flash = [_s("B1", "S1", 3), _s("B2", "S2", -9, is_flashback=True), _s("B3", "S3", 3)]
    assert _classes(flash) == []
    # one beat of the scene without the mark is not a flashback scene
    half = [_s("B1", "S1", 3), _s("B2", "S2", 1, is_flashback=True), _s("B3", "S2", 1)]
    assert _classes(half) == [(a1.DAY_ORDER, "B2")]
    # the scene after a flashback is still compared with the last present-time scene
    assert _classes([*flash[:2], _s("B3", "S3", 2)]) == [(a1.DAY_ORDER, "B3")]


def test_missing_fields_and_two_days_in_one_scene_are_reported():
    assert _classes([_s("B1", "S1", 1), _s("B2", "S1", 2)]) == [(a1.DAY_CONFLICT, "B2")]
    assert _classes([{"beat_id": "B1", "scene_id": "S1"}]) == [(a1.MISSING, "B1")]
    rows = a1.review_rows([_s("B1", "S1", 1), {"beat_id": "B2", "scene_id": "S1", "story_day": 1}])
    assert [(r["class"], r["beat_id"], r["ref"]) for r in rows] == [(a1.MISSING, "B2", "S1")]
    assert "value_shift" in rows[0]["text"] and a1.OP in rows[0]["text"]


def test_a_fact_is_not_revealed_to_somebody_who_already_has_it():
    know, learn = {"knows": [dict(KNOW)]}, {"reveals": [dict(KNOW)]}
    assert _classes([_s("B1", "S1", 1, **learn), _s("B2", "S2", 2, **know)]) == []
    assert _classes([_s("B1", "S1", 1, **know), _s("B2", "S2", 2, **learn)]) == [(a1.KNOWN_EARLY, "B2")]
    assert _classes([_s("B1", "S1", 1, **learn), _s("B2", "S1", 1, **learn)]) == [(a1.KNOWN_EARLY, "B2")]
    other = {"reveals": [{"character": "CHAR_ANDRE", "fact": "FACT_BET"}]}
    assert _classes([_s("B1", "S1", 1, **know), _s("B2", "S2", 2, **other)]) == []
    # story time, not film order: a later flashback that shows the learning contradicts the earlier knowledge only
    # when the flashback day is earlier
    back = _s("B2", "S2", 0, is_flashback=True, **know)
    assert _classes([_s("B1", "S1", 5, **learn), back]) == [(a1.KNOWN_EARLY, "B1")]
    reveal_back = _s("B2", "S2", 0, is_flashback=True, **learn)
    assert _classes([_s("B1", "S1", 5, **know), reveal_back]) == []


def _edit_story(P, flag, days=None, reveals=()):
    bible = _load(P, "story_bible.json")
    if flag is not None:
        bible.setdefault("world_rules", {})[a1.FLAG] = flag
    bible[a1.LEDGER] = [dict(FACT)]
    _save(P, "story_bible.json", bible)
    beats = _load(P, "beats.json")
    for n, b in enumerate(beats):
        b.update(scene_id="S1" if n == 0 else "S2", story_day=3 if n == 0 else 1, value_shift=dict(SHIFT))
        if days is not None:
            b["story_day"] = days
        if b["beat_id"] in reveals:
            b["reveals"] = [dict(KNOW)]
    _save(P, "beats.json", beats)
    return beats


def test_review_gate_blocks_on_story_findings_only_with_the_flag(tmp_path):
    P = _finished(tmp_path)
    beats = _edit_story(P, None, reveals=("B001", "B002"))
    _, absent = rv.review_gate(P, code_only=True)
    _edit_story(P, False, reveals=("B001", "B002"))
    _, off = rv.review_gate(P, code_only=True)
    assert off["findings"] == absent["findings"] and off["checks_version"] == absent["checks_version"]
    assert not [f for f in off["findings"] if f["class"] in a1.CODES]
    _edit_story(P, True, reveals=("B001", "B002"))
    code, rep = rv.review_gate(P, code_only=True)
    rows = [f for f in rep["findings"] if f["class"] in a1.CODES]
    assert code == rv.EXIT_REVIEW_OPEN and rep["keyframes_blocked"]
    assert [(f["class"], f["severity"], f["status"], f["beat_id"], f["fact_ref"]) for f in rows] == [
        (a1.DAY_ORDER, "HARD", "open", beats[1]["beat_id"], "S2"),
        (a1.KNOWN_EARLY, "HARD", "open", "B001", "CHAR_BRYCE.FACT_BET")]   # B002 is two story days earlier
    assert rep["checks_version"] == rv.CHECKS_VERSION_S1
    found = [f for f in pd.open_findings(P) if f["class"] in a1.CODES]
    assert {f["s"] for f in found} == {"S1"}
    waive = [{"op": "waive", "finding": found[0]["key"], "reason": "no"}]
    _, _, _, errs = pd.apply_ops(_load(P, "story_bible.json"), _load(P, "beats.json"), waive, [],
                                 open_keys={f["key"]: f["s"] for f in found})
    assert errs and "must be fixed, not waived" in errs[0]
    task = pd.write_director_task(P, 1, pd.open_findings(P)).read_text(encoding="utf-8")
    assert f'"op": "{a1.OP}"' in task and "FACT_BET = Andre came for the bet." in task


# ------------------------------------------------------------------------------------------------ director ops
def _apply(bible, beats, op, answering=True):
    _, new, _, errs = pd.apply_ops(bible, copy.deepcopy(beats), [op], [], open_keys={} if answering else None)
    return new, errs


def _op_bible(flag=True):
    return {"world_rules": {a1.FLAG: flag}, "characters": [{"id": "CHAR_BRYCE", "name": "Bryce"}],
            "locations": [], a1.LEDGER: [dict(FACT)]}


def test_story_fields_sets_the_scene_and_replaces_one_beats_knowledge():
    beats = [_s("B1", "S1", 3), _s("B2", "S2", 1, reveals=[dict(KNOW)]), _s("B3", "S2", 1)]
    new, errs = _apply(_op_bible(), beats, {"op": a1.OP, "beat_id": "B2", "story_day": 4,
                                            "value_shift": {"from": " a ", "to": "b"}, "reveals": []})
    assert not errs, errs
    assert [b["story_day"] for b in new] == [3, 4, 4]
    assert new[1]["value_shift"] == new[2]["value_shift"] == {"from": "a", "to": "b"}
    assert "reveals" not in new[1]
    new, errs = _apply(_op_bible(), beats, {"op": a1.OP, "beat_id": "B2", "is_flashback": True,
                                            "knows": [dict(KNOW)]})
    assert not errs and [b.get("is_flashback") for b in new] == [None, True, True]
    assert new[1]["knows"] == [KNOW] and "knows" not in new[2]
    for bad, words in (({"beat_id": "B9", "story_day": 1}, "does not exist"), ({"beat_id": "B1"}, "at least one"),
                       ({"beat_id": "B1", "story_day": "2"}, "integer"),
                       ({"beat_id": "B1", "value_shift": "up"}, "from and to"),
                       ({"beat_id": "B1", "is_flashback": "yes"}, "true or false"),
                       ({"beat_id": "B1", "knows": None}, "must be a list"),
                       ({"beat_id": "B1", "reveals": [{"character": "CHAR_X", "fact": "FACT_BET"}]}, "needs a bible")):
        _, errs = _apply(_op_bible(), beats, {"op": a1.OP, **bad})
        assert errs and words in errs[0], (bad, errs)


def test_story_fields_is_not_offered_with_the_flag_off():
    beats = [_s("B1", "S1", 3)]
    op = {"op": a1.OP, "beat_id": "B1", "story_day": 9}
    _, errs = _apply(_op_bible(False), beats, op)
    assert errs == [f"ops[0]: op must be one of {pd.OPS}"]
    new, errs = _apply(_op_bible(False), beats, op, answering=False)   # replay after the flag went off: no change
    assert not errs and new == beats


def _finished_story(tmp_path):
    P, _, _ = _answered(tmp_path, reveal_on=("L0003",))
    code, rep = pp.finish(P)
    assert code == 0, rep.get("error") or rep.get("validation")
    return P, _load(P, "story_bible.json"), _load(P, "beats.json")


def test_merge_split_and_bridge_keep_the_story_fields(tmp_path):
    P, bible, beats = _finished_story(tmp_path)
    first = next(i for i, b in enumerate(beats[:-1]) if b.get("reveals"))
    pair = beats[first:first + 2]
    pair[1]["knows"] = [{"character": "CHAR_ANDRE", "fact": "FACT_BET"}]
    seg_ids = [s for b in pair for s in b["segment_ids"]]
    segments = _load(P, "preprod/segments.json")
    merge = {"op": "merge", "beat_ids": [b["beat_id"] for b in pair],
             "fields": {"action_summary": "Both in one.", "opening_state": "Both stand."}}
    _, merged, _, errs = pd.apply_ops(bible, copy.deepcopy(beats), [merge], segments, open_keys={})
    assert not errs, errs
    one = next(b for b in merged if b.get("segment_ids") == seg_ids)
    assert one["story_day"] == 1 and one["value_shift"] == SHIFT
    assert one["reveals"] == [KNOW] and one["knows"] == pair[1]["knows"]
    split = {"op": "split", "beat_id": one["beat_id"], "parts": [
        {"segment_ids": seg_ids[:1], "fields": {"action_summary": "First.", "opening_state": "Stand."}},
        {"segment_ids": seg_ids[1:], "fields": {"action_summary": "Second.", "opening_state": "Stand."}}]}
    _, parts, _, errs = pd.apply_ops(bible, copy.deepcopy(merged), [split], segments, open_keys={})
    assert not errs, errs
    two = [b for b in parts if b.get("segment_ids") in (seg_ids[:1], seg_ids[1:])]
    assert [b.get("reveals") for b in two] == [[KNOW], None] and [b.get("knows") for b in two][1] is None
    assert all(b["value_shift"] == SHIFT for b in two)
    bridge = {"op": "insert_bridge", "after": beats[0]["beat_id"], "why": "travel", "fields": {
        "action_summary": "Andre walks over.", "opening_state": "Andre stands.",
        "characters_present": ["CHAR_ANDRE"]}}
    _, bridged, _, errs = pd.apply_ops(bible, copy.deepcopy(beats), [bridge], segments, open_keys={})
    assert not errs, errs
    new = bridged[1]
    assert new["story_day"] == 1 and new["value_shift"] == SHIFT and "reveals" not in new and "knows" not in new


def test_beat_merge_unions_knowledge_only_with_the_flag():
    beats = [_merge_beat(1, "Anna opens the drawer.", reveals=[dict(KNOW)]),
             _merge_beat(2, "Anna lifts a folder.", reveals=[{"character": "CHAR_A", "fact": "FACT_BET"}])]
    on, _ = bm.merge_beats(beats, _merge_bible(**{a1.FLAG: True}))
    off, _ = bm.merge_beats(beats, _merge_bible())
    assert len(on) == len(off) == 1
    assert on[0]["reveals"] == [KNOW, {"character": "CHAR_A", "fact": "FACT_BET"}]
    assert {k: v for k, v in on[0].items() if k != "reveals"} == {k: v for k, v in off[0].items() if k != "reveals"}
    assert off[0].get("reveals") == beats[0]["reveals"]   # unchanged behaviour: the first beat's keys win


# ------------------------------------------------------------------------------------------------ director pass
def _dp(flag):
    bible = _dp_bible()
    bible["world_rules"] = {} if flag is None else {a1.FLAG: flag}
    return bible


def _dp_beats(day=2):
    beats = _setup_gap_beats()
    for b in beats:
        b.update(story_day=day, value_shift=dict(SHIFT))
    return beats


def _drafted(flag):
    seen = []

    def drafter(request):
        seen.append(request)
        return {"action_summary": "Ivan grabs the badge at Anna's collar and yanks it free.",
                "source_excerpt": "red line on her neck", "source_beat_id": "B3"}

    report = run_director_pass(_dp_beats(), _dp(flag), DirectorPassConfig(use_drafter=True), drafter=drafter)
    return report, seen


def test_director_pass_gets_the_value_shift_and_fills_carry_it():
    report, seen = _drafted(True)
    assert seen[0]["value_shift"] == SHIFT
    assert report["value_shifts"] == [{"scene": "SC01", "beat_id": report["beats"][0]["beat_id"], "story_day": 2,
                                       "value_shift": SHIFT}]
    fills = [b for b in report["beats"] if (b.get("director_pass") or {}).get("inserted")]
    assert fills and all(b["story_day"] == 2 and b["value_shift"] == SHIFT for b in fills)
    assert not [b for b in fills if "reveals" in b or "knows" in b]


def test_director_pass_is_unchanged_with_the_flag_off():
    absent, seen_absent = _drafted(None)
    off, seen_off = _drafted(False)
    assert off == absent and "value_shifts" not in off
    assert set(seen_off[0]) == set(seen_absent[0]) == {"kind", "setup_beat", "following", "scene_beats"}
    assert not [b for b in off["beats"] if (b.get("director_pass") or {}).get("inserted") and "story_day" in b]


def test_director_inputs_hash_changes_only_with_the_flag():
    assert wiring.inputs_sha256(_dp(None)) == wiring.inputs_sha256(_dp(False))
    assert wiring.inputs_sha256(_dp(True)) != wiring.inputs_sha256(_dp(None))


def _closeups(day):
    """Two scenes of close-ups: the pass inserts an establishing shot before B1 without any drafter."""
    kw = {"framing": "Close-up", "story_day": day, "value_shift": dict(SHIFT)}
    return [_dp_beat(1, "Anna sits at the desk.", **kw), _dp_beat(2, "Anna reads.", **kw),
            _dp_beat(3, "Anna walks along the street.", scene="SC02", loc="LOC_STREET", **kw)]


@pytest.mark.parametrize("flag,day", [(True, 5), (False, 2)])
def test_a_frozen_beat_and_fill_take_new_story_fields_only_with_the_flag(flag, day):
    previous = wiring.direct(_dp(flag), _closeups(2), {})["beats"]
    fill = next(b["beat_id"] for b in previous if (b.get("director_pass") or {}).get("inserted"))
    source = _closeups(5)
    again = wiring.direct(_dp(flag), source, {"B1": "still", fill: "still"}, previous)["beats"]
    by = {b["beat_id"]: b for b in again}
    if flag:
        assert by["B1"]["story_day"] == by[fill]["story_day"] == day
    else:   # unchanged behaviour: the approved beat and fill come back as they were directed
        assert by["B1"]["story_day"] == day and "story_day" not in by[fill]
    assert source == _closeups(5)


# ------------------------------------------------------------------------------------------------ review round 1
def test_two_flashbacks_of_one_day_cannot_both_reveal_the_same_fact():
    reveal = {"reveals": [dict(KNOW)]}
    two = [_s("B1", "S1", 5), _s("B2", "S2", 1, is_flashback=True, **reveal),
           _s("B3", "S3", 1, is_flashback=True, **reveal)]
    assert _classes(two) == [(a1.KNOWN_EARLY, "B3")]
    assert _classes(two[:3:2] + [_s("B4", "S4", 5, knows=[dict(KNOW)])]) == []


def test_a_scene_that_comes_back_on_an_earlier_day_is_reported():
    beats = [_s("B1", "S1", 1), _s("B2", "S2", 2), _s("B3", "S1", 1)]
    assert _classes(beats) == [(a1.DAY_ORDER, "B3")]
    assert _classes([_s("B1", "S1", 2), _s("B2", "S2", 2), _s("B3", "S1", 2)]) == []
    back = [_s("B1", "S1", 5), _s("B2", "S2", 0, is_flashback=True), _s("B3", "S1", 5)]
    assert _classes(back) == []


@pytest.mark.parametrize("later,words", [({"story_day": 4}, "story days"),
                                         ({"is_flashback": True}, "flashback and present")])
def test_a_merge_across_story_time_is_refused_until_the_fields_agree(tmp_path, later, words):
    P, bible, beats = _finished_story(tmp_path)
    segments = _load(P, "preprod/segments.json")
    i = next(i for i in range(len(beats) - 1)
             if beats[i].get("chapter_id") == beats[i + 1].get("chapter_id")
             and len({b.get("speaker") for b in beats[i:i + 2] if b.get("dialogue")}) < 2)
    beats[i + 1].update(later, scene_id="SC_LATER")
    merge = {"op": "merge", "beat_ids": [b["beat_id"] for b in beats[i:i + 2]],
             "fields": {"action_summary": "Both in one.", "opening_state": "Both stand."}}
    for keys in ({}, None):   # answering and replay alike
        _, _, _, errs = pd.apply_ops(bible, copy.deepcopy(beats), [merge], segments, open_keys=keys)
        assert errs and words in errs[0] and a1.OP in errs[0], errs
    fix = {"op": a1.OP, "beat_id": merge["beat_ids"][1], "story_day": 1, "is_flashback": False}
    _, _, _, errs = pd.apply_ops(bible, copy.deepcopy(beats), [fix, merge], segments, open_keys={})
    assert not errs, errs
    off = {**bible, "world_rules": {**bible["world_rules"], a1.FLAG: False}}
    _, _, _, errs = pd.apply_ops(off, copy.deepcopy(beats), [merge], segments, open_keys={})
    assert not errs, errs


def test_a_frozen_beat_and_fill_in_a_flashback_scene_keep_the_mark():
    previous = wiring.direct(_dp(True), _closeups(2), {})["beats"]
    fill = next(b["beat_id"] for b in previous if (b.get("director_pass") or {}).get("inserted"))
    source = _closeups(0)
    for b in source[:2]:
        b["is_flashback"] = True
    for frozen, old in (({}, ()), ({"B1": "still", fill: "still"}, previous)):
        by = {b["beat_id"]: b for b in wiring.direct(_dp(True), copy.deepcopy(source), frozen, old)["beats"]}
        assert by["B1"].get("is_flashback") is True and by[fill].get("is_flashback") is True, frozen
        assert "is_flashback" not in by["B3"]


# ------------------------------------------------------------------------------------------------ model-first loop
def test_model_first_loop_fixes_a_fact_revealed_twice(tmp_path, no_fact_audit):  # noqa: F811
    P = tmp_path / "proj"
    _seed(P, **{pd.FLAG: True, a1.FLAG: True})
    pp.prepare(P, _write(tmp_path))
    segs = _load(P, "preprod/segments.json")
    man = _load(P, "preprod/manifest.json")
    seen = []

    def director(P, rnd, prompt):
        mine = re.findall(rf"^- `code\|{a1.KNOWN_EARLY}\|(\w+)\|", prompt, re.M)
        others = "\n".join(line for line in prompt.splitlines() if f"|{a1.KNOWN_EARLY}|" not in line)
        answer = _director_fix(P, rnd, others)
        if mine:
            seen.append(rnd)
            answer["ops"].append({"op": a1.OP, "beat_id": mine[0], "reveals": []})
        return answer

    base = _fake_model(P, segs, man, director=director)

    def model(prompt):
        reply = json.loads(base(prompt))
        if "story bible for" in prompt:
            reply.update({a1.LEDGER: [dict(FACT)], a1.CALENDAR: [{"chapter_id": "CH01", "story_day": 1}]})
        elif "chunk_id" in reply:
            reply.update(_with_story(reply["beats"], reveal_on=("L0003", "L0006")))
        return json.dumps(reply)

    code, info = pd.auto_run(P, model)
    report = _load(P, "preprod/director/MODEL_FIRST_REPORT.json")
    assert any(a1.KNOWN_EARLY in k for k in report["reviews"][0]["keys"]), report["reviews"]
    assert seen == [1] and code in (pd.EXIT_PASS, pd.EXIT_WARN), info["summary"]
    assert not [f for f in report["open"] if f["class"] in a1.CODES]
    assert sum(1 for b in _load(P, "beats.json") if b.get("reveals")) == 1
    assert pp.finish(P)[0] == 0   # a plain re-finish replays the accepted patch
    assert sum(1 for b in _load(P, "beats.json") if b.get("reveals")) == 1
    assert (P / "shots_manifest.json").exists()
