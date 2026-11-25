"""WS-B keyframe staging checks (core/kf_staging.py) and their wiring: D1 axis words, D2 carried prop state,
D3 framing vs opening_state, D4 reverse OTS, D17 body-part-only frame. Fakes only: no files outside tmp_path."""
from __future__ import annotations

import copy
import json
from pathlib import Path

from muse_studio.core import kf_staging as K
from muse_studio.core import preprod as pp
from muse_studio.core import preprod_review as rv
from muse_studio.core.keyframe_composer import KeyframeComposer
from muse_studio.core.screenplay_compiler import ScreenplayCompiler

ANDRE, BRYCE = "CHAR_ANDRE", "CHAR_BRYCE"


def _bible() -> dict:
    return {
        "characters": [
            {"id": ANDRE, "name": "Andre Quinn", "axis_gaze": "looking screen-left", "look_verbatim": "Andre look",
             "anchor_image": ""},
            {"id": BRYCE, "name": "Bryce Holden", "axis_gaze": "looking screen-right", "look_verbatim": "Bryce look",
             "anchor_image": ""},
        ],
        "locations": [{"id": "LOC_RING", "name": "Ring", "look_verbatim": "a ring"}],
        "props_ledger": [{"id": "PROP_TOWEL", "name": "white towel", "description": "A white towel",
                          "keywords": ["towel"],
                          "state_tracking": {"B03": "draped over Andre's right shoulder",
                                             "B08": "pulled off Andre's shoulder and thrown out of frame"}}],
    }


def _beat(bid: str, **over) -> dict:
    b = {"beat_id": bid, "shot_id": "S" + bid[1:], "chapter_id": "CH01", "location": "LOC_RING",
         "characters_present": [ANDRE, BRYCE], "framing": "Medium Shot", "camera_angle": "eye level",
         "action_summary": "They stand and talk.", "opening_state": "Both standing, arms down."}
    b.update(over)
    return b


def _codes(findings) -> list:
    return sorted(f["class"] for f in findings)


# ------------------------------------------------------------------------------------------------ D1
def test_d1_foreground_left_for_the_character_the_bible_stands_right():
    # bench B02: Andre looks screen-left, so facing Bryce he stands screen-right
    b = _beat("B02", action_summary="Andre's shoulder and the back of his head fill the foreground left, out of focus")
    out = K.axis_text_conflicts(b, _bible())
    assert _codes(out) == ["AXIS_TEXT_CONFLICT"] and out[0]["severity"] == "HARD"
    assert "right" in out[0]["fix"] and "Andre" in out[0]["finding"]


def test_d1_correct_side_and_unrelated_left_right_words_pass():
    ok = _beat("B02", action_summary="Andre's shoulder and the back of his head fill the foreground right")
    assert K.axis_text_conflicts(ok, _bible()) == []
    for text in ("Bryce plays the line to the crowd on his left",
                 "A white towel is draped over Andre's right shoulder",
                 "Andre raises his foreground right hand",
                 "Bryce stands left of the doorway"):
        assert K.axis_text_conflicts(_beat("B05", action_summary=text), _bible()) == [], text


def test_d1_left_side_phrases_and_bryce():
    # Bryce looks screen-right so he stands screen-left; 'right of frame' contradicts that
    b = _beat("B04", opening_state="Bryce stands at the right of frame, Andre at the left edge of the frame")
    out = K.axis_text_conflicts(b, _bible())
    assert len(out) == 2 and all(f["class"] == "AXIS_TEXT_CONFLICT" for f in out)


def test_d1_only_judges_two_character_opposite_axis_frames():
    solo = _beat("B05", characters_present=[ANDRE], action_summary="Andre fills the foreground left")
    assert K.axis_text_conflicts(solo, _bible()) == []
    bible = _bible()
    bible["characters"][1]["axis_gaze"] = "looking screen-left"  # same axis: the pair is not face to face
    assert K.axis_text_conflicts(_beat("B05", action_summary="Andre fills the foreground left"), bible) == []


