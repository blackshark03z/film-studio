"""WP R5 step 1 (OE2): a director patch is accepted or rejected per failing beat, a must_show item survives the RED
retries and the code restage, and `rate_shot` resolves a pronoun object ("hand rests on it"). All behind
world_rules.preprod_patch_per_beat_v1 (default OFF, only JSON true). Built from the b5 cases (WP P round 4b)."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from muse_studio.core import preprod as pp
from muse_studio.core import preprod_director as pd
from muse_studio.core import preprod_review as rv
from muse_studio.tests.test_wp_mf_preprod_director import (  # noqa: F401 (no_fact_audit is a fixture)
    _director_fix, _fake_model, _finished, _load, _prepared, no_fact_audit)

FLAG = pp.PATCH_PER_BEAT_KEY
B5 = Path("D:/film-work/wp_p_arms/b5")

# b5 must_show [0] and B002 at r00 (the chunk answer's opening, the r00 lens patch's action)
ITEM = ("The county final notice on the porch bench, a white sheet stamped with a county seal and a typed 30-day "
        "deadline, under Andre's scarred hand")
PLAIN = ("The county final notice on the porch bench, a white sheet stamped with a county seal and a typed 30-day "
         "deadline")
B002 = {"beat_id": "B002", "chapter_id": "CH01", "location": "LOC_QUINN_PORCH", "framing": "Insert",
        "characters_present": ["CHAR_ANDRE_QUINN"], "staging": None,
        "action_summary": ("Close on the county final notice on the porch bench, a white sheet with a county seal and a "
                           "typed 30-day deadline; Andre's scarred hand settles flat onto it and lies still."),
        "opening_state": ("A white folded sheet lies on the wooden porch bench; Andre's scarred right hand rests flat "
                          "and still on it, fingers relaxed, only the hand and wrist in frame.")}
# b5 attempt 1 / 3: the hand stays ON the notice (named, so RED with the flag off too)
HAND_ON_NOTICE = dict(B002, action_summary=("Close on the county final notice on the porch bench, a white sheet with a "
                                            "county seal and a typed 30-day deadline; Andre's scarred hand pressed "
                                            "flat on the county final notice."),
                      opening_state="Andre's scarred hand rests flat and still on the county final notice.")


def _bible(flag=True):
    return {"world_rules": {FLAG: True} if flag else {},
            "characters": [{"id": "CHAR_ANDRE_QUINN", "name": "Andre Quinn"}],
            "props_ledger": [
                {"id": "PROP_FINAL_NOTICE", "name": "final notice", "keywords": ["final notice", "piece of paper"],
                 "state_tracking": {}},
                {"id": "PROP_MUG", "name": "coffee mug", "keywords": ["mug"], "state_tracking": {}},
                {"id": "PROP_GLOVES", "name": "boxing gloves", "keywords": ["gloves"], "state_tracking": {}}],
            "must_show": [{"what": ITEM, "chapter_id": "CH01"}]}


def _red_families(beat, bible):
    return [x for x in pp.rate_shot(dict(beat), bible)["reasons"] if x["family"] == "hand rests on pinned prop"]


# ------------------------------------------------------------------------------- 2. must_show insert arithmetic
def test_must_show_insert_rates_green_and_keeps_the_item_covered():
    """The insert a RED must_show carrier becomes: not RED, and it still covers the item (>= 50 % of its words)."""
    assert pp.must_show_plain(ITEM) == PLAIN
    action, opening = pp.must_show_insert(ITEM)
    assert "no hands in frame" in action and "too small to read" in action and PLAIN in action
    beat = dict(B002, framing="Insert", action_summary=action, opening_state=opening)
    assert pp.rate_shot(dict(beat), _bible())["level"] != "RED"
    cover = rv._must_show_cover([beat], _bible())
    assert cover[0]["covers"] and cover[0]["covers"][0][0] == "B002" and cover[0]["covers"][0][3] >= 0.5
    # a clause with a hand in it goes, the rest stays (b5 must_show [1] names a person: kept as written)
    assert pp.must_show_plain("Andre on the porch with a mug; his hand tightening around the mug") == \
        "Andre on the porch with a mug"


# ------------------------------------------------------------------------------- 3. pronoun objects in rate_shot
@pytest.mark.parametrize("flag", [True, False])
def test_rate_shot_resolves_a_pronoun_object_only_with_the_flag(flag):
    """b5 B002 entered the director round AMBER: "hand rests flat and still on it" names no ledger keyword."""
    r = pp.rate_shot(dict(B002), _bible(flag))
    red = _red_families(B002, _bible(flag))
    if flag:
        assert r["level"] == "RED" and red
        assert any("(it = final notice)" in x["evidence"] for x in red)
        assert {x["phase"] for x in red} == {"action", "opening"}   # "onto it" (action), "on it" -> the action's notice
    else:
        assert r["level"] != "RED" and not red


@pytest.mark.parametrize("text, red", [
    ("Andre sits on the porch with a mug in his lap; both hands around it, knuckles pale.", True),   # b4 B005
    ("The notice lies on the bench. His hand rests on it.", False),   # "notice" alone is no ledger keyword
    ("The final notice lies on the bench. His hand rests on it.", True),   # farmer25 B226
    ("Andre pulls the gloves off, closes his hand into a fist and holds it.", False),   # the hand's own pose
    ("Andre looks at the gloves, makes fists and holds them up.", False),
    ("Andre picks up the mug and sets it down; his hands rest at his sides.", False),
    # Codex r1 #10: an object named between the prop and the pronoun takes the reference
    ("The final notice hangs on the wall. He pulls up a chair and rests his hand on it.", False),
])
def test_rate_shot_pronoun_rule_is_contact_prepositions_only(text, red):
    beat = dict(B002, action_summary=text, opening_state="Andre on the porch.", framing="Medium Shot")
    assert bool(_red_families(beat, _bible(True))) is red
    assert not _red_families(beat, _bible(False))


def test_rate_shot_pronoun_across_fields_needs_the_same_object():
    """Codex r1 #10: the other picture field is a context only when the pronoun's sentence names no other object."""
    chair = dict(B002, framing="Medium Shot", opening_state="The final notice lies on the bench.",
                 action_summary="He pulls up a chair and rests his hand on it.")
    assert not _red_families(chair, _bible(True))
    same = dict(chair, action_summary="His hand settles flat onto it.")
    assert _red_families(same, _bible(True))


def test_replay_view_judges_a_restaged_beat_from_its_pre_restage_fields():
    """Codex r1 #1: `finish_hook` replays a patch before the rule restage and never restages a beat it wrote. An
    action-only op on a restaged beat keeps the pre-restage RED opening in the next finish: judged so now."""
    bible = _bible(True)
    b, _ = _restage(HAND_ON_NOTICE, bible)
    ops = [{"op": "set", "beat_id": "B002", "fields": {"action_summary": "Close on the county final notice at rest."}}]
    view, restaged = pd._replay_view([b], ops)
    assert restaged == {"B002"} and view[0]["opening_state"] == HAND_ON_NOTICE["opening_state"]
    after = [dict(view[0], action_summary=ops[0]["fields"]["action_summary"])]
    assert pd.red_gate([b], after, bible)   # the finished beat alone would pass: its opening is the insert's


# ------------------------------------------------------------------------------- 2. restage of a RED carrier
def _restage(beat, bible):
    beats = [copy.deepcopy(beat)]
    manifest = {"shots": [{"shot_id": "B002_S01", "beat_id": "B002"}]}
    ratings = {"B002_S01": pp.rate_shot(dict(beat), bible)}
    assert ratings["B002_S01"]["level"] == "RED"
    log = pp.restage_red(beats, manifest, ratings, bible, cinematic_cutaways=True)
    return beats[0], log


def test_restage_red_keeps_a_must_show_carrier_as_a_static_insert():
    bible = _bible(True)
    b, log = _restage(HAND_ON_NOTICE, bible)
    action, opening = pp.must_show_insert(ITEM)
    assert (b["framing"], b["action_summary"], b["opening_state"]) == ("Insert", action, opening)
    assert "must_show" in b["restage_note"] and log[0]["restage"] == b["restage_note"]
    assert b["restage_from"][0]["action_summary"] == HAND_ON_NOTICE["action_summary"]
    assert pp.rate_shot(dict(b), bible)["level"] != "RED"
    assert rv._must_show_cover([b], bible)[0]["covers"]


