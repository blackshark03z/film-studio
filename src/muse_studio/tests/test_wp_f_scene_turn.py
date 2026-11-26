"""WP-F: scene turn (`world_rules.scene_turn_v1`, default OFF). Offline: no provider, no browser, no project files."""

import copy
import json
import random

import pytest

from muse_studio.core import director_wiring as dw
from muse_studio.core.director_pass import (
    CLOSE,
    DirectorPassConfig,
    run_director_pass,
    scene_turns,
    size_class,
    tightness,
)

_RANK = {"EWS": 0, "WS": 1, "MWS": 2, "TWO": 3, "OTS": 3, "INSERT": 3, "MS": 4, "UNKNOWN": 4, "MCU": 5, "CU": 6, "ECU": 7}


def _bible(**world):
    return {
        "world_rules": dict(world),
        "characters": [
            {"id": "CHAR_ANNA", "name": "Captain Anna Reyes"},
            {"id": "CHAR_IVAN", "name": "Officer Ivan Petrov"},
        ],
        "locations": [{"id": "LOC_OFFICE", "name": "Office", "look_verbatim": "A small office. Blinds."}],
        "props_ledger": [],
    }


def _beat(i, action, *, framing="Medium Shot", chars=("CHAR_ANNA",), speaker=None, line=None, scene="SC01", **extra):
    b = {
        "beat_id": f"B{i}", "shot_id": f"S{i}", "order": i, "chapter_id": "CH01", "scene_id": scene,
        "location": "LOC_OFFICE", "characters_present": list(chars), "speaker": speaker, "dialogue": line,
        "framing": framing, "lens_mm": 50, "action_summary": action, "source_start_s": float(i),
        "source_end_s": float(i) + 1,
    }
    b.update(extra)
    return b


def _scene(turn_at=None):
    """Eight beats, one scene: a keyword peak at B2 (close-up), plain close-ups at B4, an ordinary medium at B6."""
    framings = ["Wide Shot", "Close-up", "Medium Shot", "Close-up", "Medium Shot", "Medium Shot", "Medium Shot",
                "Medium Shot"]
    actions = ["Anna enters the office.", "Anna freezes; tears well up, breath held.", "Anna crosses to the desk.",
               "Anna reads the first page.", "Anna turns the page.", "Anna reads the last page.",
               "Anna sets the folder down.", "Anna leaves the desk."]
    beats = [_beat(i + 1, a, framing=f) for i, (a, f) in enumerate(zip(actions, framings))]
    if turn_at:
        beats[turn_at - 1]["scene_turn"] = True
    return beats


def _by_id(report):
    return {b["beat_id"]: b for b in report["beats"]}


def _cu_groups(beats):
    groups, cur = [], 0
    for b in beats:
        if size_class(b["framing"]) in CLOSE:
            cur += 1
        elif cur:
            groups.append(cur)
            cur = 0
    return groups + ([cur] if cur else [])


# ------------------------------------------------------------------------------------------------ turn selection


def test_authored_turn_wins_over_the_keyword_peak():
    beats = _scene(turn_at=6)
    t = scene_turns(beats)["SC01"]
    assert (t["beat_id"], t["source"]) == ("B6", "authored")
    t2 = scene_turns(_scene())["SC01"]
    assert (t2["beat_id"], t2["source"]) == ("B2", "peak")


def test_every_scene_has_a_turn_the_highest_peak_score_even_when_it_is_small():
    beats = [_beat(i, f"Anna reads page {i}.", speaker="Captain Anna Reyes",
                   line="This page is long and she reads it slowly aloud.") for i in range(1, 5)]
    assert scene_turns(beats)["SC01"]["beat_id"] == "B4"        # only the last-beat point
    one = scene_turns([_beat(1, "Anna looks up.", scene_turn=True)])["SC01"]
    assert (one["beat_id"], one["source"]) == ("B1", "authored")


# ------------------------------------------------------------------------------------------------ flag off


def test_flag_off_is_byte_identical_whatever_the_flag_spelling():
    base = run_director_pass(_scene(turn_at=6), _bible())
    for world in ({"scene_turn_v1": False}, {"scene_turn_v1": "true"}, {"scene_turn_v1": 1}, {"other": True}):
        rep = run_director_pass(_scene(turn_at=6), _bible(**world))
        assert json.dumps(rep, sort_keys=True) == json.dumps(base, sort_keys=True)
    assert "scene_turns" not in base
    assert not any("scene_turn" in (b.get("director_pass") or {}) for b in base["beats"])