# ------------------------------------------------------------------------------------------------ D3
def test_framing_tier_labels():
    assert K.framing_tier("Low-angle Medium Shot") == "medium"
    assert K.framing_tier("Medium Close-up over-the-shoulder") == "mcu"
    assert K.framing_tier("Close-up (top-down insert)") == "close"
    assert K.framing_tier("Wide Establishing Shot") == "wide"
    assert K.framing_tier("Medium Wide Shot") == "medium"
    assert K.framing_tier("Extreme Close-up") == "close"


def test_d3_medium_framing_with_only_shins_and_feet_is_hard():
    b = _beat("B12", framing="Low-angle Medium Shot", characters_present=[ANDRE],
              opening_state="Andre's two bare feet planted side by side on the blue mat, still; only shins and feet in frame.")
    out = K.framing_opening_conflicts(b)
    assert _codes(out) == ["FRAMING_OPENING_CONFLICT"] and out[0]["severity"] == "HARD"
    assert "shins and feet" in out[0]["finding"]


def test_d3_close_framing_with_only_feet_is_not_a_framing_conflict():
    b = _beat("B12", framing="Low-angle Close-up", opening_state="two bare feet; only shins and feet in frame.")
    assert K.framing_opening_conflicts(b) == []  # D17 rates this one instead
    assert K.framing_opening_conflicts(_beat("B01", framing="Close-up", opening_state="only the face in frame")) == []


def test_d3_tight_framing_with_a_full_body_opening_is_a_warning():
    b = _beat("B07", framing="Close-up", opening_state="Andre standing, full body from head to toe, arms down")
    out = K.framing_opening_conflicts(b)
    assert [f["severity"] for f in out] == ["WARN"]


# ------------------------------------------------------------------------------------------------ D4
def _ots(bid: str, owner: str, **over) -> dict:
    return _beat(bid, framing="Medium Close-up over-the-shoulder", camera_angle=f"slightly low, over {owner}'s left shoulder",
                 **over)


def test_d4_reverse_ots_is_a_warning_with_a_fix():
    beats = [_ots("B02", "Andre"), _ots("B04", "Andre"), _ots("B05", "Andre"),
             _beat("B10", camera_angle="eye level, slightly off-axis from Bryce's shoulder")]
    out = K.reverse_ots_findings(beats, _bible())
    assert _codes(out) == ["REVERSE_OTS_SWAP_RISK"] and out[0]["shot_id"] == "S10"
    assert out[0]["severity"] == "WARN" and "layout_ref" in out[0]["fix"]


def test_d4_same_direction_ots_and_other_scenes_are_quiet():
    beats = [_ots("B02", "Andre"), _ots("B04", "Andre")]
    assert K.reverse_ots_findings(beats, _bible()) == []
    other_scene = _ots("B20", "Bryce", chapter_id="CH02")
    assert K.reverse_ots_findings(beats + [other_scene], _bible()) == []


def test_d4_majority_decides_forward_even_when_the_reverse_comes_first():
    beats = [_ots("B01", "Bryce"), _ots("B02", "Andre"), _ots("B03", "Andre")]
    out = K.reverse_ots_findings(beats, _bible())
    assert [f["shot_id"] for f in out] == ["S01"]


# ------------------------------------------------------------------------------------------------ D17
def test_d17_only_shins_and_feet_rates_red_and_hands_or_eyes_amber():
    feet = _beat("B12", framing="Low-angle Close-up", characters_present=[ANDRE],
                 opening_state="Andre's two bare feet planted; only shins and feet in frame.")
    r = pp.rate_shot(feet, _bible())
    assert r["level"] == "RED" and any(x["family"] == "body-part-only frame" for x in r["reasons"])
    hands = _beat("B13", framing="Close-up", opening_state="Andre's fists, only the hands in frame.", action_summary="Stillness.")
    assert pp.rate_shot(hands, _bible())["level"] == "AMBER"
    face = _beat("B14", framing="Close-up", opening_state="Andre, only the face in frame.", action_summary="He breathes.")
    assert pp.rate_shot(face, _bible())["level"] == "GREEN"


