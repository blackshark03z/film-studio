"""S1 compiler fixes from the 2026-11-27 gap re-measure (docs/production/GAP_REMEASURE_20261127.md section 0).
Offline: compile_shots on in-memory bibles only."""
import copy

import blocking_fixture as fx
import pytest
from muse_studio.core.screenplay_compiler import ScreenplayCompiler

SILENT_MOUTH = "any mouth movement stays silent"
LIPS_CLOSED = "Lips remain completely closed"


def _silent_prompt(action, opening_state=None, flag=True):
    beat = {"beat_id": "B1", "chapter_id": "CH01", "location": "LOC_YARD", "scene_id": "S1",
            "characters_present": ["CHAR_ANDRE"], "framing": "Medium Shot", "action_summary": action}
    if opening_state:
        beat["opening_state"] = opening_state
    bible = fx.bible(extra_rules={"silent_mouth_v1": True}) if flag else fx.bible()
    shots = ScreenplayCompiler.compile_shots(bible, copy.deepcopy([beat]), strict_bible=False)["shots"]
    return shots[0]["compiled_prompt"]


# ---------------------------------------------------------------------------------- group 1: silent mouth (H19, N6, L39)
@pytest.mark.parametrize("action", [
    "Andre stares at the horizon, lips pressed together.",
    "Andre watches the road, no mouth movement.",
    "Andre stands with a closed-mouth smile.",
    "Andre does not open his mouth.",
    "Andre waits, jaw clenched.",
])
def test_a_held_or_negated_mouth_keeps_the_strict_lip_lock(action):
    prompt = _silent_prompt(action)
    assert LIPS_CLOSED in prompt and SILENT_MOUTH not in prompt


@pytest.mark.parametrize("action,opening", [
    ("Andre mouths a word to himself.", None),
    ("Andre waits.", "mouth open mid-breath"),
    ("Andre's jaw drops.", None),
    ("Andre whispers nothing, lips parting.", None),
])
def test_authored_mouth_movement_still_gets_the_silent_mouth_clause(action, opening):
    prompt = _silent_prompt(action, opening)
    assert SILENT_MOUTH in prompt and LIPS_CLOSED not in prompt


def test_flag_off_a_held_mouth_still_gets_the_legacy_silent_mouth_clause():
    prompt = _silent_prompt("Andre stares at the horizon, lips pressed together.", flag=False)
    assert SILENT_MOUTH in prompt and LIPS_CLOSED not in prompt


def test_beats_with_no_mouth_wording_are_unchanged():
    prompt = _silent_prompt("Andre walks to the fence and rests a hand on the post.")
    assert LIPS_CLOSED in prompt and SILENT_MOUTH not in prompt


# ---------------------------------------------------------------------------------- group 2: stale shot-id still (L71)
def _bound_project(tmp_path):
    import json

    from muse_studio.core import keyframe_bindings as kfb

    project = fx.make_project(tmp_path / "p", blocking=True)
    _, _, manifest = ScreenplayCompiler.compile_project_dir(project)
    shot = next(s for s in manifest["shots"] if s["beat_id"] == "B3")
    sid, key = shot["shot_id"], shot["keyframe_key"]
    kf_dir = project / "assets" / "keyframes"
    still = kf_dir / "old_still.png"
    fx._noise_png(still, 9)
    (kf_dir / "keyframes_index.json").write_text(json.dumps({sid: str(still)}), encoding="utf-8")
    return project, sid, key, str(still), kfb


def _shot_of(project, sid):
    _, _, manifest = ScreenplayCompiler.compile_project_dir(project)
    return next(s for s in manifest["shots"] if s["shot_id"] == sid)


def test_binding_stamped_with_the_current_key_is_bound_without_a_warning(tmp_path):
    project, sid, key, still, kfb = _bound_project(tmp_path)
    kfb.stamp(project, sid, key, still)
    shot = _shot_of(project, sid)
    assert shot["first_frame_path"] == still
    assert "BLOCKING_STILL_PREDATES" not in shot["blocking"]["warnings"]


def test_binding_stamped_with_another_key_is_not_bound_and_still_warns(tmp_path):
    project, sid, key, still, kfb = _bound_project(tmp_path)
    kfb.stamp(project, sid, key + "__older", still)
    shot = _shot_of(project, sid)
    assert shot["first_frame_path"] != still
    assert "BLOCKING_STILL_PREDATES" in shot["blocking"]["warnings"]