def test_restage_red_flag_off_frames_the_item_out_as_today():
    """Today's face restage drops the item (b5 MUST_SHOW_UNSHOWN): pinned so flag off stays byte-identical."""
    bible = _bible(False)
    b, _ = _restage(HAND_ON_NOTICE, bible)
    assert b["framing"] == "Medium Close-up" and "below the bottom frame edge" in b["action_summary"]
    assert not rv._must_show_cover([b], bible)[0]["covers"]


def test_restage_red_of_a_person_item_or_a_non_carrier_is_unchanged():
    bible = _bible(True)
    bible["must_show"] = [{"what": "Andre Quinn on the porch with a pen; his hand on the final notice"}]
    other = dict(HAND_ON_NOTICE, action_summary="Andre's hand grips the final notice on the bench.")
    b, _ = _restage(other, bible)
    assert b["framing"] == "Medium Close-up"   # the item names a person: no insert of it, today's restage


# ------------------------------------------------------------------------------- 2. red_gate hint / task section
@pytest.mark.parametrize("flag", [True, False])
def test_red_gate_hint_keeps_the_must_show_item_in_view(flag):
    errs = pd.red_gate([B002], [HAND_ON_NOTICE], _bible(flag))
    assert len(errs) == 1 and errs[0].startswith("B002: still RED after this patch")
    if flag:
        assert f"keep {PLAIN} in view" in errs[0] and "take the hands off it" in errs[0]
        assert "the hands and the prop out of view" not in errs[0]
    else:
        assert pd._RED_HINT in errs[0]


def test_director_task_lines_name_the_red_must_show_carrier():
    f = {"class": "RED_SHOT_OPEN", "s": "S1", "beat_id": "B002", "key": "code|RED_SHOT_OPEN|B002|"}
    lines = pd.must_show_red_lines([B002], _bible(True), [f])
    assert lines and any("B002" in x and f"keep {PLAIN} in view" in x for x in lines)
    assert pd.must_show_red_lines([B002], _bible(False), [f]) == []
    assert pd.must_show_red_lines([B002], _bible(True), [{**f, "s": "S2"}]) == []


# ------------------------------------------------------------------------------- 1. error attribution formats
@pytest.mark.parametrize("err, kind, ref", [
    ("ops[77] (prop): prop needs a size", "op", "77"),
    ("ops[3]: op must be one of ('set', 'merge')", "op", "3"),
    ("ops[4] (set): beat 'B9' not found (judged on the ops that applied)", "op", "4"),
    ("B002: still RED after this patch: x (opening: \"y\"); z (set op)", "beat", "B002"),
    ("B002: still RED after this patch: x (set op) (judged on the ops that applied)", "beat", "B002"),
    ("B001__mf_merge: this patch adds HARD LOCATION_JUMP (x); change the op", "beat", "B001__mf_merge"),
    ("B003: PRESENCE_CUT_HIDDEN stays open: CHAR_A stands in frame", "beat", "B003"),
    ("B003: MISSING_CARRIER stays open: money '$5' carried by no caption", "beat", "B003"),
    ("B003: this patch drops a story fact a caption or line carried before: money '$5'", "beat", "B003"),
    ("B003: caption fact money '$5' is not in the source text", "beat", "B003"),
    ("B003: fields outside the whitelist changed: ['x']", "beat", "B003"),
    ("this patch adds film-wide HARD MUST_SHOW_UNSHOWN (must_show 'x' 43% covered); keep a picture field", "film",
     "MUST_SHOW_UNSHOWN"),
    ("this patch adds film-wide HARD LOCATION_UNKNOWN (x); keep", "whole", None),
    ("the beats of this patch no longer compile (ValueError); fix the op that broke them", "whole", None),
    ("source text changed (words added ['x'], lost [])", "whole", None),
    ("segment order changed", "whole", None),
    ("B999: still RED after this patch: x", "whole", None),   # no beat of the film
    ("something nobody wrote a parser for", "whole", None),
])
def test_error_target_of_every_gate_message(err, kind, ref):
    ids = {"B001", "B002", "B003", "B001__mf_merge"}
    assert pd.error_target(err, ids) == (kind, ref)


def test_op_beats_reduces_derived_ids_to_their_base():
    assert pd.op_beats({"op": "set", "beat_id": "B010__mf_split1"}) == {"B010"}
    assert pd.op_beats({"op": "merge", "beat_ids": ["B001__mf_merge", "B003"]}) == {"B001", "B003"}
    assert pd.op_beats({"op": "insert_bridge", "after": "B004", "fields": {}}) == {"B004"}
    assert pd.op_beats({"op": "must_show", "index": 0, "plant_beat": "B002", "payoff_beat": "B040"}) == {"B002", "B040"}
    assert pd.op_beats({"op": "prop", "prop_id": "P1"}) == set()


# ------------------------------------------------------------------------------- 1. reduce on real gates (fixture)
RED_TEXT = "Andre picks up the keys from the table."


def _reduce(P, ops, findings=()):
    bible = _load(P, "story_bible.json")
    bible["world_rules"][FLAG] = True
    return pd.reduce_answer(bible, _load(P, "beats.json"), ops, pd._segments(P), list(findings),
                            fact_source=pd._fact_source(P))


def test_reduce_keeps_the_good_ops_and_drops_the_failing_beats(tmp_path):
    """b5 attempt 1 shape: good ops, an op that leaves a beat RED, an op error. Today all ops go."""
    P, _, _ = _finished(tmp_path)
    beats = _load(P, "beats.json")
    quiet = [b["beat_id"] for b in beats if not b.get("dialogue")]
    ops = [{"op": "set", "beat_id": beats[0]["beat_id"], "fields": {"subtext": "good one"}},
           {"op": "set", "beat_id": quiet[1], "fields": {"action_summary": RED_TEXT}},
           {"op": "prop", "prop_id": "PROP_NEW"},
           {"op": "set", "beat_id": beats[-1]["beat_id"], "fields": {"subtext": "good two"}}]
    red = _reduce(P, ops)
    assert red["whole"] == [] and red["kept"] == [ops[0], ops[3]]
    dropped = {i for d in red["dropped"] for i in d["ops"]}
    assert dropped == {1, 2}
    assert any("still RED" in e for d in red["dropped"] for e in d["errors"])
    assert red["residual"] == [] and red["unfixed"] == []


def test_reduce_rejects_whole_on_an_unattributable_error(tmp_path):
    P, _, _ = _finished(tmp_path)
    beats = _load(P, "beats.json")
    spoken = next(b for b in beats if b.get("dialogue"))
    ops = [{"op": "set", "beat_id": beats[0]["beat_id"], "fields": {"subtext": "good one"}},
           {"op": "merge", "beat_ids": [beats[0]["beat_id"], beats[1]["beat_id"]]}]
    red = _reduce(P, ops)
    if red["whole"]:   # a merge across lines may break the source guard: the whole answer goes, as today
        assert red["kept"] == []
    red = _reduce(P, [{"op": "set", "beat_id": spoken["beat_id"], "fields": {"subtext": "ok"}}])
    assert red["whole"] == [] and len(red["kept"]) == 1


def test_reduce_keeps_a_must_show_item_covered(tmp_path):
    """b5 attempt 2 shape: the hand came off the carrier and the item left with it (film-wide MUST_SHOW_UNSHOWN).
    The ops on the item's carriers are dropped; the item stays covered; the other ops land."""
    P, _, _ = _finished(tmp_path)
    beats, bible = _load(P, "beats.json"), _load(P, "story_bible.json")
    cover = rv._must_show_cover(copy.deepcopy(beats), copy.deepcopy(bible))
    carriers = [c[0] for c in cover[0]["covers"]]
    assert carriers, "fixture: must_show [0] is covered before the patch"
    blank = {k: "Andre breathes slowly." for k in ("action_summary", "opening_state")}
    blank.update({k: "" for k in ("subtext", "gaze") if any(b.get(k) for b in beats)})
    good = next(b["beat_id"] for b in beats if b["beat_id"] not in carriers)
    ops = [{"op": "set", "beat_id": bid, "fields": blank} for bid in carriers]
    ops.append({"op": "set", "beat_id": good, "fields": {"subtext": "good one"}})
    red = _reduce(P, ops)
    assert red["whole"] == [] and red["kept"] == [ops[-1]], red
    after = [dict(b, subtext="good one") if b["beat_id"] == good else b for b in beats]
    assert rv._must_show_cover(after, bible)[0]["covers"]