def test_d17_low_angle_on_bare_feet_without_only_is_red_but_a_face_with_boots_nearby_is_not():
    a = _beat("B12", characters_present=[ANDRE], action_summary="Low angle on Andre's bare feet on the mat: one is wiped.",
              opening_state="Andre standing.")
    assert pp.rate_shot(a, _bible())["level"] == "RED"
    b = _beat("B15", action_summary="Close on Andre's face while Bryce's boots scuff the canvas.",
              opening_state="Andre standing.")
    assert pp.rate_shot(b, _bible())["level"] == "GREEN"


def test_d17_restage_widens_to_the_whole_figure_and_clears_red():
    bible = _bible()
    b = _beat("B12", framing="Low-angle Close-up", characters_present=[ANDRE],
              action_summary="Low angle on Andre's bare feet on the mat: one foot is wiped.",
              opening_state="Andre's two bare feet planted; only shins and feet in frame.")
    manifest = {"shots": [{**b, "shot_id": "S12"}]}
    ratings = pp.rate_manifest(manifest, bible)
    log = pp.restage_red([b], manifest, ratings, bible, cinematic_cutaways=False)
    assert log and "whole figure" in log[0]["restage"]
    assert "only" not in b["opening_state"].lower() and "head to feet" in b["opening_state"]
    assert pp.rate_shot({**b, "shot_id": "S12"}, bible)["level"] != "RED"
    assert K.framing_opening_conflicts(b) == []


# ------------------------------------------------------------------------------------------------ D2
def test_d2_gone_prop_is_carried_to_later_beats_of_the_chapter_only():
    beats = [_beat(f"B{n:02d}") for n in (3, 8, 9, 10)] + [_beat("B11", chapter_id="CH02")]
    cp = K.CarriedProps(_bible()["props_ledger"], beats)
    assert cp.at("B03", "CH01") == [] and cp.at("B08", "CH01") == []          # own window: handled by prop notes
    assert [c[0] for c in cp.at("B09", "CH01")] == ["PROP_TOWEL"]
    assert cp.at("B11", "CH02") == []                                          # another chapter
    assert "no longer in the scene" in K.carried_state_text(cp.at("B10", "CH01"))


def test_d2_a_prop_that_returns_is_no_longer_carried():
    bible = _bible()
    bible["props_ledger"][0]["state_tracking"]["B12"] = "a fresh towel over his shoulder"
    cp = K.CarriedProps(bible["props_ledger"], [_beat(f"B{n:02d}") for n in (3, 8, 9, 12, 13)])
    assert cp.at("B09", "CH01") and cp.at("B13", "CH01") == []


def _compile(beats: list) -> dict:
    bible = _bible()
    for c in bible["characters"]:
        c["wardrobe_by_chapter"] = {}
    return ScreenplayCompiler.compile_shots(bible=bible, beats=beats, strict_bible=False)


def _d2_beats() -> list:
    base = dict(action_summary="They stand and talk.", opening_state="Both standing, arms down.")
    return [_beat("B03", **base), _beat("B08", **base), _beat("B09", **base), _beat("B10", **base)]


def test_d2_compiler_folds_the_carried_state_into_key_and_shot_not_into_the_video_prompt():
    shots = {s["beat_id"]: s for s in _compile(_d2_beats())["shots"]}
    assert "prop_state_carried" not in shots["B03"] and "prop_state_carried" not in shots["B08"]
    assert "white towel is no longer in the scene" in shots["B09"]["prop_state_carried"]
    assert "__ps_" in shots["B09"]["keyframe_key"] and "__ps_" not in shots["B03"]["keyframe_key"]
    # two beats with identical text and opening_state no longer share a key once the prop is gone in one of them
    plain = copy.deepcopy(_d2_beats())
    for b in plain:
        b["opening_state"] = "Both standing, arms down."
    assert shots["B09"]["keyframe_key"] != _compile([plain[0], plain[1]])["shots"][0]["keyframe_key"]
    assert "no longer in the scene" not in shots["B09"]["compiled_prompt"]


