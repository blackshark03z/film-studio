"""WP G7b (``world_rules.gap_g7b_v1``): director-pass insert validator (L86 arrival vs the opening state, L89 silent
listener insert) plus regression tests for the four NEXT-9 Mediums that were closed before this WP (9923c348).

Items 1-4 (NEXT-9 a-d) needed no new code: each test below reproduces the Codex scenario through the real stages and
passes on this base (it fails on the parent of 9923c348, see docs/production/WP_G7B_DESIGN.md). Items 5 (L86) and L89
are flag-gated; flag OFF is byte-identical to the base (``GOLDEN_OFF`` was taken against the unchanged source)."""
from __future__ import annotations

import copy
import hashlib
import json

import pytest

from muse_studio.core import blocking as B
from muse_studio.core import director_pass as DP
from muse_studio.core import scene_row_review as SR
from muse_studio.core import take_chaining as tc
from muse_studio.core.screenplay_compiler import ScreenplayCompiler
from studio_face import scene_boundary as sb

ANNA, IVAN = "CHAR_ANNA", "CHAR_IVAN"
FLAG = "gap_g7b_v1"
GOLDEN_OFF = "1fa38066f8093455a395a3bc135ca739da504b8086bd85bb868010621a4d480b"


def _bible(**rules):
    return {
        "characters": [
            {"id": ANNA, "name": "Anna", "look_verbatim": "Anna wears a navy uniform.", "axis_gaze": "looking screen-left"},
            {"id": IVAN, "name": "Ivan", "look_verbatim": "Ivan wears a gray jacket.", "axis_gaze": "looking screen-right"},
        ],
        "locations": [
            {"id": "LOC_OFFICE", "name": "Office", "look_verbatim": "A small office with a walnut desk."},
            {"id": "LOC_HALL", "name": "Hallway", "look_verbatim": "A long empty corridor."},
        ],
        "props_ledger": [],
        "world_rules": dict(rules),
    }


def _beat(i, action="Anna works.", *, loc="LOC_OFFICE", scene=None, chars=(ANNA,), framing="Wide Shot", **extra):
    b = {
        "beat_id": f"B{i}", "shot_id": f"S{i}", "order": i, "chapter_id": "CH01", "location": loc,
        "characters_present": list(chars), "speaker": None, "dialogue": None, "framing": framing, "lens_mm": 50,
        "action_summary": action, "source_start_s": float(i), "source_end_s": float(i) + 1,
    }
    if scene:
        b["scene_id"] = scene
    b.update(extra)
    return b


def _compile(bible, beats, **kw):
    return ScreenplayCompiler.compile_shots(bible, beats, strict_bible=False, **kw)["shots"]


# =====================================================================================================================
# NEXT-9 a: a reaction cutaway keeps the reused scene's authored blocking (ALREADY_FIXED by 9923c348)
# =====================================================================================================================
def test_next9a_reaction_cutaway_through_compile_shots_keeps_the_reused_scenes_blocking():
    bible = _bible(scene_boundary_v1=True, blocking_v1=True)
    bible["scene_blocking"] = {"S": {"present": [ANNA, IVAN], "marks": {ANNA: {"side": "left", "depth": "back"}}}}
    line = "Hello there Ivan, how are you today?"
    beats = [_beat(1, scene="S"), _beat(2, scene="X"), _beat(3, scene="X"), _beat(4, scene="X"),
             _beat(5, "Anna talks to Ivan.", scene="S", chars=(ANNA, IVAN), continuity={"time_jump": True},
                   speaker=ANNA, dialogue=line,
                   staging={"kind": "reaction", "purpose": "Ivan takes the line in", "source_field": "dialogue",
                            "source_excerpt": line, "character_id": IVAN})]
    directed = DP.run_director_pass(beats, bible, DP.DirectorPassConfig(fill_gaps=False))["beats"]
    assert directed[-1]["scene_id"] == "S~2" and directed[-1]["authored_scene_id"] == "S"
    shots = _compile(bible, directed, cinematic_cutaways=True)
    cutaway = [s for s in shots if "__st_" in s["shot_id"]]
    assert len(cutaway) == 1 and cutaway[0]["scene_id"] == "S~2" and "authored_scene_id" not in cutaway[0]
    reused = [s for s in shots if s["scene_id"] == "S~2"]
    assert len(reused) == 2
    for shot in reused:   # the scene start and the cutaway both keep Ivan and Anna's authored left/back mark
        assert set(shot["blocking"]["present"]) == {ANNA, IVAN}
        assert shot["blocking"]["marks"][ANNA] == {"side": "left", "depth": "back"}