def test_reduce_lists_an_untouched_open_red_beat_as_unfixed(tmp_path):
    """An answer that leaves an open RED_SHOT_OPEN beat alone: status quo, allowed and listed (the review raises the
    finding again and it still blocks the verdict); the other ops land."""
    P, _, _ = _finished(tmp_path)
    beats = _load(P, "beats.json")
    quiet = [b["beat_id"] for b in beats if not b.get("dialogue")]
    src = P / "beats.json"
    data = json.loads(src.read_text(encoding="utf-8"))
    for b in data:
        if b["beat_id"] == quiet[1]:
            b["action_summary"] = RED_TEXT
    src.write_text(json.dumps(data), encoding="utf-8")
    f = {"class": "RED_SHOT_OPEN", "s": "S1", "beat_id": quiet[1], "key": f"code|RED_SHOT_OPEN|{quiet[1]}|"}
    ops = [{"op": "set", "beat_id": beats[0]["beat_id"], "fields": {"subtext": "good one"}}]
    red = _reduce(P, ops, [f])
    assert red["whole"] == [] and red["kept"] == ops and red["unfixed"] == [quiet[1]]
    assert red["residual"] and "still RED" in red["residual"][0]


def _scene_beats(n=8):
    return [{"beat_id": f"B{i:03d}", "scene_id": "S1" if i <= n - 2 else "S2"} for i in range(1, n + 1)]


def _fake_judge(monkeypatch, rule):
    """`_judge` stand-in: `rule(ops)` gives the errors of an op list (the reduction's search, not the gates)."""
    def judge(bible, beats, ops, *a, **k):
        return rule(list(ops)), bible, beats
    monkeypatch.setattr(pd, "_judge", judge)


_HIDE = "B006: this patch adds HARD PRESENCE_CUT_HIDDEN (CHAR_B is off-frame here but stands in frame with CHAR_A)"


def test_reduce_finds_a_neighbour_culprit_beyond_two_beats_in_the_scene(monkeypatch):
    # b5pb r01: a set on B032 hid Bryce on B038 (6 beats, within 2 compiled cuts); the ±2 window held innocent ops
    ops = [{"op": "set", "beat_id": "B001", "fields": {"framing": "Medium Two-Shot"}},
           {"op": "set", "beat_id": "B005", "fields": {"subtext": "near, innocent"}},
           {"op": "prop", "id": "PROP_X", "fields": {"size": "small"}},
           {"op": "set", "beat_id": "B008", "fields": {"subtext": "other scene"}}]
    _fake_judge(monkeypatch, lambda c: [_HIDE] if ops[0] in c else [])
    red = pd.reduce_answer({}, _scene_beats(), ops, [], [])
    assert red["whole"] == [] and red["kept"] == ops[1:], red
    assert [d["ops"] for d in red["dropped"]] == [[0]]


def test_reduce_neighbour_culprits_that_only_fail_together_all_go(monkeypatch):
    ops = [{"op": "set", "beat_id": "B001", "fields": {"subtext": "a"}},
           {"op": "set", "beat_id": "B002", "fields": {"subtext": "b"}},
           {"op": "set", "beat_id": "B008", "fields": {"subtext": "other scene"}}]
    _fake_judge(monkeypatch, lambda c: [_HIDE] if ops[0] in c and ops[1] in c else [])
    red = pd.reduce_answer({}, _scene_beats(), ops, [], [])
    assert red["whole"] == [] and red["kept"] == [ops[2]], red   # fail closed within the scene, never the other one


def test_reduce_whole_reject_lists_every_error_of_the_full_answer(monkeypatch):
    # b5pb r01 step 6 showed 1 error (the last pass's) where the full answer had 4: a retry fixes what it is shown
    ops = [{"op": "set", "beat_id": "B001", "fields": {"subtext": "a"}},
           {"op": "set", "beat_id": "B003", "fields": {"subtext": "b"}}]
    full = ["B001: still RED after this patch: x", "B003: this patch adds HARD LOCATION_JUMP (y)"]
    _fake_judge(monkeypatch, lambda c: (full if len(c) == 2 else []) + ["source text changed (words added)"])
    red = pd.reduce_answer({}, _scene_beats(), ops, [], [])
    assert red["whole"] == ["source text changed (words added)"] and red["kept"] == []
    assert red["all"] == full + ["source text changed (words added)"]


def test_merge_kept_new_ops_replace_the_kept_ops_of_their_beats():
    kept = [{"op": "set", "beat_id": "B001", "fields": {"subtext": "a"}},
            {"op": "set", "beat_id": "B002", "fields": {"subtext": "b"}},
            {"op": "prop", "prop_id": "P1", "description": "x"},
            {"op": "merge", "beat_ids": ["B020", "B021"]},
            {"op": "set", "beat_id": "B020__mf_merge", "fields": {"subtext": "m"}},
            {"op": "prop", "prop_id": "P2", "description": "y"}]
    new = [{"op": "set", "beat_id": "B002", "fields": {"subtext": "c"}},
           {"op": "prop", "prop_id": "P1", "description": "x"},          # equal to a kept op: dropped
           {"op": "set", "beat_id": "B005", "fields": {"subtext": "d"}},
           {"op": "set", "beat_id": "B020__mf_merge", "fields": {"subtext": "n"}},
           {"op": "prop", "prop_id": "P2", "description": "z"}]
    # Codex r1 #9: the kept merge stays (the new set names its output id); the kept set on the output id is replaced
    assert pd.merge_kept(kept, new) == [kept[0], kept[2], kept[3], new[0], new[2], new[3], new[4]]


def test_merge_kept_a_redone_bridge_replaces_the_kept_one_and_its_edits():
    kept = [{"op": "insert_bridge", "after": "B001", "fields": {"action_summary": "A brass bell hangs still."}},
            {"op": "set", "beat_id": "B001__mf_bridge1", "fields": {"subtext": "bell"}},
            {"op": "split", "beat_id": "B001", "parts": []},
            {"op": "set", "beat_id": "B001__mf_split1", "fields": {"subtext": "kept"}}]
    new = [{"op": "insert_bridge", "after": "B001", "fields": {"action_summary": "A wall clock, hands still."}},
           {"op": "set", "beat_id": "B001__mf_bridge1", "fields": {"subtext": "The clock has stopped"}}]
    # Codex r2 #7: one bridge after B001, the retry's set lands on the retry's bridge; the kept split and its edit stay
    assert pd.merge_kept(kept, new) == [kept[2], kept[3], new[0], new[1]]


# ------------------------------------------------------------------------------- 1. auto loop, flag on / off
BAD_OPS = None


def _flagged(call, flag):
    def wrapped(prompt):
        if "story bible for" in prompt:
            bible = json.loads(call(prompt))
            rules = bible.setdefault("world_rules", {})
            rules.pop(FLAG, None)
            if flag is not None:
                rules[FLAG] = flag
            return json.dumps(bible)
        return call(prompt)
    return wrapped


def _bad_extra(P):
    beats = _load(P, "beats.json")
    quiet = [b["beat_id"] for b in beats if not b.get("dialogue")]
    return [{"op": "set", "beat_id": quiet[-1], "fields": {"action_summary": RED_TEXT}},
            {"op": "prop", "prop_id": "PROP_NEW"}]


def _director(always_bad):
    tries = []

    def director(P, rnd, prompt):
        tries.append(prompt)
        ans = _director_fix(P, rnd, prompt)
        if always_bad or len(tries) == 1:
            ans["ops"] = ans["ops"] + _bad_extra(P)
        return ans
    return director, tries