def test_d2_key_collision_guard_and_kf_prompt_note(tmp_path: Path):
    shots = _compile(_d2_beats())["shots"]
    assert K.key_prop_collisions(shots) == []
    bad = [dict(shots[0], prop_state_carried=""), dict(shots[2], keyframe_key=shots[0]["keyframe_key"])]
    assert _codes(K.key_prop_collisions(bad)) == ["KEY_PROP_STATE_COLLISION"]
    manifest = {"shots": [shots[2]]}
    kfs = KeyframeComposer.plan_missing_scene_keyframes(_bible(), manifest, tmp_path)
    prompts = [k.prompt for k in kfs]
    assert prompts and all("no longer in the scene" in p and "do not draw it" in p for p in prompts)


# ------------------------------------------------------------------------------------------------ wiring
def test_review_code_checks_carry_the_staging_findings_with_a_fix_hint():
    beats = [_beat("B02", action_summary="Andre's shoulder fills the foreground left"),
             _beat("B12", framing="Medium Shot", opening_state="feet; only shins and feet in frame.")]
    out = rv.code_checks(beats, _bible())
    hard = {f["class"]: f for f in out if f["severity"] == "HARD"}
    assert "AXIS_TEXT_CONFLICT" in hard and "FRAMING_OPENING_CONFLICT" in hard
    assert "fix:" in hard["AXIS_TEXT_CONFLICT"]["finding"]


def test_check_is_read_only_and_clean_beats_give_nothing():
    beats = [_beat("B01"), _beat("B02", framing="Close-up", opening_state="Andre, only the face in frame.")]
    before = copy.deepcopy(beats)
    assert K.check(beats, _bible()) == [] and beats == before


def test_preflight_blocks_a_hard_staging_finding_and_lists_warnings(tmp_path: Path, capsys):
    from muse_studio import cli
    from muse_studio.tests.test_parallel_pool_nx6 import _seed_manifest_project

    proj = _seed_manifest_project(tmp_path / "proj", num_shots=2)
    (proj / "story_bible.json").write_text(json.dumps(_bible()), encoding="utf-8")
    mp = proj / "shots_manifest.json"
    manifest = json.loads(mp.read_text(encoding="utf-8"))
    s0, s1 = manifest["shots"][:2]
    s0.update(_beat("B01", action_summary="Andre's shoulder fills the foreground left"), shot_id=s0["shot_id"])
    s1.update(_beat("B02", framing="Close-up", opening_state="Andre standing, full body from head to toe"),
              shot_id=s1["shot_id"])
    mp.write_text(json.dumps(manifest), encoding="utf-8")
    rc = cli.main(["preflight", str(proj), "--no-srt-gate"])
    capsys.readouterr()
    rep = json.loads((proj / "preflight_report.json").read_text(encoding="utf-8"))
    hits = [e for e in rep["errors"] if str(e["error"]).startswith("AXIS_TEXT_CONFLICT")]
    assert rc == 1 and hits and hits[0]["severity"] == "HARD" and "| fix:" in hits[0]["error"]
    assert any("FRAMING_OPENING_CONFLICT" in w for w in rep["kf_staging_warnings"])


# ------------------------------------------------------------------------------------------- Codex r1 regressions
def test_d1_position_of_another_thing_or_a_negation_is_only_a_warning():
    for text in ("Andre stands beside a lamp in the foreground left",
                 "Andre does not stand in the foreground left",
                 "Andre and a lamp in the foreground left",
                 "Andre's lamp sits in the foreground left",
                 "Andre places the towel in the foreground left",
                 "Andre hangs a towel in the foreground left"):
        out = K.axis_text_conflicts(_beat("B02", action_summary=text), _bible())
        assert [f["severity"] for f in out] == ["WARN"], text
    own = K.axis_text_conflicts(_beat("B02", action_summary="Andre stands in the foreground left"), _bible())
    assert [f["severity"] for f in own] == ["HARD"]