# ------------------------------------------------------------------------------------------------ framing


def test_close_up_lands_on_the_authored_turn_not_the_keyword_peak():
    off = _by_id(run_director_pass(_scene(turn_at=6), _bible()))
    assert size_class(off["B2"]["framing"]) == "CU" and size_class(off["B6"]["framing"]) == "MS"
    rep = run_director_pass(_scene(turn_at=6), _bible(scene_turn_v1=True))
    on = _by_id(rep)
    assert size_class(on["B6"]["framing"]) == "CU", "the closest size of the scene lands on the turn"
    assert on["B6"]["lens_mm"] == 85
    assert size_class(on["B2"]["framing"]) != "CU", "the keyword peak gives its close-up to the authored turn"
    assert _cu_groups(on[k] for k in ["B1", "B2", "B3", "B4", "B5", "B6", "B7", "B8"]) == [1]
    assert rep["scene_turns"] == [{"scene": "SC01", "beat_id": "B6", "source": "authored"}]


def test_default_turn_is_the_peak_and_keeps_its_close_up():
    rep = run_director_pass(_scene(), _bible(scene_turn_v1=True))
    on = _by_id(rep)
    assert size_class(on["B2"]["framing"]) == "CU"
    assert size_class(on["B4"]["framing"]) != "CU", "one climax close-up run per scene"
    assert rep["scene_turns"][0]["source"] == "peak"


def test_one_climax_cu_run_per_scene_and_never_tighter_than_the_source_except_the_turn():
    src = _scene(turn_at=7)
    src[2]["framing"] = "Close-up"           # three scattered close-ups + the turn
    rep = run_director_pass(copy.deepcopy(src), _bible(scene_turn_v1=True), DirectorPassConfig(max_fill_ratio=1.0))
    out = [b for b in rep["beats"] if not (b.get("director_pass") or {}).get("inserted")]
    assert len(_cu_groups(out)) <= 1
    before = {b["beat_id"]: _RANK[size_class(b["framing"])] for b in src}
    for b in out:
        if b["beat_id"] != "B7":
            assert _RANK[size_class(b["framing"])] <= before[b["beat_id"]], b["beat_id"]
    assert size_class(next(b for b in out if b["beat_id"] == "B7")["framing"]) == "CU"


def test_the_turn_is_not_tightened_when_frozen_staged_or_a_two_shot():
    for tweak in ({"staging": {"x": 1}}, {"characters_present": ["CHAR_ANNA", "CHAR_IVAN"]}):
        beats = _scene(turn_at=6)
        beats[5].update(tweak)
        on = _by_id(run_director_pass(beats, _bible(scene_turn_v1=True)))
        assert on["B6"]["framing"] == "Medium Shot", tweak
    cfg = DirectorPassConfig(frozen_beat_ids=frozenset({"B6"}))
    on = _by_id(run_director_pass(_scene(turn_at=6), _bible(scene_turn_v1=True), cfg))
    assert on["B6"]["framing"] == "Medium Shot"


def test_the_turn_never_cuts_to_the_same_size_of_the_same_person():
    for spelling in ("Close-up", "Close Up"):
        beats = _scene(turn_at=6)
        beats[4]["framing"] = beats[6]["framing"] = spelling   # neighbours of B6: same person, same angle
        on = _by_id(run_director_pass(copy.deepcopy(beats), _bible(scene_turn_v1=True)))
        assert size_class(on["B6"]["framing"]) == "CU", "the neighbours give the close-up to the turn"
        assert size_class(on["B5"]["framing"]) != "CU" and size_class(on["B7"]["framing"]) != "CU"
        cfg = DirectorPassConfig(frozen_beat_ids=frozenset({"B5"}))   # an approved neighbour cannot give it up
        on = _by_id(run_director_pass(copy.deepcopy(beats), _bible(scene_turn_v1=True), cfg))
        assert on["B6"]["framing"] == "Medium Shot" and on["B5"]["framing"] == spelling


def test_an_approved_close_up_elsewhere_stays_the_only_climax():
    cfg = DirectorPassConfig(frozen_beat_ids=frozenset({"B2"}))
    on = _by_id(run_director_pass(_scene(turn_at=6), _bible(scene_turn_v1=True), cfg))
    assert on["B6"]["framing"] == "Medium Shot" and on["B2"]["framing"] == "Close-up"