# =====================================================================================================================
# NEXT-9 b: a chain_step fill stays with its time-jump anchor (ALREADY_FIXED)
# =====================================================================================================================
def test_next9b_chain_step_fill_stays_attached_to_its_time_jump_anchor():
    bible = _bible(scene_boundary_v1=True, blocking_v1=True, take_chaining_v1=True)
    beats = [_beat(1, scene="S"),
             _beat(2, "Anna had dropped the book.", scene="S", continuity={"time_jump": True})]
    out = DP.run_director_pass(beats, bible, DP.DirectorPassConfig(adjust_framing=False, max_fill_ratio=1))["beats"]
    anchor = next(i for i, b in enumerate(out) if b["beat_id"] == "B2")
    assert out[anchor - 1]["director_pass"]["class"] == "chain_step"
    assert out[anchor - 1]["scene_id"] == out[anchor]["scene_id"]   # not S~2 / S~2~2
    shots = _compile(bible, out)
    assert [key for key, _ in SR.scene_rows({"shots": shots}, bible)] == ["S", "S~2"]
    plan = tc.chain_plan(shots, tc.continuity_states(bible, out, shots))
    assert plan[shots[anchor]["shot_id"]]["reason"] != "scene break"


# =====================================================================================================================
# NEXT-9 c: automatic location overlays do not split an intercut (ALREADY_FIXED; screenplay_compiler.py + scene_boundary.py)
# =====================================================================================================================
def test_next9c_auto_location_overlays_keep_an_intercut_in_one_row():
    bible = _bible(scene_boundary_v1=True, blocking_v1=True)
    beats = [_beat(1, scene="S"), _beat(2, scene="S", loc="LOC_HALL", transition_in="intercut"),
             _beat(3, scene="S", transition_in="intercut")]
    shots = _compile(bible, beats)
    assert [s["scene_card_overlay"] for s in shots] == ["OFFICE", "HALLWAY", "OFFICE"]   # the cards are still drawn
    assert sb.scene_ids(shots) == ["S", "S", "S"]
    assert [(k, len(rows)) for k, rows in SR.scene_rows({"shots": shots}, bible)] == [("S", 3)]


# =====================================================================================================================
# NEXT-9 d: a scene id with a numeric suffix never inherits another scene's blocking (ALREADY_FIXED)
# =====================================================================================================================
@pytest.mark.parametrize("first,second", [("S", "S~2"), ("SC1", "SC12"), ("SC1", "SC1~2"), ("SC1", "SC1~"), ("S1", "S~1")])
@pytest.mark.parametrize("directed", [False, True])
def test_next9d_scene_id_with_a_numeric_suffix_is_an_exact_key(first, second, directed):
    bible = _bible(scene_boundary_v1=True, blocking_v1=True)
    bible["scene_blocking"] = {first: {"present": [ANNA, IVAN], "marks": {ANNA: {"side": "left", "depth": "back"}}}}
    beats = [_beat(1, scene=first), _beat(2, scene=second), _beat(3, scene=second, continuity={"time_jump": True}),
             _beat(4, scene=first, continuity={"time_jump": True})]
    if directed:
        beats = DP.run_director_pass(beats, bible, DP.DirectorPassConfig(fill_gaps=False))["beats"]
    resolved = B.resolve(bible, beats)
    assert set(resolved[0]["present"]) == {ANNA, IVAN}
    for state in resolved[1:3]:   # the other scene has no authored cast: only Anna, derived marks
        assert state["present"] == [ANNA]
        assert state["marks"][ANNA] == {"side": "right", "depth": "front"}