def test_d3_a_part_seen_through_something_is_not_a_frame_with_only_that_part():
    b = _beat("B04", framing="Wide Establishing Shot",
              opening_state="A house fills the frame; only her hands are visible through the window.")
    out = K.framing_opening_conflicts(b)
    assert [f["severity"] for f in out] == ["WARN"] and K.body_part_only(b) is None
    assert pp.rate_shot(b, _bible())["level"] != "RED"
    sticking = _beat("B06", framing="Wide Shot",
                     opening_state="A house fills the frame; only her hands are visible sticking out of the window.")
    assert [f["severity"] for f in K.framing_opening_conflicts(sticking)] == ["WARN"] and K.body_part_only(sticking) is None
    strong = _beat("B05", framing="Wide Shot", opening_state="only her hands visible in the frame")
    assert [f["severity"] for f in K.framing_opening_conflicts(strong)] == ["HARD"]


def test_d2_only_explicit_leave_the_scene_states_carry():
    for state in ("taken in his hand, held at chest height", "not removed from the scene", "dropped on the mat",
                  "no longer on his shoulder, folded on the bench", "carried away by Bryce", "leaves the towel on the bench",
                  "removed from his shoulder and folded", "he takes it and holds it"):
        assert not K.is_gone(state), state
    for state in ("thrown out of frame", "gone", "leaves the scene with Bryce", "destroyed", "off-screen"):
        assert K.is_gone(state), state
    bible = _bible()
    bible["props_ledger"][0]["state_tracking"] = {"B03": "draped over his shoulder",
                                                  "B08": "taken in his hand, held at chest height"}
    beats = [_beat(f"B{n:02d}") for n in (3, 8, 9)]
    assert K.CarriedProps(bible["props_ledger"], beats).at("B09", "CH01") == []


def test_d2_keys_of_shots_without_a_carried_prop_are_byte_identical(tmp_path: Path):
    """A held / taken-in-hand prop is still in the scene: nothing is carried and no key may change."""
    bible = _bible()
    for c in bible["characters"]:
        c["wardrobe_by_chapter"] = {}
    beats = _d2_beats()
    plain = copy.deepcopy(bible)
    plain["props_ledger"][0]["state_tracking"] = {}
    held = copy.deepcopy(bible)
    held["props_ledger"][0]["state_tracking"] = {"B03": "draped over his shoulder",
                                                 "B08": "taken in his hand, held at chest height"}
    a = ScreenplayCompiler.compile_shots(bible=plain, beats=beats, strict_bible=False)["shots"]
    b = ScreenplayCompiler.compile_shots(bible=held, beats=beats, strict_bible=False)["shots"]
    head = lambda shots: [s["keyframe_key"].rsplit("__", 1)[0] for s in shots]   # last segment = pre-existing prop tag
    assert head(a) == head(b)
    assert all("__ps_" not in s["keyframe_key"] and "prop_state_carried" not in s for s in b)
    gone = copy.deepcopy(bible)
    gone["props_ledger"][0]["state_tracking"] = {"B08": "gone, no longer in the scene"}
    c = ScreenplayCompiler.compile_shots(bible=gone, beats=beats, strict_bible=False)["shots"]
    for x, y in zip(a, c):                                      # only shots after the change point get a new key
        assert (x["keyframe_key"].rsplit("__", 1)[0] == y["keyframe_key"].rsplit("__", 1)[0]) == (
            x["beat_id"] in ("B03", "B08"))


def test_d2_rekey_keeps_the_old_still_out_of_the_manifest_but_reports_it(tmp_path: Path):
    shots = _compile(_d2_beats())["shots"]
    new_key = shots[2]["keyframe_key"]
    old_key = new_key.replace(new_key[new_key.index("__ps_"):new_key.index("__ps_") + 13], "")
    assert old_key != new_key
    bible = _bible()
    for c in bible["characters"]:
        c["wardrobe_by_chapter"] = {}
    out = ScreenplayCompiler.compile_shots(bible=bible, beats=_d2_beats(), strict_bible=False,
                                           keyframes_map={old_key: "assets/keyframes/old.png"})["shots"]
    s09 = out[2]
    assert s09["keyframe_key"] == new_key and not s09["first_frame_path"].endswith("old.png")
    assert s09["key_prop_state_rekey"] == {"old_key": old_key, "new_key": new_key, "old_still": "assets/keyframes/old.png"}
    f = K.rekey_findings(out)
    assert {x["class"] for x in f} == {"KEY_PROP_STATE_REKEY"} and {x["severity"] for x in f} == {"WARN"}
    assert {x["beat_id"] for x in f} == {"B09", "B10"}          # both beats shared the legacy key; both are named