def test_the_turn_takes_an_extreme_close_up_and_short_scenes_are_framed_too():
    beats = _scene(turn_at=6)
    beats[1]["framing"] = "Extreme Close-up"
    on = _by_id(run_director_pass(beats, _bible(scene_turn_v1=True)))
    assert (size_class(on["B6"]["framing"]), on["B6"]["lens_mm"]) == ("ECU", 100)
    short = _scene()[:3]
    short[0]["framing"], short[1]["scene_turn"], short[1]["framing"] = "Close-up", True, "Medium Shot"
    on = _by_id(run_director_pass(short, _bible(scene_turn_v1=True)))
    assert size_class(on["B2"]["framing"]) == "CU" and size_class(on["B1"]["framing"]) != "CU"


def test_a_long_close_up_run_is_trimmed_at_an_end_and_a_rerun_changes_nothing():
    beats = [_beat(i, f"Anna reads page {i}.", framing="Close-up" if 4 <= i <= 6 else "Medium Wide Shot")
             for i in range(1, 13)]
    beats[4]["scene_turn"] = True
    on = _bible(scene_turn_v1=True)
    first = run_director_pass(beats, on)
    src = [b for b in first["beats"] if not (b.get("director_pass") or {}).get("inserted")]
    assert size_class(_by_id(first)["B5"]["framing"]) == "CU" and _cu_groups(src) == [2]
    again = run_director_pass(copy.deepcopy(first["beats"]), on)
    assert [b["framing"] for b in again["beats"]] == [b["framing"] for b in first["beats"]]


@pytest.mark.parametrize("seed", range(8))
def test_random_scenes_are_idempotent_and_keep_the_rules(seed):
    rnd = random.Random(seed)
    sizes = ["Wide Shot", "Medium Shot", "Medium Close-up", "Close-up", "Extreme Close-up", "Medium Two-Shot"]
    on = _bible(scene_turn_v1=True)
    for _ in range(60):
        beats = []
        for i in range(1, rnd.randint(2, 14)):
            who = rnd.choice([("CHAR_ANNA",), ("CHAR_ANNA",), ("CHAR_IVAN",), ("CHAR_ANNA", "CHAR_IVAN")])
            talk = ({"speaker": "Captain Anna Reyes", "line": "Resign.", "addressee": "CHAR_IVAN"}
                    if rnd.random() < 0.3 else {})
            beats.append(_beat(i, rnd.choice(["Anna reads.", "Anna freezes; tears well up.", "Ivan nods."]),
                               framing=rnd.choice(sizes), chars=who, scene=rnd.choice(["SC01", "SC01", "SC02"]),
                               **talk))
        frozen = frozenset(b["beat_id"] for b in beats if rnd.random() < 0.15)
        cfg = DirectorPassConfig(frozen_beat_ids=frozen, max_fill_ratio=rnd.choice([0.25, 1.0]))
        first = run_director_pass(copy.deepcopy(beats), on, cfg)
        again = run_director_pass(copy.deepcopy(first["beats"]), on, cfg)
        key = lambda r: [(b["beat_id"], b["framing"]) for b in r["beats"]]
        assert key(again) == key(first), (seed, beats, sorted(frozen))
        turns = {t["beat_id"] for t in first["scene_turns"]}
        before = {b["beat_id"]: b["framing"] for b in beats}
        for b in first["beats"]:
            bid = b["beat_id"]
            if bid in frozen and bid in before:
                assert b["framing"] == before[bid]
            elif bid in before and bid not in turns:
                assert tightness(b["framing"]) <= tightness(before[bid]), (seed, bid)


def test_nothing_closer_than_the_scene_uses_is_invented():
    plain = _scene(turn_at=6)
    for b in plain:
        b["framing"] = "Medium Shot"
    on2 = _by_id(run_director_pass(plain, _bible(scene_turn_v1=True)))
    assert on2["B6"]["framing"] == "Medium Shot", "nothing closer than the scene's own closest is invented"


