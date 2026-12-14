"""causal_state_v1 / treatment_v1 (default OFF) + the ungated compile lint and generability copy.

The flag-off goldens were taken by running ``causal_fixture`` against the pre-change HEAD source (git archive HEAD):
with both flags off (and a treatment.md present) the compile, the KF plan and the plate plan are byte-identical."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import causal_fixture as cf
from muse_studio.core import causal_state as cs
from muse_studio.core import take_chaining as tc
from muse_studio.core.keyframe_composer import KeyframeComposer
from muse_studio.core.screenplay_compiler import ScreenplayCompiler

GOLDEN_OFF = "61cd2d1d0b0bb892361f8807d7f1fbdfb446cda9861550d5c37e6c933f57124e"
WP_O_BLOCKING = "0fd1805ed966a57f6fdb7deb02dae90d7d263b9dd74db5733a66c6a73c7a64cd"
GOLDEN_OFF_BLOCKING = "3a5bc3f1a1ab2541275be0760ee2894ed0f0cbafa53f38956e0649a830eb4128"


def test_only_b11_midground_gaze_changed_since_wp_o(tmp_path):
    project = cf.make_project(tmp_path / "p", blocking=True)
    digest, doc = cf.digest(project)
    assert digest == GOLDEN_OFF_BLOCKING
    shot = doc["manifest"]["shots"][10]
    assert shot["beat_id"] == "B11"
    assert shot["blocking"]["marks"]["CHAR_KID"]["side"] == "right"
    frame = doc["kf"][10]
    assert frame["id"] == shot["keyframe_key"]
    mark = "grey hoodie (looking screen-left), on screen-right in the mid-ground"
    assert frame["prompt"].count(mark) == 1
    frame["prompt"] = frame["prompt"].replace(mark, mark.replace("screen-left", "screen-right"))
    assert cf.bf.document_digest(project, doc) == WP_O_BLOCKING


def _compile(project: Path):
    _, _, manifest = ScreenplayCompiler.compile_project_dir(project)
    return manifest


def _by_beat(manifest):
    return {s["beat_id"]: s for s in manifest["shots"]}


def _kf_prompts(project: Path, manifest):
    bible = json.loads((project / "story_bible.json").read_text(encoding="utf-8"))
    items = {k.kf_id: k.prompt for k in KeyframeComposer.plan_missing_scene_keyframes(bible, manifest, project)}
    return {s["beat_id"]: items.get(s["keyframe_key"], "") for s in manifest["shots"]}


# ------------------------------------------------------------------------------------------------------ flag off
@pytest.mark.parametrize("blocking,golden", [(False, GOLDEN_OFF), (True, GOLDEN_OFF_BLOCKING)])
def test_flag_off_is_byte_identical_to_pre_change_head(tmp_path, blocking, golden):
    h, _ = cf.digest(cf.make_project(tmp_path / "p", blocking=blocking))
    assert h == golden


@pytest.mark.parametrize("value", ["true", 1, "yes"])
def test_only_json_true_turns_the_flags_on(tmp_path, value):
    p = cf.make_project(tmp_path / "p", extra_rules={"causal_state_v1": value, "treatment_v1": value})
    assert cf.digest(p)[0] == GOLDEN_OFF


def test_flag_off_never_calls_the_causal_code(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("causal code called with the flags off")
    for name in ("resolve", "read_treatment", "keyframe_context", "keyframe_state_text", "video_state_note",
                 "in_windows"):
        monkeypatch.setattr(cs, name, boom)
    assert cf.digest(cf.make_project(tmp_path / "p"))[0] == GOLDEN_OFF


def test_stale_manifest_state_keys_are_ignored_with_the_flag_off(tmp_path):
    p = cf.make_project(tmp_path / "p", causal=True)
    manifest = _compile(p)
    bible = cf.bible()  # flag off now; the manifest still carries kf_context
    items = KeyframeComposer.plan_missing_scene_keyframes(bible, manifest, p)
    b5 = _by_beat(manifest)["B5"]
    prompt = next(k.prompt for k in items if k.kf_id == b5["keyframe_key"])
    assert "Scene context: Bryce kicks the bucket over." in prompt


# ------------------------------------------------------------------------------------------ item 1: state_in/out
def test_state_in_of_each_shot_is_state_out_of_the_shot_before(tmp_path):
    shots = _compile(cf.make_project(tmp_path / "p", causal=True))["shots"]
    for prev, cur in zip(shots, shots[1:]):
        assert cur["state_in"] == prev["state_out"], cur["shot_id"]
    by = {s["beat_id"]: s for s in shots}
    assert by["B5"]["state_in"]["PROP_BUCKET"] == "upright beside the fence post"
    assert by["B5"]["state_out"]["PROP_BUCKET"].startswith("kicked over on its side")
    assert by["B5"]["state_change"] == ["PROP_BUCKET"]
    assert by["B6"]["state_in"]["PROP_BUCKET"].startswith("kicked over on its side")
    assert by["B11"]["state_out"]["PROP_BUCKET"].startswith("upright again")


def test_keyframe_gets_state_in_only_and_the_video_prompt_gets_the_change(tmp_path):
    p = cf.make_project(tmp_path / "p", causal=True)
    manifest = _compile(p)
    kf = _kf_prompts(p, manifest)
    by = _by_beat(manifest)
    low = kf["B5"].lower()
    for word in ("kick", "spill", "on its side", "kicked over"):
        assert word not in low, word
    assert "upright bucket of nails" in kf["B5"]  # the authored opening state is the first frame
    assert "on its side" in kf["B6"].lower()       # B6 starts where B5 ended
    video = by["B5"]["compiled_prompt"]
    assert "at the start of the shot as in the opening frame; the on-screen action changes it to: kicked over" in video


def test_flag_off_still_leaks_the_end_state_into_the_keyframe(tmp_path):
    """The defect the flag fixes (review finding 5): documents why the flag exists."""
    p = cf.make_project(tmp_path / "p")
    manifest = _compile(p)
    assert "kicks the bucket" in _kf_prompts(p, manifest)["B5"]


def test_kf_key_splits_on_the_starting_state_and_ps_stays_last(tmp_path):
    shots = _compile(cf.make_project(tmp_path / "p", causal=True))["shots"]
    for s in shots:
        parts = s["keyframe_key"].split("__")
        assert any(x.startswith("cs_") for x in parts), s["keyframe_key"]
        if s.get("prop_state_carried"):
            assert parts[-2].startswith("ps_")


def test_authored_state_in_override_is_warned():
    bible = cf.bible(causal=True)
    beats = cf.beats()
    beats[5]["state_in"] = {"PROP_BUCKET": "upright"}
    res = cs.resolve(bible, beats, ScreenplayCompiler._match_window_key)
    assert res[5]["state_in"]["PROP_BUCKET"] == "upright"
    assert res[5]["warnings"][0]["code"] == cs.STATE_IN_OVERRIDE


def test_no_opening_state_drops_a_state_changing_action_from_the_still():
    text, warn = cs.keyframe_context("", "Bryce kicks the bucket over.", "", True)
    assert text == "" and warn == cs.CAUSAL_NO_OPENING_STATE
    text, warn = cs.keyframe_context("", "Andre stands by the fence post.", "", False)
    assert text == "Scene context: Andre stands by the fence post." and warn == ""


def test_take_chaining_defers_action_facts_to_the_next_shot():
    bible = cf.bible(causal=True)
    shots = [
        {"shot_id": "S1", "order": 1, "beat_id": "B1", "chapter_id": "CH01", "location": "LOC_YARD",
         "characters_present": ["CHAR_ANDRE"], "action_summary": "Andre slips and falls in the mud.", "state_in": {}},
        {"shot_id": "S2", "order": 2, "beat_id": "B2", "chapter_id": "CH01", "location": "LOC_YARD",
         "characters_present": ["CHAR_ANDRE"], "action_summary": "Andre stands up.", "state_in": {}},
    ]
    on = tc.continuity_states(bible, [], shots)
    assert on["S1"]["characters"]["CHAR_ANDRE"]["dirty"] is None
    assert on["S2"]["characters"]["CHAR_ANDRE"]["dirty"]
    off = tc.continuity_states(cf.bible(), [], shots)
    assert off["S1"]["characters"]["CHAR_ANDRE"]["dirty"]


# --------------------------------------------------------------------------------- item 2: multi dependent action
def test_lint_flags_two_dependent_actions_and_not_one():
    two = {"beat_id": "B418", "action_summary": "Andre swats the phone away and shoves the student back."}
    one = {"beat_id": "B410", "action_summary": "Bryce kicks the bucket sharply over onto its side."}
    assert cs.multi_action_warning(two).startswith("MULTI_DEPENDENT_ACTION (B418): 2 dependent")
    assert "split" in cs.multi_action_warning(two) and "restage" in cs.multi_action_warning(two)
    assert cs.multi_action_warning(one) is None
    for text in ("He throws a punch and jabs a finger at Bryce.", "She catches her breath, then pushes on."):
        assert cs.multi_action_warning({"beat_id": "X", "action_summary": text}) is None


def test_lint_runs_on_every_compile_and_lands_in_coverage_warnings(tmp_path):
    beats = cf.beats()
    beats[4]["action_summary"] = "Bryce kicks the bucket over and shoves Andre back."
    manifest = _compile(cf.make_project(tmp_path / "p", beats_doc=beats))
    assert any(w.startswith("MULTI_DEPENDENT_ACTION (B5)") for w in manifest["coverage_warnings"])


# ------------------------------------------------------------------------------------------ item 3: generability
def test_beat_generability_is_copied_into_the_shot(tmp_path):
    beats = cf.beats()
    beats[0]["generability"] = {"level": "GREEN", "reason": "static wide"}
    beats[2]["generability"] = "RED"
    beats[4]["generability"] = {"level": "GREEN", "reason": "one kick"}
    beats[4]["action_summary"] = "Bryce kicks the bucket over and shoves Andre back."
    by = _by_beat(_compile(cf.make_project(tmp_path / "p", beats_doc=beats)))
    assert by["B1"]["generability"] == {"level": "GREEN", "reason": "static wide", "source": "beat"}
    assert by["B3"]["generability"]["level"] == "RED"
    assert by["B5"]["generability"]["level"] == "AMBER"  # compiler lint bumps GREEN, never lowers a rating
    assert by["B5"]["generability"]["source"] == "beat+compiler-lint"
    assert "generability" not in by["B2"]


# ------------------------------------------------------------------------------- items 4/5: treatment_v1
def test_locked_off_treatment_makes_every_post_motion_static(tmp_path):
    beats = cf.beats()
    beats[0]["post_camera_motion"] = "push_in"
    manifest = _compile(cf.make_project(tmp_path / "p", treatment=True, beats_doc=beats))
    assert {s["post_camera_motion"] for s in manifest["shots"]} == {"static"}
    assert any(w.startswith("TREATMENT_POST_LOCKED (B1)") for w in manifest["coverage_warnings"])
    off = _compile(cf.make_project(tmp_path / "q", beats_doc=beats))
    assert {s["post_camera_motion"] for s in off["shots"]} != {"static"}


def test_climax_comes_from_the_treatment_curve(tmp_path):
    manifest = _compile(cf.make_project(tmp_path / "p", treatment=True))
    assert [s["beat_id"] for s in manifest["shots"] if s["is_climax_closeup"]] == ["B9", "B10"]


def test_without_treatment_md_the_old_heuristics_stay(tmp_path):
    a = _compile(cf.make_project(tmp_path / "p", treatment=True, with_treatment_md=False))
    b = _compile(cf.make_project(tmp_path / "q"))
    key = lambda m: [(s["is_climax_closeup"], s["post_camera_motion"]) for s in m["shots"]]  # noqa: E731
    assert key(a) == key(b)


def test_treatment_reader_json_and_markdown(tmp_path):
    (tmp_path / "treatment.md").write_text(
        "# T\n\n## Emotional curve\n- B3 rises\n\n```json\n"
        + json.dumps({"scenes": [{"function": "CLIMAX", "beat_range": "B7-B8"}],
                      "restraint_rules": ["Handheld only in the fight"]}) + "\n```\n", encoding="utf-8")
    t = cs.read_treatment(tmp_path)
    assert t["climax"] == ["B7-B8"] and t["locked_off"] is False
    (tmp_path / "treatment.md").write_text(cf.TREATMENT, encoding="utf-8")
    t = cs.read_treatment(tmp_path)
    assert t["climax"] == ["B9-B10"] and t["locked_off"] is True
    assert cs.read_treatment(tmp_path / "missing") == {}


# ------------------------------------------------------------------------------------ Codex review round 1 fixes
def test_first_ledger_state_on_the_changing_beat_is_not_the_start():
    bible = cf.bible(causal=True)
    bible["props_ledger"][0]["state_tracking"] = {"B5": "kicked over on its side, nails spilling"}
    res = cs.resolve(bible, cf.beats(), ScreenplayCompiler._match_window_key)
    b5 = res[4]
    assert "PROP_BUCKET" not in b5["state_in"]
    assert b5["state_out"]["PROP_BUCKET"].startswith("kicked over")
    assert b5["warnings"][0]["code"] == cs.STATE_FIRST_AT_CHANGE
    assert res[5]["state_in"]["PROP_BUCKET"].startswith("kicked over")


def test_action_fact_is_carried_even_when_the_opening_has_the_same_kind():
    shots = [
        {"shot_id": "S1", "order": 1, "beat_id": "B1", "chapter_id": "CH01", "location": "LOC_YARD",
         "characters_present": ["CHAR_ANDRE"], "opening_state": "Andre is dirty with dried dust.",
         "action_summary": "Andre falls in fresh mud.", "state_in": {}},
        {"shot_id": "S2", "order": 2, "beat_id": "B2", "chapter_id": "CH01", "location": "LOC_YARD",
         "characters_present": ["CHAR_ANDRE"], "action_summary": "Andre stands up.", "state_in": {}},
    ]
    on = tc.continuity_states(cf.bible(causal=True), [], shots)
    assert "dust" in on["S1"]["characters"]["CHAR_ANDRE"]["dirty"]
    assert "mud" in on["S2"]["characters"]["CHAR_ANDRE"]["dirty"]


def test_odd_inputs_keep_the_flag_off_paths_alive():
    assert cs.beat_generability({"generability": {"level": "RED", "reasons": 3}}, False)["reason"] == "3"
    bible = cf.bible()
    bible["world_rules"] = "legacy"
    shots = [{"shot_id": "S1", "order": 1, "beat_id": "B1", "chapter_id": "CH01", "location": "LOC_YARD",
              "characters_present": ["CHAR_ANDRE"], "action_summary": "Andre stands."}]
    assert "S1" in tc.continuity_states(bible, [], shots)
    assert cs.causal_enabled(bible) is False


def test_locked_off_in_markdown_prose_counts(tmp_path):
    (tmp_path / "treatment.md").write_text("# T\n\n## Restraint\n- Locked-off static tripod shots only.\n",
                                           encoding="utf-8")
    assert cs.read_treatment(tmp_path)["locked_off"] is True


def test_climax_window_matches_split_beats_of_letter_series_ids():
    match = ScreenplayCompiler._match_window_key
    for bid in ("BA05", "BA05__dp_listener", "BA05__st_a"):
        assert cs.in_windows(["BA05"], bid, "CH01", match), bid
    assert not cs.in_windows(["BA05"], "BA06__dp_x", "CH01", match)


# ------------------------------------------------------------------------------------ Codex review round 2 fixes
def test_state_verb_without_force_also_marks_the_first_entry_as_the_result():
    bible = cf.bible(causal=True)
    bible["props_ledger"][0]["state_tracking"] = {"B5": "tipped on its side"}
    beats = cf.beats()
    beats[4]["action_summary"] = "Bryce tips the bucket over."
    res = cs.resolve(bible, beats, ScreenplayCompiler._match_window_key)
    assert "PROP_BUCKET" not in res[4]["state_in"] and res[4]["warnings"][0]["code"] == cs.STATE_FIRST_AT_CHANGE
    assert cs.changes_object("Andre pushes open the wooden gate.")
    assert not cs.changes_object("Andre looks at the gate.")


def test_take_chaining_waits_for_the_end_state_of_a_prop_first_seen_in_its_changing_shot():
    bible = cf.bible(causal=True)
    bible["props_ledger"][0]["state_tracking"] = {"B1": "held in Andre's right hand"}
    shots = [
        {"shot_id": "S1", "order": 1, "beat_id": "B1", "chapter_id": "CH01", "location": "LOC_YARD",
         "characters_present": ["CHAR_ANDRE"], "action_summary": "Andre grabs the bucket.", "state_in": {}},
        {"shot_id": "S2", "order": 2, "beat_id": "B2", "chapter_id": "CH01", "location": "LOC_YARD",
         "characters_present": ["CHAR_ANDRE"], "action_summary": "Andre stands.",
         "state_in": {"PROP_BUCKET": "held in Andre's right hand"}},
    ]
    on = tc.continuity_states(bible, [], shots)
    assert "bucket of nails" not in on["S1"]["characters"]["CHAR_ANDRE"]["held_props"]
    assert "bucket of nails" in on["S2"]["characters"]["CHAR_ANDRE"]["held_props"]


def test_prop_insert_keeps_the_opening_state_when_it_names_the_prop(tmp_path):
    p = cf.make_project(tmp_path / "p", causal=True)
    manifest = _compile(p)
    b5 = _by_beat(manifest)["B5"]
    b5.update(kf_context="", cutaway_type="prop_insert")
    bible = json.loads((p / "story_bible.json").read_text(encoding="utf-8"))
    items = KeyframeComposer.plan_missing_scene_keyframes(bible, manifest, p)
    prompt = next(k.prompt for k in items if k.kf_id == b5["keyframe_key"])
    assert "Table-level macro" in prompt and "upright bucket of nails" in prompt


# ------------------------------------------------------------------------------------ Codex review round 3 fixes
def test_prop_insert_keeps_the_opening_state_next_to_other_starting_states(tmp_path):
    p = cf.make_project(tmp_path / "p", causal=True)
    manifest = _compile(p)
    b5 = _by_beat(manifest)["B5"]
    b5.update(kf_context="Starting state (first frame, before the action): a red cup: on the table.",
              cutaway_type="prop_insert")
    bible = json.loads((p / "story_bible.json").read_text(encoding="utf-8"))
    items = KeyframeComposer.plan_missing_scene_keyframes(bible, manifest, p)
    prompt = next(k.prompt for k in items if k.kf_id == b5["keyframe_key"])
    assert "Table-level macro" in prompt and "red cup" in prompt and "upright bucket of nails" in prompt


def test_a_state_verb_keeps_the_action_out_of_the_still():
    text, warn = cs.keyframe_context("", "Andre pushes open the wooden gate.", "", False)
    assert text == "" and warn == cs.CAUSAL_NO_OPENING_STATE


def test_take_chaining_defers_the_next_window_of_a_prop_first_seen_in_its_changing_shot():
    bible = cf.bible(causal=True)
    bible["props_ledger"][0]["state_tracking"] = {"B1": "held in Andre's right hand", "B2": "held in Bryce's right hand"}
    bryce = next(c["id"] for c in bible["characters"] if c.get("name") == "Bryce")
    base = {"chapter_id": "CH01", "location": "LOC_YARD", "characters_present": ["CHAR_ANDRE", bryce]}
    shots = [
        dict(base, shot_id="S1", order=1, beat_id="B1", action_summary="Andre grabs the bucket.", state_in={}),
        dict(base, shot_id="S2", order=2, beat_id="B2", action_summary="Bryce grabs the bucket from Andre.",
             state_in={"PROP_BUCKET": "held in Andre's right hand"}),
        dict(base, shot_id="S3", order=3, beat_id="B3", action_summary="Bryce stands.",
             state_in={"PROP_BUCKET": "held in Bryce's right hand"}),
    ]
    on = tc.continuity_states(bible, [], shots)
    assert "bucket of nails" in on["S2"]["characters"]["CHAR_ANDRE"]["held_props"]
    assert "bucket of nails" not in on["S2"]["characters"][bryce]["held_props"]
    assert "bucket of nails" in on["S3"]["characters"][bryce]["held_props"]


def test_conditional_locked_off_restraint_preserves_motivated_moves(tmp_path):
    p = cf.make_project(tmp_path / "p", causal=True, treatment=True)
    (p / "treatment.md").write_text(
        "# Treatment\n```json\n"
        + json.dumps({
            "climax_beats": ["B5"],
            "restraint_rules": [
                "no camera move without a motivating action (post camera motion stays off on locked-off shots)"
            ],
        })
        + "\n```\n",
        encoding="utf-8",
    )
    t = cs.read_treatment(p)
    assert t["locked_off"] is False and t["climax"] == ["B5"], t
    manifest = _compile(p)
    by_b = _by_beat(manifest)
    assert by_b["B5"]["is_climax_closeup"] is True
    assert any(s["post_camera_motion"] != "static" for s in manifest["shots"])


# ------------------------------------------------------------------------------------ followups-1127: gap-fill isolation & odd treatment
@pytest.mark.parametrize("cls,isolated", [
    ("establish", True),
    ("time", True),
    ("arrival", True),
    ("travel", True),
    ("bridge", True),
    ("movement", True),
    ("listener", False),
    ("onlooker", False),
    ("chain_step", False),
    ("prop_insert", False),
])
def test_effective_prop_beat_id_classifies_every_director_pass_fill_class(cls, isolated):
    from muse_studio.core import director_pass as dp

    at_anchor = {"listener", "onlooker", "chain_step", "prop_insert"}
    assert set(cs.GAP_FILL_CLASSES) | at_anchor == set(dp.FILL_PRIORITY)
    assert set(cs.GAP_FILL_CLASSES).isdisjoint(at_anchor)

    beat = {"beat_id": f"B5__dp_{cls}1", "director_pass": {"inserted": True, "class": cls}}
    expected = None if isolated else f"B5__dp_{cls}1"
    assert cs.effective_prop_beat_id(beat) == expected
    # explicit prop_source_beat_id always overrides, and non-inserted beats keep their beat_id
    assert cs.effective_prop_beat_id({**beat, "prop_source_beat_id": "B5"}) == "B5"
    assert cs.effective_prop_beat_id({"beat_id": f"B5__dp_{cls}1", "director_pass": {"inserted": False, "class": cls}}) == f"B5__dp_{cls}1"


def test_causal_resolve_and_compile_isolate_pre_anchor_fills_and_inherit_at_anchor_fills(tmp_path):
    bible = cf.bible(causal=True)
    # PROP_BUCKET changes at B5 ("kicked over on its side, nails spilling"); before B5 it is "upright beside the fence post"
    beats = cf.beats()[:6]
    # Insert every new pre-anchor class right before B5 and AT-anchor classes anchored on B5
    base_b5 = beats[4]

    def _fill(cls, action):
        return {
            "beat_id": f"B5__dp_{cls}1",
            "shot_id": f"S5__dp_{cls}1",
            "chapter_id": base_b5["chapter_id"],
            "scene_id": base_b5.get("scene_id", "SC01"),
            "location": base_b5["location"],
            "characters_present": ["CHAR_ANDRE"],
            "framing": "Wide Shot",
            "action_summary": action,
            "opening_state": "Andre stands near the fence, hands empty.",
            "director_pass": {"inserted": True, "class": cls, "anchor_beat_id": "B5"},
        }

    # Pre-anchor fills sit before B5: must carry pre-B5 state ("upright") and never trigger B5's "kicked over"
    pre_fills = [_fill(cls, f"Andre {cls} move.") for cls in ("establish", "time", "arrival", "travel", "bridge", "movement")]
    # AT-anchor fills sit after B5 (or on B5): inherit B5's prop window
    at_fills = [_fill(cls, f"The bucket in {cls} shot.") for cls in ("listener", "onlooker", "chain_step", "prop_insert")]
    seq = beats[:4] + pre_fills + [base_b5] + at_fills + beats[5:]
    p = cf.make_project(tmp_path / "p_fills", causal=True, beats_doc=seq)
    by = _by_beat(_compile(p))
    for cls in ("establish", "time", "arrival", "travel", "bridge", "movement"):
        shot = by[f"B5__dp_{cls}1"]
        assert shot["state_in"]["PROP_BUCKET"] == "upright beside the fence post", cls
        assert shot["state_out"]["PROP_BUCKET"] == "upright beside the fence post", cls
    assert by["B5"]["state_in"]["PROP_BUCKET"] == "upright beside the fence post"
    assert by["B5"]["state_out"]["PROP_BUCKET"].startswith("kicked over on its side")
    for cls in ("listener", "onlooker", "chain_step", "prop_insert"):
        shot = by[f"B5__dp_{cls}1"]
        assert shot["state_out"]["PROP_BUCKET"].startswith("kicked over on its side"), cls


def test_departure_travel_fill_preserves_anchor_restored_prop_state(tmp_path):
    """Departure travel fills (`location_graph.plan_trip` at='from') sit AFTER their anchor beat: a prop gone at B1
    and restored at B5 must stay restored on `B5__dp_travel1`, whereas pre-anchor `B5__dp_arrival1` still sees B1."""
    bible = cf.bible(causal=True)
    bible["props_ledger"][0]["state_tracking"] = {
        "B1": "gone, removed from the scene",
        "B5": "upright beside the fence post",
    }
    base_beats = cf.beats()[:6]
    b5 = base_beats[4]

    def _mk(cls):
        return {
            "beat_id": f"B5__dp_{cls}1", "shot_id": f"S5__dp_{cls}1",
            "chapter_id": b5["chapter_id"], "scene_id": b5.get("scene_id", "SC01"),
            "location": b5["location"], "characters_present": ["CHAR_ANDRE"],
            "framing": "Wide Shot", "action_summary": f"Andre {cls} shot.",
            "opening_state": "Andre stands near the fence, hands empty.",
            "director_pass": {"inserted": True, "class": cls, "anchor_beat_id": "B5"},
        }

    seq = base_beats[:4] + [_mk("arrival"), b5, _mk("travel")] + base_beats[5:]
    p = cf.make_project(tmp_path / "p_travel", causal=True, beats_doc=seq)
    (p / "story_bible.json").write_text(json.dumps(bible, indent=2), encoding="utf-8")
    by = _by_beat(_compile(p))
    # Pre-anchor arrival (before B5): still carries B1's gone state
    assert "no longer in the scene" in (by["B5__dp_arrival1"].get("prop_state_carried") or "")
    # Post-anchor departure travel (after B5): preserves B5's restored state, never stale B1 gone
    assert not (by["B5__dp_travel1"].get("prop_state_carried") or "")
    assert by["B5__dp_travel1"]["state_in"]["PROP_BUCKET"] == "upright beside the fence post"
    assert by["B5__dp_travel1"]["state_out"]["PROP_BUCKET"] == "upright beside the fence post"

    # Mirror case: prop leaves the scene AT B5 -> arrival (before B5) does not carry gone, travel (after B5) does
    bible2 = cf.bible(causal=True)
    bible2["props_ledger"][0]["state_tracking"] = {"B1": "upright", "B5": "gone, removed from the scene"}
    p2 = cf.make_project(tmp_path / "p_travel_gone", causal=True, beats_doc=seq)
    (p2 / "story_bible.json").write_text(json.dumps(bible2, indent=2), encoding="utf-8")
    by2 = _by_beat(_compile(p2))
    assert not (by2["B5__dp_arrival1"].get("prop_state_carried") or "")
    assert "no longer in the scene" in (by2["B5__dp_travel1"].get("prop_state_carried") or "")


def test_odd_treatment_structures_never_crash_read_treatment_or_read_grammar(tmp_path):
    odd = tmp_path / "odd_treat"
    odd.mkdir()
    for payload in (
        {"scenes": 7, "restraint_rules": 5, "climax_beats": 3, "emotional_curve": 9},
        {"scenes": [{"id": "SC01", "function": "CLIMAX", "beats": 7, "chapters": 2}],
         "emotional_curve": [{"note": "climax", "beats": 4}],
         "grammar": {"restraint_rules": 1, "bands": 7, "camera_rules": 3}},
        {"scenes": "not-a-list", "restraint_rules": "static tripod", "climax_beats": "B5"},
    ):
        (odd / "treatment.md").write_text(f"```json\n{json.dumps(payload)}\n```\n", encoding="utf-8")
        t = cs.read_treatment(odd)
        g = cs.read_grammar(odd)
        assert isinstance(t, dict) and isinstance(g, dict) and "scene_band" in g