def test_d2_rekey_reports_a_key_that_narrowed_away_from_an_approved_ps_still():
    """Old code carried 'taken in his hand, held ...' (ps_ key). It is no longer gone: the still approved under the old
    ps_ key must be reported, not silently unbound."""
    shots = _compile(_d2_beats())["shots"]
    gone_key = shots[2]["keyframe_key"]
    assert "__ps_" in gone_key
    bible = _bible()
    for c in bible["characters"]:
        c["wardrobe_by_chapter"] = {}
    bible["props_ledger"][0]["state_tracking"] = {"B03": "draped over his shoulder",
                                                  "B08": "taken in his hand, held at chest height"}
    ps_key = gone_key                                           # a key drawn while the state still counted as gone
    out = ScreenplayCompiler.compile_shots(bible=bible, beats=_d2_beats(), strict_bible=False,
                                           keyframes_map={ps_key: "assets/keyframes/old.png"})["shots"]
    b09 = out[2]
    assert "__ps_" not in b09["keyframe_key"] and "prop_state_carried" not in b09
    r = b09.get("key_prop_state_rekey")
    assert r and r["old_key"] == ps_key and r["new_key"] == b09["keyframe_key"] and r["old_still"].endswith("old.png")
    assert not b09["first_frame_path"].endswith("old.png")
    assert "KEY_PROP_STATE_REKEY" in {f["class"] for f in K.rekey_findings(out)}


def test_d2_rekey_reports_a_ps_key_that_changed_to_another_ps_key():
    """Two props carried; narrowing one of them changes the ps_ hash: the still under the old ps_ key is reported."""
    bible = _bible()
    for c in bible["characters"]:
        c["wardrobe_by_chapter"] = {}
    bible["props_ledger"].append({"id": "PROP_HAT", "name": "straw hat", "state_tracking": {"B08": "gone, out of frame"}})
    bible["props_ledger"][0]["state_tracking"] = {"B08": "thrown out of frame"}
    both = ScreenplayCompiler.compile_shots(bible=copy.deepcopy(bible), beats=_d2_beats(), strict_bible=False)["shots"]
    old_key = both[2]["keyframe_key"]
    bible["props_ledger"][0]["state_tracking"] = {"B08": "no longer on his shoulder, folded on the bench"}
    out = ScreenplayCompiler.compile_shots(bible=bible, beats=_d2_beats(), strict_bible=False,
                                           keyframes_map={old_key: "assets/keyframes/approved.png"})["shots"]
    b09 = out[2]
    assert b09["keyframe_key"] != old_key and "__ps_" in b09["keyframe_key"]
    assert b09["key_prop_state_rekey"]["old_key"] == old_key and not b09["first_frame_path"].endswith("approved.png")
    assert "KEY_PROP_STATE_REKEY" in {f["class"] for f in K.rekey_findings(out)}


def test_d2_rekey_does_not_steal_another_shots_still():
    """B09 (towel gone) and B13 (towel + hat gone) share a base key; B09's approved still must not be B13's old key."""
    bible = _bible()
    for c in bible["characters"]:
        c["wardrobe_by_chapter"] = {}
    bible["props_ledger"].append({"id": "PROP_HAT", "name": "straw hat", "state_tracking": {"B12": "gone, out of frame"}})
    bible["props_ledger"][0]["state_tracking"] = {"B08": "thrown out of frame"}
    base = dict(action_summary="They stand and talk.", opening_state="Both standing, arms down.")
    beats = [_beat(f"B{n:02d}", **base) for n in (3, 8, 9, 12, 13)]
    first = ScreenplayCompiler.compile_shots(bible=copy.deepcopy(bible), beats=beats, strict_bible=False)["shots"]
    b09 = next(s for s in first if s["beat_id"] == "B09")
    out = ScreenplayCompiler.compile_shots(bible=bible, beats=beats, strict_bible=False,
                                           keyframes_map={b09["keyframe_key"]: "assets/keyframes/b09.png"})["shots"]
    assert [s["beat_id"] for s in out if "key_prop_state_rekey" in s] == []
    assert next(s for s in out if s["beat_id"] == "B09")["first_frame_path"].endswith("b09.png")