def test_auto_flag_on_keeps_the_good_ops_across_the_retry(tmp_path, no_fact_audit):
    P, segs, man = _prepared(tmp_path)
    director, tries = _director(always_bad=False)
    code, info = pd.auto_run(P, _flagged(_fake_model(P, segs, man, director=director), True), max_rounds=1)
    assert len(tries) == 2, info.get("summary")
    assert "ops passed and are kept" in tries[1] and "still RED" in tries[1] and "ops[" in tries[1]
    assert not pd.kept_path(P, 1).is_file()
    final = json.loads(pd.director_answer(P, 1).read_text(encoding="utf-8"))
    assert not any(op.get("op") == "prop" for op in final["ops"])
    assert not any(op.get("fields", {}).get("action_summary") == RED_TEXT for op in final["ops"])
    assert code in (pd.EXIT_PASS, pd.EXIT_WARN), info["summary"]


def test_auto_flag_on_accepts_the_kept_subset_at_the_reject_cap(tmp_path, no_fact_audit):
    P, segs, man = _prepared(tmp_path)
    director, tries = _director(always_bad=True)
    code, info = pd.auto_run(P, _flagged(_fake_model(P, segs, man, director=director), True), max_rounds=1)
    st = _load(P, "preprod/director/auto_state.json")
    assert len(tries) == pd.MAX_REJECTS and st["round"] == 1, info.get("summary")
    part = st["partial"]["1"]
    assert part["kept"] > 0 and part["dropped"] >= 2
    final = json.loads(pd.director_answer(P, 1).read_text(encoding="utf-8"))
    assert len(final["ops"]) == part["kept"]
    assert not any(op.get("op") == "prop" for op in final["ops"])
    assert "rejected 3 times" not in info["summary"]


class _Crash(BaseException):
    pass


def _crash_once(monkeypatch, method, when):
    real = getattr(Path, method)
    hit = []

    def boom(self, *a, **k):
        if not hit and when(self):
            hit.append(self)
            raise _Crash(f"{method} {self.name}")
        return real(self, *a, **k)
    monkeypatch.setattr(Path, method, boom)
    return hit


def test_auto_flag_on_resume_does_not_count_a_reject_twice(tmp_path, no_fact_audit, monkeypatch):
    # Codex r2 #4: a crash after the reject is saved and before the answer is removed
    P, segs, man = _prepared(tmp_path)
    director, tries = _director(always_bad=False)
    model = _flagged(_fake_model(P, segs, man, director=director), True)
    hit = _crash_once(monkeypatch, "unlink", lambda p: p.name == "director_patch_r01.json")
    with pytest.raises(_Crash):
        pd.auto_run(P, model, max_rounds=1)
    assert hit and _load(P, "preprod/director/auto_state.json")["rejects"]["director_patch_r01.json"] == 1
    code, info = pd.auto_run(P, model, max_rounds=1)
    st = _load(P, "preprod/director/auto_state.json")
    assert st["rejects"]["director_patch_r01.json"] == 1 and len(tries) == 2, info.get("summary")
    assert len(list((P / "preprod" / "answers").glob("director_patch_r01.rejected*.json"))) == 1
    assert st["round"] == 1


def test_auto_flag_on_cap_acceptance_keeps_its_partial_record_after_a_crash(tmp_path, no_fact_audit, monkeypatch):
    # Codex r2 #5: a crash while the kept subset is written over the answer
    P, segs, man = _prepared(tmp_path)
    director, tries = _director(always_bad=True)
    model = _flagged(_fake_model(P, segs, man, director=director), True)
    hit = _crash_once(monkeypatch, "write_text", lambda p: p.name == "director_patch_r01.json"
                      and (p.parent / "director_patch_r01.rejected3.json").is_file())
    with pytest.raises(_Crash):
        pd.auto_run(P, model, max_rounds=1)
    assert hit
    code, info = pd.auto_run(P, model, max_rounds=1)
    st = _load(P, "preprod/director/auto_state.json")
    assert len(tries) == pd.MAX_REJECTS and st["round"] == 1, info.get("summary")
    assert st["rejects"]["director_patch_r01.json"] == pd.MAX_REJECTS and st["partial"]["1"]["dropped"] >= 2
    final = json.loads(pd.director_answer(P, 1).read_text(encoding="utf-8"))
    assert len(final["ops"]) == st["partial"]["1"]["kept"]


@pytest.mark.parametrize("flag", [None, False, "true", 1])
def test_auto_flag_off_rejects_the_whole_answer_as_today(tmp_path, no_fact_audit, flag):
    P, segs, man = _prepared(tmp_path)
    director, tries = _director(always_bad=True)
    code, info = pd.auto_run(P, _flagged(_fake_model(P, segs, man, director=director), flag), max_rounds=1)
    st = _load(P, "preprod/director/auto_state.json")
    assert code == pd.EXIT_BLOCKED and "rejected 3 times" in info["summary"]
    assert "partial" not in st and st["round"] == 0
    assert "ops passed and are kept" not in tries[1]
    assert not pd.kept_path(P, 1).is_file()


# b5pb2 B012: the lens retry fixed the axis and brought the rejected phone back, because the gate rewrites the
# task on every run and only the latest rejection was shown
PHONE = 'findings[0]: patch rejected: it would leave B001 RED: hands on small object (action: "holds his phone")'
AXIS = "findings[0]: patch rejected: B001 AXIS_MISMATCH"


def _lens_rejected_twice(monkeypatch):
    real, seen = pd.R.review_gate, []

    def gate(project_dir, **kw):
        code, rep = real(project_dir, **kw)
        name = "review_continuity_CH01.json"
        if len(seen) < 2 and (rv.review_dir(project_dir) / "review_state.json").is_file():
            # the real gate rewrites the task on every run: the earlier feedback is gone from it
            task = rv.review_dir(project_dir) / name.replace(".json", "_task.md")
            text = task.read_text(encoding="utf-8")
            task.write_text(text.split("\n## Previous answer REJECTED", 1)[0].split("\nYour previous answer", 1)[0],
                            encoding="utf-8")
            errs = [(PHONE, AXIS)[len(seen)]]
            seen.append(errs)
            rep.setdefault("lens_answers", {})["rejected"] = {name: errs}
            return rv.EXIT_REVIEW_REJECTED, rep
        return code, rep
    monkeypatch.setattr(pd.R, "review_gate", gate)


@pytest.mark.parametrize("flag", [True, None])
def test_lens_retry_keeps_every_earlier_rejection_binding(tmp_path, no_fact_audit, monkeypatch, flag):
    P, segs, man = _prepared(tmp_path)
    _lens_rejected_twice(monkeypatch)
    prompts = []
    call = _flagged(_fake_model(P, segs, man), flag)

    def model(prompt):
        if "review_continuity_CH01.json" in prompt:
            prompts.append(prompt)
        return call(prompt)
    lines = []
    real_wait = pd._wait

    def wait(project_dir, info, stage, tasks, note=""):
        lines.extend(pd.wait_lines({"stage": stage, "tasks": tasks}))
        return real_wait(project_dir, info, stage, tasks, note)
    monkeypatch.setattr(pd, "_wait", wait)
    pd.auto_run(P, model, max_rounds=1)
    third = prompts[2]
    if flag:
        assert "Earlier answers REJECTED" in third and PHONE in third and AXIS in third
        assert any(line.strip() == f"rejected earlier (do not bring back): {PHONE}" for line in lines)
    else:   # flag off: only the latest rejection, as today
        assert "Earlier answers REJECTED" not in third and PHONE not in third and AXIS in third
        assert not any("rejected earlier" in line for line in lines)
        assert "lens_reject_hist" not in _load(P, "preprod/director/auto_state.json")


# ------------------------------------------------------------------------------- b5 bed (the real answers)
def _b5_reduce(n):
    from muse_studio.core import preprod_director as D
    beats, bible = pp._read_json(B5 / "beats.json"), pp._read_json(B5 / "story_bible.json")
    bible["world_rules"][FLAG] = True
    findings = D.open_findings(B5)
    ops = json.loads((B5 / f"preprod/answers/director_patch_r01.rejected{n}.json").read_text(encoding="utf-8"))["ops"]
    red = D.reduce_answer(bible, beats, ops, D._segments(B5), findings, fact_source=D._fact_source(B5),
                          cinematic_cutaways=True)
    return beats, bible, ops, red