def test_stale_binding_yields_to_a_still_drawn_under_the_current_key(tmp_path):
    import json

    project, sid, key, still, kfb = _bound_project(tmp_path)
    kfb.stamp(project, sid, key + "__older", still)
    kf_dir = project / "assets" / "keyframes"
    fresh = kf_dir / "fresh_still.png"
    fx._noise_png(fresh, 3)
    (kf_dir / "keyframes_index.json").write_text(json.dumps({sid: still, key: str(fresh)}), encoding="utf-8")
    shot = _shot_of(project, sid)
    assert shot["first_frame_path"] == str(fresh)
    assert "BLOCKING_STILL_PREDATES" not in shot["blocking"]["warnings"]


def test_unstamped_binding_keeps_the_legacy_behaviour(tmp_path):
    project, sid, _, still, _ = _bound_project(tmp_path)
    shot = _shot_of(project, sid)
    assert shot["first_frame_path"] == still
    assert "BLOCKING_STILL_PREDATES" in shot["blocking"]["warnings"]


def test_stamp_current_adopts_the_compiled_key(tmp_path):
    project, sid, key, still, kfb = _bound_project(tmp_path)
    assert kfb.stamp_current(project) == {sid: key}
    assert kfb.status(kfb.load(project)[sid], still, key) == "current"
    assert kfb.status(kfb.load(project)[sid], still, key + "x") == "stale"
    assert kfb.status(None, still, key) == "unknown"


# ---------------------------------------------------------------------------------- group 5: prop location (Q09, N9, L32)
def _mug(**extra):
    return {"id": "PROP_MUG", "name": "Chipped mug", "description": "a chipped white kitchen mug",
            "keywords": ["mug"], "state_tracking": {"CH01": "steaming on the kitchen table"}, **extra}


def _prop_notes(prop, location):
    beat = {"beat_id": "B1", "chapter_id": "CH01", "location": location, "scene_id": "S1",
            "characters_present": ["CHAR_ANDRE"], "framing": "Medium Shot",
            "action_summary": "Andre walks to the fence and looks out."}
    bible = fx.bible()
    bible["props_ledger"] = [prop]
    shot = ScreenplayCompiler.compile_shots(bible, [beat], strict_bible=False)["shots"][0]
    return shot["compiled_prompt"]


def test_prop_without_locations_follows_its_chapter_window_everywhere_as_before():
    assert "steaming on the kitchen table" in _prop_notes(_mug(), "LOC_YARD")


def test_prop_limited_to_its_locations_does_not_leak_into_another_location():
    assert "steaming on the kitchen table" not in _prop_notes(_mug(locations=["LOC_KITCHEN"]), "LOC_YARD")
    assert "chipped white kitchen mug" not in _prop_notes(_mug(locations=["LOC_KITCHEN"]), "LOC_YARD")


def test_prop_limited_to_its_locations_still_applies_in_them():
    assert "steaming on the kitchen table" in _prop_notes(_mug(locations=["LOC_KITCHEN", "LOC_YARD"]), "LOC_YARD")


# ---------------------------------------------------------------------------------- group 11: treatment lock scope (F06, H04, N10)
@pytest.mark.parametrize("line", [
    "0-1: wide / medium wide, locked off, long takes (farm, kitchen).",
    "- Scene 3: static camera, the room holds still.",
    "In the finale the camera is locked off.",
    "This is not a static camera film.",
    "The film is not locked-off; the camera moves with intent.",
])
def test_scoped_or_negated_lock_line_is_not_a_film_wide_lock(tmp_path, line):
    from muse_studio.core import causal_state as cs

    (tmp_path / "treatment.md").write_text(f"# T\n\n## Grammar\n{line}\n", encoding="utf-8")
    assert cs.read_treatment(tmp_path, scoped=True)["locked_off"] is False
    assert cs.read_grammar(tmp_path, scoped=True)["locked_off"] is False


@pytest.mark.parametrize("line", [
    "Locked-off static tripod shots only.",
    "The camera never moves.",
    "- Static camera throughout.",
])
def test_a_real_global_lock_still_locks_when_scoped(tmp_path, line):
    from muse_studio.core import causal_state as cs

    (tmp_path / "treatment.md").write_text(f"# T\n\n## Restraint\n{line}\n", encoding="utf-8")
    assert cs.read_treatment(tmp_path, scoped=True)["locked_off"] is True


def test_flag_off_the_legacy_prose_lock_is_unchanged(tmp_path):
    from muse_studio.core import causal_state as cs

    (tmp_path / "treatment.md").write_text("# T\n\n0-1: wide, locked off, long takes.\n", encoding="utf-8")
    assert cs.read_treatment(tmp_path)["locked_off"] is True
    assert cs.read_treatment(tmp_path, scoped=False)["locked_off"] is True