def test_a_listener_shot_before_the_turn_line_does_not_replace_the_reaction():
    beats = _talk()
    for i in (3, 4):   # B4, B5: Anna talks; B6 is her third line in a row (monologue listener goes before it)
        beats[i]["speaker"], beats[i]["dialogue"] = "Captain Anna Reyes", "I read all of it twice last night."
        beats[i]["addressee"] = "CHAR_IVAN"
    rep = run_director_pass(beats, _bible(scene_turn_v1=True), DirectorPassConfig(max_fill_ratio=1.0))
    ids = [b["beat_id"] for b in rep["beats"]]
    assert ids[ids.index("B6") - 1] == "B6__dp_listener1" and ids[ids.index("B6") + 1] == "B6__dp_turn_listener1"


def test_a_listener_from_the_previous_scene_is_not_in_this_one():
    beats = _talk()
    for b in beats[2:]:
        b["scene_id"] = "SC02"     # same place; Ivan is only seen in SC01
    rep = run_director_pass(beats, _bible(scene_turn_v1=True))
    assert not [a for a in rep["added"] if a["class"] == "listener" and a["anchor_beat_id"] not in ("B1", "B2")]


def test_an_approved_fill_takes_its_rebuilt_position():
    on = _bible(scene_turn_v1=True)
    old = {"beat_id": "B6__dp_turn_listener1", "shot_id": "S6__dp_turn_listener1", "order": 2,
           "characters_present": ["CHAR_IVAN"], "framing": "Medium Shot",
           "director_pass": {"inserted": True, "class": "listener", "anchor_beat_id": "B6"}}
    rep = dw.direct(on, _talk(), {"B6__dp_turn_listener1": "still"}, [old])
    assert [b["order"] for b in rep["beats"]] == list(range(1, len(rep["beats"]) + 1))


# ------------------------------------------------------------------------------------------------ reaction fill


def _talk(turn_line=6, addressee="CHAR_IVAN", framing="Medium Shot"):
    beats = [
        _beat(1, "Anna and Ivan face each other across the desk.", framing="Wide Shot", chars=("CHAR_ANNA", "CHAR_IVAN")),
        _beat(2, "Ivan folds his arms.", chars=("CHAR_IVAN",), speaker="Officer Ivan Petrov", line="You are late.",
              addressee="CHAR_ANNA"),
        _beat(3, "Anna sets the folder down.", chars=("CHAR_ANNA",)),
        _beat(4, "Anna turns the page.", chars=("CHAR_ANNA",)),
        _beat(5, "Anna looks up.", chars=("CHAR_ANNA",)),
        _beat(6, "Anna, jaw tightens, no sound for a beat.", chars=("CHAR_ANNA",), speaker="Captain Anna Reyes",
              line="Resign.", addressee=addressee, framing=framing),
        _beat(7, "Anna reaches for the phone.", chars=("CHAR_ANNA",)),
        _beat(8, "Ivan walks out.", chars=("CHAR_IVAN",)),
    ]
    beats[turn_line - 1]["scene_turn"] = True
    return beats


def test_turn_line_spoken_to_someone_gets_the_listener_reaction_right_after_it():
    rep = run_director_pass(_talk(), _bible(scene_turn_v1=True))
    fills = [a for a in rep["added"] if a["class"] == "listener"]
    assert len(fills) == 1 and fills[0]["anchor_beat_id"] == "B6"
    ids = [b["beat_id"] for b in rep["beats"]]
    assert ids.index(fills[0]["beat_id"]) == ids.index("B6") + 1
    fill = _by_id(rep)[fills[0]["beat_id"]]
    assert fill["characters_present"] == ["CHAR_IVAN"] and not fill.get("dialogue")
    assert fill["director_pass"]["scene_turn"] is True and fill["director_pass"]["story_event"] is False
    off = run_director_pass(_talk(), _bible())
    assert not [a for a in off["added"] if a["class"] == "listener"]


def test_no_reaction_when_it_is_on_screen_or_the_line_goes_nowhere():
    on = _bible(scene_turn_v1=True)
    two = _talk(framing="Medium Two-Shot")
    two[5]["characters_present"] = ["CHAR_ANNA", "CHAR_IVAN"]
    assert not [a for a in run_director_pass(two, on)["added"] if a["class"] == "listener"]
    nxt = _talk()
    nxt[6]["characters_present"] = ["CHAR_IVAN"]      # B7 already is the listener alone
    assert not [a for a in run_director_pass(nxt, on)["added"] if a["class"] == "listener"]
    nobody = _talk(addressee="")
    nobody[0]["characters_present"] = ["CHAR_ANNA"]    # Ivan is never in this scene before the line
    nobody[1]["characters_present"] = ["CHAR_ANNA"]
    nobody[1]["speaker"], nobody[1]["dialogue"] = None, None
    nobody[5]["characters_present"] = ["CHAR_ANNA"]
    assert not [a for a in run_director_pass(nobody, on)["added"] if a["class"] == "listener"]