@pytest.mark.skipif(not (B5 / "preprod/answers/director_patch_r01.rejected1.json").is_file(), reason="b5 bed absent")
@pytest.mark.parametrize("n", [1, 2, 3])
def test_b5_answers_keep_their_good_ops(n):
    beats, bible, ops, red = _b5_reduce(n)
    assert red["whole"] == [], red["whole"]
    assert len(red["kept"]) >= len(ops) // 2, (len(red["kept"]), red["dropped"])
    dropped_beats = {b for d in red["dropped"] for i in d["ops"] for b in pd.op_beats(ops[i])}
    assert "B002" in dropped_beats   # every b5 attempt failed on the county notice carrier
    # what lands keeps must_show [0] covered (b5 attempt 2 lost it)
    nb, nbeats, _, errs = pd.apply_ops(bible, beats, red["kept"], pd._segments(B5), fact_source=pd._fact_source(B5))
    assert errs == []
    assert rv._must_show_cover(nbeats, nb)[0]["covers"]


def _director_alternating():
    """Attempt 1 adds a RED beat text, attempt 2 a bad prop instead, attempt 3 is clean (b5pb2 B012 shape)."""
    tries = []

    def director(P, rnd, prompt):
        tries.append(prompt)
        ans = _director_fix(P, rnd, prompt)
        bad = _bad_extra(P)
        if len(tries) == 1:
            ans["ops"] = ans["ops"] + bad[:1]
        elif len(tries) == 2:
            ans["ops"] = ans["ops"] + bad[1:]
        return ans
    return director, tries


@pytest.mark.parametrize("flag", [True, None])
def test_director_retry_keeps_every_earlier_rejection_binding(tmp_path, no_fact_audit, monkeypatch, flag):
    P, segs, man = _prepared(tmp_path)
    director, tries = _director_alternating()
    lines = []
    real_wait = pd._wait

    def wait(project_dir, info, stage, tasks, note=""):
        lines.extend(pd.wait_lines({"stage": stage, "tasks": tasks}))
        return real_wait(project_dir, info, stage, tasks, note)
    monkeypatch.setattr(pd, "_wait", wait)
    pd.auto_run(P, _flagged(_fake_model(P, segs, man, director=director), flag), max_rounds=1)
    assert len(tries) == 3, len(tries)
    if flag:
        third = tries[2].split("## Earlier answers REJECTED", 1)
        assert len(third) == 2 and "B0" in third[1] and "RED" in third[1]   # attempt 1's RED beat, still binding
        assert any("rejected earlier (do not bring back)" in line and "RED" in line for line in lines)
    else:   # flag off: the task shows only the latest rejection, as today
        assert "Earlier answers REJECTED" not in tries[2]
        assert not any("rejected earlier" in line for line in lines)
        assert "director_reject_hist" not in _load(P, "preprod/director/auto_state.json")


@pytest.mark.parametrize("flag", [True, None])
def test_director_rejections_stay_in_their_round(tmp_path, no_fact_audit, flag):
    """Default cap 2: r01's rejections (2 rejects, accepted at attempt 3) never reach the r02 task, and r02's reject
    count starts at 0 (both are keyed by the round's answer file)."""
    P, segs, man = _prepared(tmp_path)
    director, tries = _director_alternating()
    pd.auto_run(P, _flagged(_fake_model(P, segs, man, director=director), flag))
    assert len(tries) == 4 and tries[3].startswith("# Pre-production director, round 2 of 2")
    for head in ("## Your previous answer was REJECTED", "## Earlier answers REJECTED", "PROP_NEW"):
        assert head not in tries[3]
    st = _load(P, "preprod/director/auto_state.json")
    assert set(st["rejects"]) == {"director_patch_r01.json"} and st["rejects"]["director_patch_r01.json"] == 2
    assert set(st.get("director_reject_hist") or {}) <= {"director_patch_r01.json"}


@pytest.mark.parametrize("s1", [False, True])
def test_lens_task_states_the_patch_gate_rules_up_front(tmp_path, s1):
    """r5u1: all 6 lens r00 answers were rejected on attempt 1 for gate rules the task never stated. Flag on: every
    patching lens task carries the gate rules (RED staging, opening-state cast, partner presence, screen axis) and the
    bible's SCREEN AXIS table before the answer file line; report-only story_flow (S1 off) gets none. Flag off: the
    tasks are byte-identical to today's."""
    P, _, _ = _finished(tmp_path)
    bp = P / "story_bible.json"
    bible = _load(P, "story_bible.json")
    rules = bible.setdefault("world_rules", {})
    rules[rv.S1_FLAG] = s1   # the fixture bible may carry it on
    bp.write_text(json.dumps(bible), encoding="utf-8")
    off = {Path(t["task"]).name: Path(t["task"]).read_text(encoding="utf-8") for t in rv.review_prepare(P)["plan"]}
    assert not any("Patch gate (binding)" in v for v in off.values())
    rules[FLAG] = True
    bp.write_text(json.dumps(bible), encoding="utf-8")
    on = {Path(t["task"]).name: Path(t["task"]).read_text(encoding="utf-8") for t in rv.review_prepare(P)["plan"]}
    assert set(on) == set(off)
    for name, text in on.items():
        patching = s1 or "story_flow" not in name
        assert ("Patch gate (binding)" in text) is patching, name
        if not patching:
            assert text == off[name]
            continue
        for words in ("RED staging", "Cast in the opening state", "Partner presence", "SCREEN AXIS"):
            assert words in text, (name, words)
        assert text.index("Patch gate (binding)") < text.index("Answer file (write only this)")
        start, end = text.index("- Patch gate (binding)"), text.index("\nAnswer file (write only this)")
        assert text[:start] + text[end:] == off[name]   # the block is the only change


# ------------------------------------------------------------- R5 step 8: same-field lens collision + lens must_show
from muse_studio.tests import test_preprod_review as _tpr  # noqa: E402

BASE_OS = "Andre screen-left, Bryce screen-right, hands empty, mouths closed."
JAW = BASE_OS[:-1] + ", Andre's jaw set."
EYES = BASE_OS[:-1] + ", Bryce's eyes narrowed."
BOTH = BASE_OS[:-1] + ", Andre's jaw set, Bryce's eyes narrowed."