def test_scope_flag_reads_world_rules():
    from muse_studio.core import causal_state as cs

    assert cs.scope_enabled(fx.bible()) is False
    assert cs.scope_enabled(fx.bible(extra_rules={"treatment_scope_v1": True})) is True


def _motions(tmp_path, name, scope):
    import causal_fixture as cf

    beats = cf.beats()
    beats[0]["post_camera_motion"] = "push_in"
    p = cf.make_project(tmp_path / name, treatment=True, beats_doc=beats, extra_rules={"treatment_scope_v1": True} if scope else None)
    (p / "treatment.md").write_text("# Treatment\n\n0-1: wide, locked off, long takes.\nThis is not a static camera film.\n",
                                    encoding="utf-8")
    _, _, manifest = ScreenplayCompiler.compile_project_dir(p)
    return {s["post_camera_motion"] for s in manifest["shots"]}


def test_scoped_flag_keeps_authored_motion_where_the_legacy_lock_made_everything_static(tmp_path):
    assert _motions(tmp_path, "off", scope=False) == {"static"}
    assert _motions(tmp_path, "on", scope=True) != {"static"}


# ---------------------------------------------------------------------------------- group 9: cast cap without a registry (H08, N11, L74)
def _wide_blk(**rules):
    beat = {"beat_id": "W1", "chapter_id": "CH01", "location": "LOC_YARD", "scene_id": "S1",
            "characters_present": ["CHAR_ANDRE", "CHAR_BRYCE", "CHAR_DEB", "CHAR_KID"], "framing": "Wide Shot",
            "action_summary": "They stand in the yard."}
    bible = fx.bible(blocking=True, extra_rules=rules or None)
    m = ScreenplayCompiler.compile_shots(bible, [copy.deepcopy(beat)], strict_bible=False)
    return m["shots"][0]["blocking"], m


def test_authored_cast_cap_trims_a_wide_without_any_capability_registry():
    blk, m = _wide_blk(max_cast_in_frame=3)
    assert len(blk["in_frame"]) == 3 and blk["cast_cap"] == 3 and len(blk["cast_dropped"]) == 1
    assert any(w.startswith("CAST_CAP_TRIMMED (") for w in m["coverage_warnings"])


def test_without_an_authored_cap_nothing_is_trimmed_as_before():
    blk, m = _wide_blk()
    assert len(blk["in_frame"]) == 4 and not blk.get("cast_dropped")
    assert not any(w.startswith("CAST_CAP_TRIMMED (") for w in m["coverage_warnings"])


@pytest.mark.parametrize("bad", [0, -1, True, "3", None, 2.5])
def test_a_malformed_authored_cap_is_ignored(bad):
    assert ScreenplayCompiler.routed_cast_cap(fx.bible(blocking=True, extra_rules={"max_cast_in_frame": bad})) is None


# ---------------------------------------------------------------------------------- group 13: wording lint (L43 AP1)
TEARS = "eyes glistening with tears, skin clean and unmarked"


def _eyes_manifest(action, opening=None, flag=True):
    beat = {"beat_id": "B1", "chapter_id": "CH01", "location": "LOC_YARD", "scene_id": "S1",
            "characters_present": ["CHAR_ANDRE"], "framing": "Medium Close-up", "action_summary": action}
    if opening:
        beat["opening_state"] = opening
    bible = fx.bible(extra_rules={"wording_lint_v1": True}) if flag else fx.bible()
    return ScreenplayCompiler.compile_shots(bible, [beat], strict_bible=False)


@pytest.mark.parametrize("action", [
    "Andre stares ahead, red eyes unblinking.",
    "Andre looks up with bloodshot eyes.",
    "His eyes are red as he turns away.",
    "Andre, red-rimmed eyes lowered, says nothing.",
])
def test_blood_like_eye_wording_becomes_the_tears_phrase(action):
    m = _eyes_manifest(action)
    prompt = m["shots"][0]["compiled_prompt"]
    assert TEARS in prompt
    assert not any(w in prompt.lower() for w in ("red eyes", "bloodshot", "eyes are red", "red-rimmed"))
    assert any(w.startswith("WORDING_REWRITTEN (B1)") for w in m["coverage_warnings"])


def test_opening_state_wording_is_linted_too():
    prompt = _eyes_manifest("Andre waits.", opening="red eyes, head bowed")["shots"][0]["compiled_prompt"]
    assert TEARS in prompt and "red eyes" not in prompt