def test_d2_rekey_is_reported_when_the_only_other_user_of_the_old_key_is_a_shot_id_override():
    bible = _bible()
    for c in bible["characters"]:
        c["wardrobe_by_chapter"] = {}
    bible["props_ledger"].append({"id": "PROP_HAT", "name": "straw hat", "state_tracking": {"B12": "worn"}})
    bible["props_ledger"][0]["state_tracking"] = {"B08": "thrown out of frame"}
    base = dict(action_summary="They stand and talk.", opening_state="Both standing, arms down.")
    beats = [_beat(f"B{n:02d}", **base) for n in (3, 8, 9, 12, 13)]
    first = ScreenplayCompiler.compile_shots(bible=copy.deepcopy(bible), beats=beats, strict_bible=False)["shots"]
    b09, b13 = (next(s for s in first if s["beat_id"] == b) for b in ("B09", "B13"))
    assert b09["keyframe_key"] == b13["keyframe_key"]
    bible["props_ledger"][1]["state_tracking"] = {"B12": "gone, out of frame"}
    out = ScreenplayCompiler.compile_shots(
        bible=bible, beats=beats, strict_bible=False,
        keyframes_map={b13["keyframe_key"]: "assets/keyframes/b13.png", b09["shot_id"]: "assets/keyframes/b09.png"})["shots"]
    assert next(s for s in out if s["beat_id"] == "B09")["first_frame_path"].endswith("b09.png")
    r = next(s for s in out if s["beat_id"] == "B13").get("key_prop_state_rekey")
    assert r and r["old_key"] == b13["keyframe_key"] and r["old_still"].endswith("b13.png")


# ------------------------------------------------------------------------------------------------ L69a / L68d
def _lead_bible() -> dict:
    b = _bible()
    b["characters"][0]["is_lead"] = True
    return b


def _lead_codes(items) -> list:
    return [(f["beat_id"], f["severity"]) for f in K.check(items, _lead_bible()) if f["class"] == "LEAD_FACE_UNVERIFIABLE"]


def test_l69a_wide_or_full_framing_with_the_lead_is_a_warning_with_a_fix():
    beats = [_beat("B01", framing="Wide Shot"), _beat("B02", framing="Full body shot"),
             _beat("B03", framing="Medium Shot"), _beat("B04", framing="Close-up")]
    assert _lead_codes(beats) == [("B01", "WARN"), ("B02", "WARN")]
    f = next(x for x in K.check(beats, _lead_bible()) if x["class"] == "LEAD_FACE_UNVERIFIABLE")
    assert "framing-gate" in f["fix"] and "lead_face_required: false" in f["fix"]  # T2: never push to MCU/CU


def test_l69a_face_down_or_away_opening_state_is_flagged_but_a_plain_pose_is_not():
    beats = [_beat("B01", opening_state="Andre stands, head down, hands in pockets."),
             _beat("B02", opening_state="Andre seen from behind, facing the ring."),
             _beat("B03", opening_state="Andre stands, arms down, eyes on Bryce.")]
    assert _lead_codes(beats) == [("B01", "WARN"), ("B02", "WARN")]


def test_l69a_only_the_lead_counts_and_inserts_are_skipped():
    beats = [_beat("B01", framing="Wide Shot", characters_present=[BRYCE]),
             _beat("B02", framing="Wide Shot", shot_role="insert"),
             _beat("B03", framing="Insert close-up of the gloves", opening_state="Andre's head down"),
             _beat("B04", framing="Wide Shot")]
    assert _lead_codes(beats) == [("B04", "WARN")]