def _review_project(tmp_path, flag=True, s1=False):
    P = _tpr._finished(tmp_path)
    bible = _load(P, "story_bible.json")
    bible.setdefault("world_rules", {}).update({rv.S1_FLAG: s1, **({FLAG: True} if flag else {})})
    (P / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    rv.review_prepare(P)
    return P


def _collide(P, one=JAW, two=EYES):
    """r5u1 B009/B040: continuity and generability both patch B001 opening_state, with different values."""
    ch = _load(P, "beats.json")[0]["chapter_id"]

    def row(text, value):
        return {"beat_id": "B001", "severity": "HARD", "class": "ACTION_OPENING_STATE_MISMATCH", "finding": text,
                "patch": {"opening_state": value}}
    return _tpr._write_lens_answers(P, {("continuity", ch): [row("the jaw is not set", one)],
                                        ("generability", ch): [row("the eyes read blank", two)]})


def _rows(rep):
    return {f["source"]: f for f in rep["findings"] if f.get("source") in rv.LENSES}


def _merge_task(rep):
    tasks = (rep.get("merge") or {}).get("tasks") or []
    assert len(tasks) == 1, rep.get("merge")
    text = Path(tasks[0]["task"]).read_text(encoding="utf-8")
    labels = {lens: next(ln.split(":")[0].strip("- ").strip() for ln in text.splitlines()
                         if ln.startswith("- F") and f" {lens} " in ln) for lens in ("continuity", "generability")}
    return tasks[0], text, labels


def _answer_merge(task, values, fixes):
    Path(task["answer"]).write_text(json.dumps({"beat_id": "B001", "values": values, "fixes": fixes}), encoding="utf-8")


@pytest.mark.parametrize("s1", [False, True])
def test_same_field_collision_waits_for_one_merge_task(tmp_path, s1):
    """Flag on: two lens patches on one beat field are never resolved silently. The gate writes nothing and waits on
    one merge task that shows both findings and both values and names its own answer file."""
    P = _review_project(tmp_path, s1=s1)
    _collide(P)
    before = (P / "beats.json").read_text(encoding="utf-8")
    code, rep = rv.review_gate(P)
    assert code == rv.EXIT_REVIEW_WAITING and rep["keyframes_blocked"]
    task, text, labels = _merge_task(rep)
    assert (P / "beats.json").read_text(encoding="utf-8") == before
    for words in (JAW, EYES, "the jaw is not set", "the eyes read blank", task["answer"], "opening_state",
                  "Patch gate (binding)"):
        assert words in text, words
    assert set(labels.values()) == {"F1", "F2"}


@pytest.mark.parametrize("s1", [False, True])
def test_b040_the_finding_a_merge_does_not_list_stays_open(tmp_path, s1):
    """r5u1 B040: the losing patch's finding must stay open, never read fixed over a value it did not write."""
    P = _review_project(tmp_path, s1=s1)
    _collide(P)
    task, _, labels = _merge_task(rv.review_gate(P)[1])
    _answer_merge(task, {"opening_state": JAW}, [labels["continuity"]])
    code, rep = rv.review_gate(P)
    assert code == rv.EXIT_REVIEW_OPEN, rep["summary"]
    assert _load(P, "beats.json")[0]["opening_state"] == JAW
    rows = _rows(rep)
    assert rows["continuity"]["status"] == "fixed"
    assert rows["generability"]["status"] == "open" and "merge" in rows["generability"]["note"]


@pytest.mark.parametrize("s1", [False, True])
def test_b009_a_merge_that_lists_both_closes_both_and_a_rerun_keeps_it(tmp_path, s1):
    """r5u1 B009/B037: one merged value that fixes both findings closes both; the row carries the merged value (the
    harvest replays it) and a rerun of the gate in the same round changes nothing (no lens reject, same beat, same
    statuses)."""
    P = _review_project(tmp_path, s1=s1)
    _collide(P)
    task, _, labels = _merge_task(rv.review_gate(P)[1])
    _answer_merge(task, {"opening_state": BOTH}, sorted(labels.values()))
    code, rep = rv.review_gate(P)
    assert code == 0, rep["summary"]
    assert _load(P, "beats.json")[0]["opening_state"] == BOTH
    assert {k: r["status"] for k, r in _rows(rep).items()} == {"continuity": "fixed", "generability": "fixed"}
    assert all(r["patch"] == {"opening_state": BOTH} for r in _rows(rep).values())
    beats = (P / "beats.json").read_text(encoding="utf-8")
    code2, rep2 = rv.review_gate(P)
    assert code2 == 0 and not rep2["lens_answers"]["rejected"]
    assert (P / "beats.json").read_text(encoding="utf-8") == beats
    assert {k: r["status"] for k, r in _rows(rep2).items()} == {"continuity": "fixed", "generability": "fixed"}


def test_a_merge_rejected_up_to_the_cap_falls_back_to_the_first_patch(tmp_path):
    """Code limits only: a merge answer the gate keeps rejecting never fails the run. After MERGE_MAX_REJECTS the first
    patch (task order) is applied and the other finding stays open."""
    P = _review_project(tmp_path)
    _collide(P)
    task, _, labels = _merge_task(rv.review_gate(P)[1])
    for n in range(1, rv.MERGE_MAX_REJECTS + 1):
        _answer_merge(task, {"action_summary": "Andre waits."}, [labels["continuity"]])   # wrong field
        code, rep = rv.review_gate(P)
        if n < rv.MERGE_MAX_REJECTS:
            assert code == rv.EXIT_REVIEW_WAITING
            t = rep["merge"]["tasks"][0]
            assert t["rejected"] and Path(t["previous"]).is_file()
    assert code == rv.EXIT_REVIEW_OPEN, rep["summary"]
    assert _load(P, "beats.json")[0]["opening_state"] == JAW
    rows = _rows(rep)
    assert rows["continuity"]["status"] == "fixed" and rows["generability"]["status"] == "open"


@pytest.mark.parametrize("s1", [False, True])
def test_flag_off_collision_is_resolved_as_today(tmp_path, s1):
    """Flag off: no merge task, today's resolution (S1 off: the later patch wins and both read fixed; S1 on: the first
    wins and the other is refused)."""
    P = _review_project(tmp_path, flag=False, s1=s1)
    _collide(P)
    code, rep = rv.review_gate(P)
    assert "merge" not in rep and not list(rv.review_dir(P).glob("review_merge_*"))
    rows = _rows(rep)
    if s1:
        assert code == rv.EXIT_REVIEW_OPEN and _load(P, "beats.json")[0]["opening_state"] == JAW
        assert rows["generability"]["status"] == "open" and "patch refused" in rows["generability"]["note"]
    else:
        assert code == 0 and _load(P, "beats.json")[0]["opening_state"] == EYES
        assert rows["continuity"]["status"] == rows["generability"]["status"] == "fixed"


TOWEL = "a red towel hangs over the corner post"


@pytest.mark.parametrize("flag", [True, False])
def test_b022_a_lens_patch_that_drops_a_must_show_item_is_rejected(tmp_path, flag):
    """r5u1 r01 B022: a lens patch removed the only words that showed a must_show item. Flag on: the lens gate rejects
    it with its own error class, as the director gate does. Flag off: accepted as today."""
    P = _tpr._finished(tmp_path)
    beats = _load(P, "beats.json")
    beats[0]["opening_state"] = BASE_OS + " Behind them " + TOWEL + "."
    (P / "beats.json").write_text(json.dumps(beats), encoding="utf-8")
    bible = _load(P, "story_bible.json")
    bible.setdefault("world_rules", {}).update({FLAG: True} if flag else {})
    bible["must_show"] = [{"what": TOWEL, "chapter_id": "CH01"}]
    (P / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    rv.review_prepare(P)
    ch = beats[0]["chapter_id"]
    _tpr._write_lens_answers(P, {("continuity", ch): [
        {"beat_id": "B001", "severity": "HARD", "class": "OPENING_STATE_CLUTTER", "finding": "too much in frame",
         "patch": {"opening_state": BASE_OS}}]})
    code, rep = rv.review_gate(P)
    errs = [e for v in rep["lens_answers"]["rejected"].values() for e in v]
    if flag:
        assert code == rv.EXIT_REVIEW_REJECTED
        assert any("MUST_SHOW_DROPPED" in e and "B001" in e for e in errs), errs
    else:
        assert not errs and _load(P, "beats.json")[0]["opening_state"] == BASE_OS


def test_a_code_only_run_stays_blocked_while_a_merge_waits(tmp_path):
    """Codex r1 H6: a merge WAIT marks the lens review pending, so a code-only rerun never lifts the block."""
    P = _review_project(tmp_path)
    _collide(P)
    assert rv.review_gate(P)[0] == rv.EXIT_REVIEW_WAITING
    code, rep = rv.review_gate(P, code_only=True)
    assert rep["keyframes_blocked"] and rep.get("lens_pending"), rep.get("summary")


def test_a_merge_that_drops_a_must_show_item_is_rejected(tmp_path):
    """Codex r1 H1: the merged value goes through the must_show check too (both lens values kept the item)."""
    P = _review_project(tmp_path)
    beats = _load(P, "beats.json")
    beats[0]["opening_state"] = BASE_OS + " Behind them " + TOWEL + "."
    (P / "beats.json").write_text(json.dumps(beats), encoding="utf-8")
    bible = _load(P, "story_bible.json")
    bible["must_show"] = [{"what": TOWEL, "chapter_id": "CH01"}]
    (P / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    rv.review_prepare(P)
    _collide(P, JAW + " Behind them " + TOWEL + ".", EYES + " Behind them " + TOWEL + ".")
    code, rep = rv.review_gate(P)
    assert code == rv.EXIT_REVIEW_WAITING, rep.get("lens_answers")
    task, text, labels = _merge_task(rep)
    assert TOWEL in text
    _answer_merge(task, {"opening_state": BOTH}, sorted(labels.values()))
    code, rep = rv.review_gate(P)
    assert code == rv.EXIT_REVIEW_WAITING
    assert any("MUST_SHOW_DROPPED" in e for e in rep["merge"]["tasks"][0]["rejected"])
    assert _load(P, "beats.json")[0]["opening_state"].endswith(TOWEL + ".")


def test_a_rerun_after_the_round_is_archived_drops_the_merge_record(tmp_path):
    P = _review_project(tmp_path)
    _collide(P)
    task, _, labels = _merge_task(rv.review_gate(P)[1])
    _answer_merge(task, {"opening_state": BOTH}, sorted(labels.values()))
    assert rv.review_gate(P)[0] == 0 and (rv.review_dir(P) / rv.MERGE_STATE).is_file()
    pd._archive_review(P, 1)
    assert not (rv.review_dir(P) / rv.MERGE_STATE).is_file()
    assert not list((pp.preprod_dir(P) / "answers").glob("review_merge_*"))


def _collide_lens(P, lens, chapter):
    """Round 1 only: continuity and generability patch the opening_state of the chapter's first beat, two values."""
    beats = [b for b in _load(P, "beats.json") if b.get("chapter_id") == chapter]
    first = beats[0]
    os0 = (first.get("opening_state") or "").rstrip(".")
    rows = []
    if lens in ("continuity", "generability") and "quiet" not in (first.get("opening_state") or ""):
        add = {"continuity": "the room is quiet", "generability": "the light is low"}[lens]
        rows.append({"beat_id": first["beat_id"], "severity": "HARD", "class": "ACTION_OPENING_STATE_MISMATCH",
                     "finding": f"{lens}: the opening lacks {add}", "patch": {"opening_state": f"{os0}, {add}."}})
    return rows


def test_auto_waits_on_the_merge_task_and_writes_the_merged_value(tmp_path, no_fact_audit, monkeypatch):
    """The auto loop: a merge WAIT is its own stage (never `review exit 2`), the answer lands, the run goes on."""
    P, segs, man = _prepared(tmp_path)
    call = _flagged(_fake_model(P, segs, man, lens=_collide_lens), True)
    merges = []

    def model(prompt):
        if prompt.startswith("# Same-field merge"):
            merges.append(prompt)
            bid = prompt.split("beat ", 1)[1].split(",", 1)[0]
            cur = next(b for b in _load(P, "beats.json") if b["beat_id"] == bid)
            os0 = (cur.get("opening_state") or "").rstrip(".")
            labels = sorted({ln.split(":")[0].strip("- ").strip() for ln in prompt.splitlines() if ln.startswith("- F")})
            return json.dumps({"beat_id": bid, "values": {"opening_state": f"{os0}, the room is quiet, the light is low."},
                               "fixes": labels})
        return call(prompt)
    stages = []
    real_wait = pd._wait

    def wait(project_dir, info, stage, tasks, note=""):
        stages.append((stage, note))
        return real_wait(project_dir, info, stage, tasks, note)
    monkeypatch.setattr(pd, "_wait", wait)
    code, info = pd.auto_run(P, model, max_rounds=1)
    assert merges and any(s.endswith("(merge)") for s, _ in stages), stages
    assert not any("review exit" in n for _, n in stages), stages
    assert any("the room is quiet, the light is low" in str(b.get("opening_state")) for b in _load(P, "beats.json"))


def _two_in_one_lens(P, reverse=False):
    ch = _load(P, "beats.json")[0]["chapter_id"]
    rows = [{"beat_id": "B001", "severity": "HARD", "class": "ACTION_OPENING_STATE_MISMATCH", "finding": text,
             "patch": {"opening_state": value}} for text, value in (("the jaw is not set", JAW),
                                                                     ("the eyes read blank", EYES))]
    return _tpr._write_lens_answers(P, {("continuity", ch): rows[::-1] if reverse else rows})


@pytest.mark.parametrize("s1", [False, True])
def test_a_merge_record_follows_the_finding_not_its_position(tmp_path, s1):
    """Codex r2 H5: the findings of one lens come back in another order on a rerun; the finding the merge listed stays
    the fixed one (the record keeps patch keys, not F labels)."""
    P = _review_project(tmp_path, s1=s1)
    _two_in_one_lens(P)
    task = rv.review_gate(P)[1]["merge"]["tasks"][0]
    text = Path(task["task"]).read_text(encoding="utf-8")
    jaw = next(ln.split(":")[0].strip("- ").strip() for ln in text.splitlines()
               if ln.startswith("- F") and "jaw" in ln)
    _answer_merge(task, {"opening_state": JAW}, [jaw])
    code, rep = rv.review_gate(P)
    by_text = {r["finding"]: r["status"] for r in rep["findings"] if r.get("source") == "continuity"}
    assert by_text == {"the jaw is not set": "fixed", "the eyes read blank": "open"}, by_text
    _two_in_one_lens(P, reverse=True)
    code2, rep2 = rv.review_gate(P)
    assert not rep2["lens_answers"]["rejected"] and "merge" not in rep2
    by_text2 = {r["finding"]: r["status"] for r in rep2["findings"] if r.get("source") == "continuity"}
    assert by_text2 == by_text and _load(P, "beats.json")[0]["opening_state"] == JAW


def test_flag_off_archive_leaves_a_merge_record_as_it_was(tmp_path):
    """Codex r2 M9: flag off, _archive_review does not touch merge_state.json (a project that had the flag once)."""
    P = _review_project(tmp_path, flag=False)
    _tpr._write_lens_answers(P)
    assert rv.review_gate(P)[0] == 0
    ms = rv.review_dir(P) / rv.MERGE_STATE
    ms.write_text('{"beats": {}}', encoding="utf-8")
    pd._archive_review(P, 1)
    assert ms.read_text(encoding="utf-8") == '{"beats": {}}'


def test_flag_off_validate_returns_no_reference_film(tmp_path):
    P = _review_project(tmp_path, flag=False)
    _collide(P)
    bible, beats = _load(P, "story_bible.json"), _load(P, "beats.json")
    assert "work" not in rv.validate_review_answers(P, beats, bible)


# --------------------------------------------- R5 step 9: director gate rules up front, B009 look drift, defect 8
from muse_studio import cli as _cli  # noqa: E402
from muse_studio.core.screenplay_compiler import ScreenplayCompiler  # noqa: E402


def _director_task(P, findings, rejected=()):
    return pd.write_director_task(P, 1, findings, rejected=rejected).read_text(encoding="utf-8")


def test_director_task_states_the_gate_rules_up_front_and_the_neighbour_cuts(tmp_path):
    """r5u2: PRESENCE_CUT_HIDDEN was 11 of 15 director reject lines, most on a neighbour of the beat the answer fixed.
    Flag on: the gate rules (partner presence, the cascade, the object-insert rule, the listener enums, the SCREEN AXIS
    table) come before the story, and a table lists every compiled cut within 2 of each beat with an open finding or a
    rejected op, in the same scene. Flag off: the task is byte-identical; the two blocks are the only change."""
    P, _, _ = _finished(tmp_path)
    mp = P / "shots_manifest.json"
    man = _load(P, "shots_manifest.json")
    single = next(s for s in man["shots"] if s["beat_id"] == "B005")
    single["blocking"].update(tier="medium", in_frame=["CHAR_ANDRE"], off_frame=["CHAR_BRYCE"])
    other = next(s for s in man["shots"] if s["beat_id"] == "B002")
    other["blocking"]["scene"] = "chunk_01::S2"   # another scene: never in B004's window
    mp.write_text(json.dumps(man), encoding="utf-8")
    f = rv._finding("PRESENCE_CUT_HIDDEN", "HARD", "B004", "B004 hides Bryce", "S004")
    finding = {**f, "key": pd.finding_key(f), "s": pd.severity_of(f)}   # as open_findings lists it
    rejected = ["director op rejected: PRESENCE_CUT_HIDDEN on B007 (Bryce in frame two cuts back)"]
    off = _director_task(P, [finding], rejected)
    assert pd.GATE_UP_FRONT_HEAD not in off and pd.NEIGHBOUR_HEAD not in off
    bp = P / "story_bible.json"
    bible = _load(P, "story_bible.json")
    bible.setdefault("world_rules", {})[FLAG] = True
    bp.write_text(json.dumps(bible), encoding="utf-8")
    on = _director_task(P, [finding], rejected)
    head = on.index(pd.GATE_UP_FRONT_HEAD)
    assert head < on.index("## Story bible (ids)") < on.index(pd.NEIGHBOUR_HEAD)
    rules = on[head:on.index("## Story bible (ids)")]
    for words in ("Partner presence", "Cascade", "keeps framing `Insert`", "listener_side is one of screen-left, "
                  "screen-right", "OFF_FRAME", "SCREEN AXIS"):
        assert words in rules, words
    start = on.index("\n\n" + pd.NEIGHBOUR_HEAD)
    end = on.index("\n\n## ", start + 2) if "\n\n## " in on[start + 2:] else len(on)
    table = on[start:end]
    rows = [r for r in table.split("\n") if r.startswith("| ") and not r.startswith("| cut")]
    beats_in = [r.split(" | ")[2] for r in rows]
    # B004 (finding) -> cuts B003..B006; B007 (named in a rejected line) -> B005..B007; B002 is another scene
    assert beats_in == ["B003", "B004*", "B005", "B006", "B007*"], beats_in
    assert "medium single" in next(r for r in rows if " B005 " in r)
    assert "Scene chunk_01::S1:" in table and "chunk_01::S2" not in table
    plain = on[:head] + on[on.index("## Story bible (ids)"):start] + on[end:]
    assert plain == off   # the two blocks are the only change


def test_director_task_without_a_focus_beat_has_no_neighbour_table(tmp_path):
    P, _, _ = _finished(tmp_path)
    bp = P / "story_bible.json"
    bible = _load(P, "story_bible.json")
    bible.setdefault("world_rules", {})[FLAG] = True
    bp.write_text(json.dumps(bible), encoding="utf-8")
    on = _director_task(P, [])
    assert pd.GATE_UP_FRONT_HEAD in on and pd.NEIGHBOUR_HEAD not in on


def _photo_insert(flag):
    """r5u2 B009: Bryce's phone screen shows a photo of Andre. The director pass marks the compiled insert shot
    `lead_face_required: false` (in memory, never in beats.json), so the compiler leaves Andre's face traits out."""
    look = "lean old farmer, grey hair, sun-browned skin, blue work shirt"
    stripped = ScreenplayCompiler.strip_face_traits(look)
    bible = _tpr._bible_mini()
    bible["characters"][0]["look_verbatim"] = look
    if flag:
        bible["world_rules"] = {FLAG: True}
    beat = _tpr._beat_mini("B09", framing="Insert", action_summary="Bryce's phone screen shows a photo of Andre.")
    shot = {"shot_id": "S009", "beat_id": "B09", "location": "LOC_1", "primary_character_id": "CHAR_A",
            "framing": "Insert", "lead_face_required": False, "compiled_prompt": f"a phone screen. {stripped}.",
            "generability": {"level": "GREEN"}}
    return [beat, _tpr._beat_mini("B10")], bible, shot, stripped


def test_look_drift_judges_an_object_insert_as_compiled_with_the_flag_on():
    beats, bible, shot, stripped = _photo_insert(flag=True)
    drift = lambda shots: [(f["beat_id"], f["severity"]) for f in rv.code_checks(beats, bible, {"shots": shots})
                           if f["class"] == "LOOK_TOKEN_DRIFT"]
    assert drift([shot]) == []   # face-free as compiled, the rest of the look is there: no finding
    # a live single of the same beat still needs the whole look, and an insert that lost the rest of it still drifts
    assert drift([dict(shot, framing="Close-up", lead_face_required=True)]) == [("B09", "HARD")]
    assert drift([dict(shot, compiled_prompt="a phone screen.")]) == [("B09", "HARD")]
    assert stripped in shot["compiled_prompt"]


def test_look_drift_on_an_object_insert_is_unchanged_with_the_flag_off():
    beats, bible, shot, _ = _photo_insert(flag=False)
    found = [f for f in rv.code_checks(beats, bible, {"shots": [shot]}) if f["class"] == "LOOK_TOKEN_DRIFT"]
    assert [(f["beat_id"], f["severity"]) for f in found] == [("B09", "HARD")]   # the beat is unmarked, as before


def _kf_bible():
    return {"characters": [{"id": "CHAR_ANDRE", "name": "Andre Quinn", "look_verbatim": "Andre look",
                            "anchor_image": "CHAR_ANDRE.png"},
                           {"id": "CHAR_BRYCE", "name": "Bryce Holden", "look_verbatim": "Bryce look",
                            "anchor_image": "CHAR_BRYCE.png"}],
            "locations": [{"id": "LOC_PORCH", "name": "Porch", "look_verbatim": "a porch"}],
            "props_ledger": [{"id": "PROP_PHONE", "name": "phone", "keywords": ["phone"], "state_tracking": {}}]}


def _kf_beat(bid, framing, **kw):
    b = {"beat_id": bid, "shot_id": "S" + bid[1:], "chapter_id": "CH01", "location": "LOC_PORCH",
         "characters_present": ["CHAR_ANDRE", "CHAR_BRYCE"], "framing": framing, "camera_angle": "eye level",
         "action_summary": "Andre looks at Bryce.", "opening_state": "Both standing on the porch."}
    b.update(kw)
    return b


def test_defect8_an_insert_never_takes_a_character_keyframe():
    """Defect 8 (r5u1/r5u2 preprod manifest: the B009 phone insert showed `first_frame_path: CHAR_ANDRE.png`). The
    still stage keys a keyframe by location, framing, cast, context and props, and an insert key also carries its own
    `insNNN` index, so an insert never binds a Close-up's (or another insert's) still. The CHAR png is the anchor
    fallback every shot shows before stills exist; preflight's keyframe gate rejects it once stills are indexed."""
    beats = [_kf_beat("B08", "Close-up", characters_present=["CHAR_ANDRE"]),
             _kf_beat("B09", "Insert", action_summary="Bryce's phone screen shows a photo of Andre."),
             _kf_beat("B10", "Insert", action_summary="Bryce's phone screen shows a photo of Andre.")]
    shots = ScreenplayCompiler.compile_shots(bible=_kf_bible(), beats=beats, strict_bible=False)["shots"]
    keys = [s["keyframe_key"] for s in shots]
    assert len(set(keys)) == 3, keys
    assert all("__ins" in k for k in keys[1:]) and "__ins" not in keys[0]
    kmap = {keys[0]: "assets/keyframes/closeup.png", keys[2]: "assets/keyframes/b10_insert.png"}
    bound = ScreenplayCompiler.compile_shots(bible=_kf_bible(), beats=beats, strict_bible=False,
                                             keyframes_map=kmap)["shots"]
    ff = [str(s.get("first_frame_path") or "") for s in bound]
    assert ff[0].endswith("closeup.png") and ff[2].endswith("b10_insert.png")
    assert not ff[1].endswith(("closeup.png", "b10_insert.png")), ff[1]   # no still of its own: never a neighbour's


def test_defect8_preflight_rejects_an_insert_bound_to_a_character_anchor(tmp_path):
    anchors = tmp_path / "assets" / "anchors"
    anchors.mkdir(parents=True)
    (anchors / "CHAR_ANDRE.png").write_bytes(b"png")
    kdir = tmp_path / "assets" / "keyframes"
    kdir.mkdir(parents=True)
    (kdir / "keyframes_index.json").write_text("{}", encoding="utf-8")
    (kdir / "ins.png").write_bytes(b"png")
    manifest = {"shots": [{"shot_id": "S009", "framing": "Insert", "first_frame_path": str(anchors / "CHAR_ANDRE.png")},
                          {"shot_id": "S010", "framing": "Insert", "first_frame_path": str(kdir / "ins.png")}]}
    status, errors = _cli._keyframe_gate_errors(tmp_path, manifest)
    assert status == "FAIL" and [(e["shot_id"], e["error"].split(":")[0]) for e in errors] == [
        ("S009", "FIRST_FRAME_IS_ANCHOR")]