# =====================================================================================================================
# L86 / L89: the insert validator (gap_g7b_v1)
# =====================================================================================================================
CFG = DP.DirectorPassConfig(max_fill_ratio=1)
_ENTRANCE = __import__("re").compile(r"walks? into|gets into|\bstops\b|\benters?\b|\bappears?\b|\barriv", __import__("re").I)


def _scene_beats():
    """Anna alone, then Ivan is simply there (sitting) in the next shot, then three lines in a row from Anna."""
    return [_beat(1, "Anna sorts the papers at her desk.", scene="S"),
            _beat(2, "Ivan sits across from Anna, hands folded.", scene="S", chars=(ANNA, IVAN), framing="Medium Shot"),
            _beat(3, "Anna lays out the plan.", scene="S", chars=(ANNA, IVAN), framing="Medium Shot", speaker=ANNA,
                  dialogue="First we count the cash."),
            _beat(4, "Anna goes on.", scene="S", chars=(ANNA, IVAN), framing="Medium Shot", speaker=ANNA,
                  dialogue="Then we lock the safe."),
            _beat(5, "Anna finishes.", scene="S", chars=(ANNA, IVAN), framing="Medium Shot", speaker=ANNA,
                  dialogue="Then we go home.")]


def _snapshot(**flag):
    out = {}
    for name, rules in (("blk", {"blocking_v1": True}), ("plain", {}), ("blk_g2", {"blocking_v1": True, "gap_g2_v1": True})):
        out[name] = DP.run_director_pass(_scene_beats(), _bible(**rules, **flag), CFG)
    return out


def _digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def test_flag_off_is_byte_identical_to_the_base():
    assert _digest(_snapshot()) == GOLDEN_OFF
    assert _digest(_snapshot(**{FLAG: False})) == GOLDEN_OFF
    assert "insert_validator" not in DP.run_director_pass(_scene_beats(), _bible(blocking_v1=True), CFG)


def _insert(report, cls):
    return [b for b in report["beats"] if (b.get("director_pass") or {}).get("class") == cls]


@pytest.mark.parametrize("blocking", [True, False])
def test_l86_arrival_insert_for_an_actor_the_opening_already_holds_becomes_an_in_place_action(blocking):
    rules = {"blocking_v1": True} if blocking else {}
    base = DP.run_director_pass(_scene_beats(), _bible(**rules), CFG)
    assert any(_ENTRANCE.search(b["action_summary"]) for b in _insert(base, "arrival"))   # the defect on the base
    report = DP.run_director_pass(_scene_beats(), _bible(**rules, **{FLAG: True}), CFG)
    (arrival,) = _insert(report, "arrival")
    assert arrival["characters_present"] == [IVAN]
    assert not _ENTRANCE.search(arrival["action_summary"]), arrival["action_summary"]
    assert "already in Office" in arrival["action_summary"] and arrival["director_pass"]["entrance_rewritten"] is True
    (row,) = [r for r in report["insert_validator"] if r["class"] == "arrival"]
    assert row["outcome"] == "rewritten" and row["beat_id"] == arrival["beat_id"] and row["reason"]
    assert [a["action_summary"] for a in report["added"] if a["class"] == "arrival"] == [arrival["action_summary"]]
    assert [b["order"] for b in report["beats"]] == list(range(1, len(report["beats"]) + 1))