def test_flag_off_the_wording_is_left_alone():
    m = _eyes_manifest("Andre stares ahead, red eyes unblinking.", flag=False)
    assert "red eyes" in m["shots"][0]["compiled_prompt"] and TEARS not in m["shots"][0]["compiled_prompt"]
    assert not any(w.startswith("WORDING_REWRITTEN") for w in m["coverage_warnings"])


def test_other_colour_wording_is_not_touched():
    m = _eyes_manifest("Andre has green eyes and a red jacket; a red door behind him.")
    assert TEARS not in m["shots"][0]["compiled_prompt"]
    assert not any(w.startswith("WORDING_REWRITTEN") for w in m["coverage_warnings"])


# ---------------------------------------------------------------------------------- Codex round 1 follow-ups
@pytest.mark.parametrize("line", [
    "Locked-off static camera in every scene.",
    "1: Locked-off static tripod shots only.",
    "Static camera in all scenes.",
    "Each scene is shot locked off.",
])
def test_a_universal_or_numbered_lock_stays_global_when_scoped(tmp_path, line):
    from muse_studio.core import causal_state as cs

    (tmp_path / "treatment.md").write_text(f"# T\n\n## Restraint\n{line}\n", encoding="utf-8")
    assert cs.read_treatment(tmp_path, scoped=True)["locked_off"] is True


@pytest.mark.parametrize("line", ["The camera is never locked-off.", "The camera is never static.",
                                  "The film is never a locked-off film."])
def test_never_locked_off_does_not_lock_when_scoped(tmp_path, line):
    from muse_studio.core import causal_state as cs

    (tmp_path / "treatment.md").write_text(f"# T\n\n## Grammar\n{line}\n", encoding="utf-8")
    assert cs.read_treatment(tmp_path, scoped=True)["locked_off"] is False


@pytest.mark.parametrize("action", [
    "Andre's lips still move as he reads the letter.",
    "Andre never stops mouthing the words.",
    "Andre does not stop mouthing the prayer.",
])
def test_affirmative_mouth_phrases_are_not_stripped(action):
    prompt = _silent_prompt(action)
    assert SILENT_MOUTH in prompt and LIPS_CLOSED not in prompt


def test_a_stale_sidecar_is_honoured_with_blocking_off(tmp_path):
    import json

    from muse_studio.core import keyframe_bindings as kfb

    project = fx.make_project(tmp_path / "p", blocking=False)
    _, _, manifest = ScreenplayCompiler.compile_project_dir(project)
    shot = next(s for s in manifest["shots"] if s["beat_id"] == "B3")
    sid, key = shot["shot_id"], shot["keyframe_key"]
    kf_dir = project / "assets" / "keyframes"
    still = kf_dir / "old_still.png"
    fx._noise_png(still, 9)
    (kf_dir / "keyframes_index.json").write_text(json.dumps({sid: str(still)}), encoding="utf-8")
    assert next(s for s in ScreenplayCompiler.compile_project_dir(project)[2]["shots"]
                if s["shot_id"] == sid)["first_frame_path"] == str(still)   # unstamped: legacy
    kfb.stamp(project, sid, key + "__older", str(still))
    again = next(s for s in ScreenplayCompiler.compile_project_dir(project)[2]["shots"] if s["shot_id"] == sid)
    assert again["first_frame_path"] != str(still)


def test_prop_locations_also_gate_the_carried_gone_state():
    mug = _mug(locations=["LOC_YARD"], state_tracking={"B1": "carried out of the scene"})

    def carried(prop, loc):
        beats = [{"beat_id": "B1", "chapter_id": "CH01", "location": "LOC_YARD", "scene_id": "S1",
                  "characters_present": ["CHAR_ANDRE"], "framing": "Medium Shot", "action_summary": "Andre leaves."},
                 {"beat_id": "B2", "chapter_id": "CH01", "location": loc, "scene_id": "S2",
                  "characters_present": ["CHAR_ANDRE"], "framing": "Medium Shot", "action_summary": "Andre waits."}]
        bible = fx.bible()
        bible["props_ledger"] = [prop]
        return ScreenplayCompiler.compile_shots(bible, beats, strict_bible=False)["shots"][1]

    assert "prop_state_carried" in carried(_mug(state_tracking={"B1": "carried out of the scene"}), "LOC_GYM")
    assert "prop_state_carried" not in carried(mug, "LOC_GYM")
    assert "prop_state_carried" in carried(mug, "LOC_YARD")