def test_reaction_fill_is_stable_idempotent_and_never_renumbers_other_fills():
    on = _bible(scene_turn_v1=True)
    first = run_director_pass(_talk(), on)
    again = run_director_pass(copy.deepcopy(first["beats"]), on)      # a rerun on its own output
    assert [b["beat_id"] for b in again["beats"]] == [b["beat_id"] for b in first["beats"]]
    assert json.dumps(again["beats"], sort_keys=True) == json.dumps(first["beats"], sort_keys=True)
    longer = _talk() + [_beat(9, "Ivan closes the door.", chars=("CHAR_IVAN",))]
    ids = {a["beat_id"] for a in run_director_pass(longer, on)["added"]}
    assert {a["beat_id"] for a in first["added"]} <= ids


def test_a_frozen_fill_has_first_claim_on_the_cap_and_the_cap_stays_hard():
    on = _bible(scene_turn_v1=True)
    beats = _talk()[:6]
    beats[0]["framing"] = "Medium Shot"          # now an establishing fill competes for the single slot
    free = run_director_pass(copy.deepcopy(beats), on)
    assert [a["class"] for a in free["added"]] == ["establish"]
    fid = "B6__dp_turn_listener1"
    kept = run_director_pass(copy.deepcopy(beats), on, DirectorPassConfig(frozen_beat_ids=frozenset({fid})))
    assert [a["beat_id"] for a in kept["added"]] == [fid]
    none = run_director_pass(copy.deepcopy(beats), on,
                             DirectorPassConfig(max_fill_ratio=0.0, frozen_beat_ids=frozenset({fid})))
    assert none["added"] == []


def test_a_rebuild_that_cannot_hold_the_approved_fills_under_the_cap_is_refused():
    on = _bible(scene_turn_v1=True)
    old = [{"beat_id": bid, "shot_id": bid, "characters_present": ["CHAR_IVAN"], "framing": "Medium Shot",
            "director_pass": {"inserted": True, "class": "listener", "anchor_beat_id": "B6"}}
           for bid in ("B6__dp_listener1", "B6__dp_turn_listener1")]
    beats = _talk()[:7]
    for i in (3, 4):
        beats[i]["speaker"], beats[i]["dialogue"] = "Captain Anna Reyes", "I read all of it twice last night."
        beats[i]["addressee"] = "CHAR_IVAN"
    with pytest.raises(dw.DirectorPassError):      # two approved fills, room for one in seven beats
        dw.direct(on, beats, {o["beat_id"]: "still" for o in old}, old)


def test_an_approved_reaction_stays_after_its_line_when_a_monologue_listener_appears():
    on = _bible(scene_turn_v1=True)
    first = run_director_pass(_talk(), on)
    old = [b for b in first["beats"] if b["beat_id"] == "B6__dp_turn_listener1"]
    assert old
    beats = _talk() + [_beat(i, "Anna waits.") for i in range(9, 17)]   # room under the cap for both
    for i in (3, 4):
        beats[i]["speaker"], beats[i]["dialogue"] = "Captain Anna Reyes", "I read all of it twice last night."
        beats[i]["addressee"] = "CHAR_IVAN"
    rep = dw.direct(on, beats, {"B6__dp_turn_listener1": "still"}, old)
    ids = [b["beat_id"] for b in rep["beats"]]
    assert ids[ids.index("B6") + 1] == "B6__dp_turn_listener1" and ids[ids.index("B6") - 1] == "B6__dp_listener1"