def test_l69a_is_warn_only_so_preflight_stays_green_for_a_wide_lead(tmp_path: Path):
    beats = [_beat("B01", framing="Wide Shot")]
    fl = [f for f in K.check(beats, _lead_bible()) if f["class"] == "LEAD_FACE_UNVERIFIABLE"]
    assert fl and all(f["severity"] == "WARN" for f in fl)
    assert not any(f["severity"] == "HARD" for f in K.check(beats, _lead_bible()))


def _dim_shot(mood: str, **over) -> dict:
    beat = _beat("B01", lighting_mood=mood, **over)
    return _compile([beat])["shots"][0]


def test_l68d_dim_lighting_gets_the_exposure_note_in_the_kf_prompt_only(tmp_path: Path):
    night, day = _dim_shot("night, cold blue moonlight"), _dim_shot("bright midday sun")
    assert night["lighting_mood"] and "Readable exposure" not in night["compiled_prompt"]
    kf_night = KeyframeComposer.plan_missing_scene_keyframes(_bible(), {"shots": [night]}, tmp_path)
    kf_day = KeyframeComposer.plan_missing_scene_keyframes(_bible(), {"shots": [day]}, tmp_path)
    assert kf_night and all("Readable exposure on faces, motivated key light." in k.prompt for k in kf_night)
    assert kf_day and not any("Readable exposure" in k.prompt for k in kf_day)


def test_l68d_changes_neither_the_key_nor_the_video_prompt():
    a, b = _dim_shot("night"), _dim_shot("overcast morning")
    assert a["keyframe_key"] == b["keyframe_key"]
    assert "Readable exposure" not in a["compiled_prompt"] and "motivated key light" not in a["compiled_prompt"]


def test_l69a_l68d_skip_compiled_prop_and_state_inserts(tmp_path: Path):
    shots = [dict(framing="Wide Shot", characters_present=[ANDRE], beat_id="B01", shot_id="S01", cutaway_type="prop_insert"),
             dict(framing="Wide Shot", characters_present=[ANDRE], beat_id="B02", shot_id="S02", staging={"kind": "state_insert"}),
             dict(framing="Wide Shot", characters_present=[ANDRE], beat_id="B03", shot_id="S03")]
    assert [f["beat_id"] for f in K.lead_face_findings(shots, _lead_bible())] == ["B03"]


# ------------------------------------------------------------------------------------------------ WP1 item 4
def _wide_dlg(items) -> list:
    return [(f["beat_id"], f["severity"]) for f in K.check(items, _bible()) if f["class"] == "WIDE_LONG_DIALOGUE"]


def test_wp1_wide_or_full_framing_with_a_long_line_is_a_warning():
    long_line = "I told you the water would come back before the rice was ready to cut this year"  # 17 words
    twelve = "one two three four five six seven eight nine ten eleven twelve"
    beats = [_beat("B01", framing="Wide Shot", dialogue=long_line),
             _beat("B02", framing="Full body shot", dialogue=long_line),
             _beat("B03", framing="Medium Shot", dialogue=long_line),
             _beat("B04", framing="Wide Shot", dialogue=twelve),
             _beat("B05", framing="Wide Shot", dialogue=long_line, shot_role="insert"),
             _beat("B06", framing="Wide Shot")]
    assert _wide_dlg(beats) == [("B01", "WARN"), ("B02", "WARN")]
    f = next(x for x in K.check(beats, _bible()) if x["class"] == "WIDE_LONG_DIALOGUE")
    assert "17-word" in f["finding"] and "medium" in f["fix"]
    assert not any(x["severity"] == "HARD" for x in K.check(beats, _bible()))


def test_wp1_anchor_and_three_quarter_prompts_carry_the_wide_frame_cue(tmp_path: Path):
    bible = _bible()
    bible["characters"][0]["anchor_image"] = "assets/anchors/ANDRE.png"
    items = KeyframeComposer.plan_missing_character_anchors(bible, tmp_path)
    assert items and KeyframeComposer.WIDE_FRAME_CUE in items[0].prompt
    assert "horizontal" in KeyframeComposer.WIDE_FRAME_CUE
    assert KeyframeComposer.WIDE_FRAME_CUE in KeyframeComposer.TURNAROUND_PROMPTS["three_quarter"]