def test_l86_arrival_insert_is_dropped_with_a_reason_when_blocking_holds_the_actor_from_the_opening():
    bible = _bible(blocking_v1=True, **{FLAG: True})
    bible["scene_blocking"] = {"S": {"present": [ANNA, IVAN]}}
    base_bible = copy.deepcopy(bible)
    base_bible["world_rules"].pop(FLAG)
    assert _insert(DP.run_director_pass(_scene_beats(), base_bible, CFG), "arrival")   # base: an entrance is still planned
    report = DP.run_director_pass(_scene_beats(), bible, CFG)
    assert not _insert(report, "arrival")
    assert not [a for a in report["added"] if a["class"] == "arrival"]
    (row,) = [r for r in report["insert_validator"] if r["class"] == "arrival"]
    assert row["outcome"] == "dropped" and "opening state" in row["reason"]
    assert [r for r in report["rejected"] if r["class"] == "arrival" and r["anchor_beat_id"] == "B2"]
    assert [b["order"] for b in report["beats"]] == list(range(1, len(report["beats"]) + 1))


def test_l86_an_arrival_the_anchor_itself_shows_is_never_planned_and_is_untouched():
    beats = _scene_beats()
    beats[1]["action_summary"] = "Ivan walks in and sits across from Anna."
    on = DP.run_director_pass(beats, _bible(blocking_v1=True, **{FLAG: True}), CFG)
    off = DP.run_director_pass(beats, _bible(blocking_v1=True), CFG)
    keep = lambda r: [b for b in r["beats"] if (b.get("director_pass") or {}).get("class") != "listener"]
    assert not _insert(on, "arrival") and keep(on) == keep(off)   # only the L89 listener insert differs
    assert [b["action_summary"] for b in on["beats"] if "__dp_" not in b["beat_id"]][1].startswith("Ivan walks in")


def test_l89_silent_listener_insert_says_the_character_does_not_speak_and_has_no_line():
    base = DP.run_director_pass(_scene_beats(), _bible(blocking_v1=True), CFG)
    (b_listener,) = _insert(base, "listener")
    assert "does not speak" not in b_listener["action_summary"]   # the defect on the base: only "mouth closed"
    report = DP.run_director_pass(_scene_beats(), _bible(blocking_v1=True, **{FLAG: True}), CFG)
    (listener,) = _insert(report, "listener")
    assert listener["characters_present"] == [IVAN]
    assert "Ivan does not speak" in listener["action_summary"]
    assert not listener.get("dialogue") and not listener.get("speaker") and not listener.get("narration")
    assert listener["action_summary"].startswith(b_listener["action_summary"].rstrip("."))
    assert any(r["class"] == "listener" and r["outcome"] == "silenced" for r in report["insert_validator"])


def test_l89_a_listener_insert_that_carries_a_line_loses_it():
    bible = _bible(blocking_v1=True, **{FLAG: True})
    cast = DP._Cast(bible)
    beat = _beat(9, "Ivan listens to Anna.", chars=(IVAN,), scene="S", speaker=IVAN, dialogue="I know that already.",
                 director_pass={"inserted": True, "class": "listener", "anchor_beat_id": "B5"})
    rows = []
    (fixed,) = DP._validate_inserts([beat], [], bible, cast, [], [], rows)
    assert fixed["dialogue"] is None and fixed["speaker"] is None
    assert fixed["action_summary"].endswith("Ivan does not speak and says nothing.")
    assert rows[0]["fields"] == ["speaker", "dialogue", "action_summary"]
    # an insert that already says it is silent keeps its own words
    beat2 = _beat(10, "Ivan stays in place and does not speak.", chars=(IVAN,), director_pass={"inserted": True, "class": "listener"})
    assert DP._validate_inserts([beat2], [], bible, cast, [], [], [])[0]["action_summary"] == "Ivan stays in place and does not speak."


def test_validator_leaves_authored_and_other_fill_beats_alone():
    bible = _bible(blocking_v1=True, **{FLAG: True})
    beats = [_beat(1, "Anna enters the office and sits.", scene="S"),
             _beat(2, "Ivan walks into the hall.", scene="S", chars=(IVAN,), speaker=IVAN, dialogue="Hello.",
                   director_pass={"class": "arrival"})]   # authored (not inserted): never touched
    assert DP._validate_inserts(copy.deepcopy(beats), [], bible, DP._Cast(bible), [], [], []) == beats