def test_an_approved_legacy_reaction_id_that_would_move_before_its_line_is_refused():
    # fills approved before the turn_listener ids existed: `B6__dp_listener1` was the post-line reaction
    on = _bible(scene_turn_v1=True)
    first = run_director_pass(_talk(), on)
    [old] = [copy.deepcopy(b) for b in first["beats"] if b["beat_id"] == "B6__dp_turn_listener1"]
    old["beat_id"], old["shot_id"] = "B6__dp_listener1", "S6__dp_listener1"
    beats = _talk() + [_beat(i, "Anna waits.") for i in range(9, 17)]
    for i in (3, 4):
        beats[i]["speaker"], beats[i]["dialogue"] = "Captain Anna Reyes", "I read all of it twice last night."
        beats[i]["addressee"] = "CHAR_IVAN"
    ids = [b["beat_id"] for b in run_director_pass(copy.deepcopy(beats), on)["beats"]]
    assert ids.index("B6__dp_listener1") < ids.index("B6")   # the rebuild now uses the id before the line
    with pytest.raises(dw.DirectorPassError, match="other side"):
        dw.direct(on, beats, {"B6__dp_listener1": "still"}, [b for b in first["beats"] if b["beat_id"] != "B6__dp_turn_listener1"] + [old])

def test_an_approved_close_up_beats_an_editable_turn_for_the_climax():
    beats = _scene(turn_at=6)
    beats[3]["framing"] = "Medium Shot"
    beats[5]["framing"] = "Close-up"
    rep = run_director_pass(beats, _bible(scene_turn_v1=True), DirectorPassConfig(frozen_beat_ids=frozenset({"B2"})))
    out = _by_id(rep)
    assert size_class(out["B2"]["framing"]) == "CU" and size_class(out["B6"]["framing"]) not in CLOSE


def test_the_neighbour_is_loosened_against_the_size_the_turn_will_have():
    beats = _scene(turn_at=6)
    for b in beats:
        b["framing"] = "Medium Shot"
    beats[3]["framing"], beats[4]["framing"] = "Medium Wide Shot", "Close-up"
    out = _by_id(run_director_pass(beats, _bible(scene_turn_v1=True)))
    assert [out[k]["framing"] for k in ("B4", "B5", "B6")] == ["Medium Wide Shot", "Medium Shot", "Close-up"]


def _reply_after_the_turn():
    beats = _talk(framing="Close-up")
    beats[6] = _beat(7, "Ivan stares.", framing="Close-up", chars=("CHAR_IVAN",), speaker="Officer Ivan Petrov",
                     line="No.", addressee="CHAR_ANNA")
    beats[7]["characters_present"] = ["CHAR_ANNA"]
    return beats


def test_the_reaction_does_not_split_the_climax_in_two():
    rep = run_director_pass(_reply_after_the_turn(), _bible(scene_turn_v1=True))
    ids = [b["beat_id"] for b in rep["beats"]]
    assert ids[ids.index("B6") + 1] == "B6__dp_turn_listener1" and _cu_groups(rep["beats"]) == [1]
    again = run_director_pass(copy.deepcopy(rep["beats"]), _bible(scene_turn_v1=True))
    assert [(b["beat_id"], b["framing"]) for b in again["beats"]] == [(b["beat_id"], b["framing"]) for b in rep["beats"]]


def test_the_reaction_takes_the_close_size_when_the_next_close_up_is_approved():
    cfg = DirectorPassConfig(frozen_beat_ids=frozenset({"B7"}))
    rep = run_director_pass(_reply_after_the_turn(), _bible(scene_turn_v1=True), cfg)
    assert _by_id(rep)["B6__dp_turn_listener1"]["framing"] == "Close-up" and _cu_groups(rep["beats"]) == [3]


def test_an_addressee_standing_off_screen_in_the_room_still_reacts():
    rep = run_director_pass(_talk(addressee="Ivan off-screen right"), _bible(scene_turn_v1=True))
    assert [a["beat_id"] for a in rep["added"] if a["class"] == "listener"] == ["B6__dp_turn_listener1"]
    phone = run_director_pass(_talk(addressee="Ivan on the phone"), _bible(scene_turn_v1=True))
    assert not [a for a in phone["added"] if a["class"] == "listener"]


# ------------------------------------------------------------------------------------------------ resume hash


def test_inputs_sha256_changes_only_when_the_flag_is_on():
    base = dw.inputs_sha256(_bible())
    assert dw.inputs_sha256(_bible(scene_turn_v1=False)) == base
    assert dw.inputs_sha256(_bible(scene_turn_v1="true")) == base
    assert dw.inputs_sha256(_bible(scene_turn_v1=True)) != base
    # an unrelated bible field never moves the hash, flag or not
    b = _bible(scene_turn_v1=True)
    b["treatment"] = {"x": 1}
    assert dw.inputs_sha256(b) == dw.inputs_sha256(_bible(scene_turn_v1=True))
