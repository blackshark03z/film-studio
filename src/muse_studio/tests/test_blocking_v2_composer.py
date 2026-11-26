"""Blocking v2 in keyframe_composer (ships with blocking_v2_keyframe_composer.patch): reverse singles draw on the
reverse plate or fall back to the side crop with a warning; a wide group shot with 3+ in frame keeps 3 identity refs."""
from __future__ import annotations

import json

import blocking_fixture as fx
from muse_studio.core.keyframe_composer import KeyframeComposer

A, B, D, K = "CHAR_ANDRE", "CHAR_BRYCE", "CHAR_DEB", "CHAR_KID"


def _reverse_project(tmp_path, *, reverse_plate: bool):
    project = fx.make_project(tmp_path / "p", blocking=True)
    bible = json.loads((project / "story_bible.json").read_text(encoding="utf-8"))
    for loc in bible["locations"]:
        if loc["id"] == "LOC_YARD":
            loc["reverse_facts"] = ["A red barn door stands behind the yard"]
    (project / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    beats = json.loads((project / "beats.json").read_text(encoding="utf-8"))
    beats[3]["camera_side"] = "reverse"           # B4: Andre close-up
    (project / "beats.json").write_text(json.dumps(beats), encoding="utf-8")
    if reverse_plate:
        fx._noise_png(project / "assets" / "setups" / "LOC_YARD__reverse_plate.png", 77)
    _, doc = fx.digest(project)
    shot = next(s for s in doc["manifest"]["shots"] if s["beat_id"] == "B4")
    kf = next(k for k in doc["kf"] if k["id"] == shot["keyframe_key"])
    return shot, kf


def test_reverse_single_draws_on_the_reverse_plate(tmp_path):
    shot, kf = _reverse_project(tmp_path, reverse_plate=True)
    assert "LOC_YARD__reverse_plate.png" in kf["refs"]
    assert "A red barn door stands behind the yard" in kf["prompt"]
    assert not [w for w in KeyframeComposer.last_plan_warnings if w["code"] == "BLOCKING_REVERSE_PLATE_MISSING"]


def test_missing_reverse_plate_falls_back_to_the_side_crop_with_a_warning(tmp_path):
    shot, kf = _reverse_project(tmp_path, reverse_plate=False)
    assert any(r.startswith("LOC_YARD__side_right_") for r in kf["refs"])
    assert "red barn door" not in kf["prompt"]          # the side crop's facts, not the reverse ones
    ws = [w for w in KeyframeComposer.last_plan_warnings if w["code"] == "BLOCKING_REVERSE_PLATE_MISSING"]
    assert [(w["shot_id"], w["fallback"], w["reason"]) for w in ws] == [(shot["shot_id"], "side_right", "missing")]
    ps = [w for w in KeyframeComposer.last_plate_warnings if w["code"] == "BLOCKING_REVERSE_PLATE_MISSING"]
    assert [(w["shot_id"], w["location"]) for w in ps] == [(shot["shot_id"], "LOC_YARD")]


def test_fallback_still_is_flagged_once_the_reverse_plate_arrives(tmp_path):
    from muse_studio.core import plate_gate

    shot, _ = _reverse_project(tmp_path, reverse_plate=False)
    project = tmp_path / "p"
    kf_dir = project / "assets" / "keyframes"
    record = json.loads((kf_dir / plate_gate.REVERSE_FALLBACK_RECORD).read_text(encoding="utf-8"))
    assert record[shot["keyframe_key"]]["fallback"] == "side_right"
    still = kf_dir / f"{shot['keyframe_key']}.png"
    fx._noise_png(still, 5, size=(1280, 720))                     # the fallback still gets drawn
    _, doc = fx.digest(project)
    assert not [w for w in KeyframeComposer.last_plan_warnings if w["code"] == plate_gate.REVERSE_STILL_STALE]
    fx._noise_png(project / "assets" / "setups" / "LOC_YARD__reverse_plate.png", 77)   # reverse plate arrives
    _, doc = fx.digest(project)
    assert shot["keyframe_key"] not in [k["id"] for k in doc["kf"]]  # kept, never overwritten
    ws = [w for w in KeyframeComposer.last_plan_warnings if w["code"] == plate_gate.REVERSE_STILL_STALE]
    assert [(w["shot_id"], w["drawn_on"]) for w in ws] == [(shot["shot_id"], "side_right")]
    assert still.is_file()


def test_replan_on_the_reverse_plate_clears_the_fallback_record(tmp_path):
    from muse_studio.core import plate_gate

    shot, _ = _reverse_project(tmp_path, reverse_plate=False)
    project = tmp_path / "p"
    fx._noise_png(project / "assets" / "setups" / "LOC_YARD__reverse_plate.png", 77)   # before the still is drawn
    _, doc = fx.digest(project)
    kf = next(k for k in doc["kf"] if k["id"] == shot["keyframe_key"])
    assert "LOC_YARD__reverse_plate.png" in kf["refs"]
    record = json.loads((project / "assets" / "keyframes" / plate_gate.REVERSE_FALLBACK_RECORD).read_text("utf-8"))
    assert shot["keyframe_key"] not in record


def test_fallback_still_bound_by_shot_id_keeps_its_provenance(tmp_path):
    from muse_studio.core import plate_gate

    shot, _ = _reverse_project(tmp_path, reverse_plate=False)
    project = tmp_path / "p"
    kf_dir = project / "assets" / "keyframes"
    old = kf_dir / "old_fallback.png"
    fx._noise_png(old, 5, size=(1280, 720))
    index_path = kf_dir / "keyframes_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8")) if index_path.is_file() else {}
    index[shot["shot_id"]] = str(old)                               # promoted by shot id: wins in the compiler
    index_path.write_text(json.dumps(index), encoding="utf-8")
    fx._noise_png(project / "assets" / "setups" / "LOC_YARD__reverse_plate.png", 77)
    for _ in range(2):                                              # stays flagged on every replan
        fx.digest(project)
        ws = [w for w in KeyframeComposer.last_plan_warnings if w["code"] == plate_gate.REVERSE_STILL_STALE]
        assert [(w["bound_by"], w["still"]) for w in ws] == [("shot_id", str(old))]
    rec = json.loads((kf_dir / plate_gate.REVERSE_FALLBACK_RECORD).read_text(encoding="utf-8"))
    assert rec[shot["keyframe_key"]]["key_still"] == "reverse"
    assert old.is_file()


def test_group_wide_keeps_three_identity_refs(tmp_path):
    project = fx.make_project(tmp_path / "p", blocking=True)
    _, doc = fx.digest(project)
    shot = next(s for s in doc["manifest"]["shots"] if s["beat_id"] == "B11")   # 4 in frame
    kf = next(k for k in doc["kf"] if k["id"] == shot["keyframe_key"])
    anchors = {c["id"]: c["anchor_image"] for c in fx.CHARS}
    assert [r for r in kf["refs"] if r in anchors.values()] == [anchors[c] for c in shot["blocking"]["in_frame"][:3]]
    assert kf["prompt"].count("matches their identity reference") == 3
    drops = [w for w in KeyframeComposer.last_plan_warnings
             if w["code"] == "REF_CHARACTER_DROPPED" and w["shot_id"] == shot["shot_id"]]
    assert [(w["limit"], w["dropped"]) for w in drops] == [(3, shot["blocking"]["in_frame"][3:])]


def test_flag_off_keeps_two_refs(tmp_path):
    project = fx.make_project(tmp_path / "p")
    _, doc = fx.digest(project)
    assert all(w.get("limit", 2) == 2 for w in KeyframeComposer.last_plan_warnings)


def test_shared_kf_key_keeps_provenance_when_second_shot_binds_by_shot_id(tmp_path):
    from muse_studio.core import plate_gate

    project = fx.make_project(tmp_path / "p", blocking=True)
    beats = json.loads((project / "beats.json").read_text(encoding="utf-8"))
    # Duplicate B4 into B4b so two shots share the identical reverse keyframe_key
    b4 = dict(beats[3], camera_side="reverse")
    beats[3] = b4
    b4b = dict(b4, beat_id="B49", shot_id="S49")
    beats.insert(4, b4b)
    (project / "beats.json").write_text(json.dumps(beats), encoding="utf-8")
    _, doc = fx.digest(project)
    s1 = next(s for s in doc["manifest"]["shots"] if s["beat_id"] == "B4")
    s2 = next(s for s in doc["manifest"]["shots"] if s["beat_id"] == "B49")
    assert s1["keyframe_key"] == s2["keyframe_key"]

    kf_dir = project / "assets" / "keyframes"
    old = kf_dir / "old_s49_fallback.png"
    fx._noise_png(old, 13, size=(1280, 720))
    index_path = kf_dir / "keyframes_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8")) if index_path.is_file() else {}
    index[s2["shot_id"]] = str(old)   # S1 unbound, S2 bound by shot id
    index_path.write_text(json.dumps(index), encoding="utf-8")
    fx._noise_png(project / "assets" / "setups" / "LOC_YARD__reverse_plate.png", 77)

    fx.digest(project)
    rec = json.loads((kf_dir / plate_gate.REVERSE_FALLBACK_RECORD).read_text(encoding="utf-8"))
    assert rec[s1["keyframe_key"]]["key_still"] == "reverse"
    ws = [w for w in KeyframeComposer.last_plan_warnings if w["code"] == plate_gate.REVERSE_STILL_STALE]
    assert [(w["shot_id"], w["bound_by"], w["still"]) for w in ws] == [(s2["shot_id"], "shot_id", str(old))]


def test_bridge_two_shot_honours_blocking_marks_in_subject_and_ref_pack(tmp_path):
    from muse_studio.core.director_pass import DirectorPassConfig, run_director_pass

    project = fx.make_project(tmp_path / "p", blocking=True)
    bible = json.loads((project / "story_bible.json").read_text(encoding="utf-8"))
    bible["world_rules"]["ref_pack_v2"] = True
    # Flip scene marks opposite to default axis_gaze (Andre looks screen-left, Bryce looks screen-right):
    # put Andre on left and Bryce on right.
    bible["scene_blocking"] = {
        "SC1": {
            "present": [A, B],
            "marks": {
                A: {"side": "left", "depth": "front", "at": "the gravel drive"},
                B: {"side": "right", "depth": "front", "at": "the porch steps"},
            },
        }
    }
    (project / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    beats = [
        {"beat_id": "B1", "shot_id": "S1", "scene_id": "SC1", "chapter_id": "CH01", "location": "LOC_YARD",
         "characters_present": [A], "framing": "Medium Close-Up", "speaker": "Andre", "dialogue": "Stay off the porch.",
         "action_summary": "Andre speaks from the drive."},
        {"beat_id": "B2", "shot_id": "S2", "scene_id": "SC1", "chapter_id": "CH01", "location": "LOC_YARD",
         "characters_present": [B], "framing": "Medium Close-Up", "speaker": "Bryce", "dialogue": "Make me.",
         "action_summary": "Bryce answers from the steps."},
        {"beat_id": "B3", "shot_id": "S3", "scene_id": "SC1", "chapter_id": "CH01", "location": "LOC_YARD",
         "characters_present": [A], "framing": "Medium Close-Up", "speaker": "Andre", "dialogue": "Last warning.",
         "action_summary": "Andre does not blink."},
    ]
    directed = run_director_pass(beats, bible, DirectorPassConfig(adjust_framing=False, max_fill_ratio=2.0))["beats"]
    (project / "beats.json").write_text(json.dumps(directed), encoding="utf-8")
    _, doc = fx.digest(project)
    bridge = next(s for s in doc["manifest"]["shots"] if "bridge" in s["shot_id"])
    kf = next(k for k in doc["kf"] if k["id"] == bridge["keyframe_key"])
    p = kf["prompt"]
    andre_look = fx.CHARS[0]["look_verbatim"]
    bryce_look = fx.CHARS[1]["look_verbatim"]
    # Both the bridge action, the two-shot subject placement, and the ref_pack Image labels agree: Andre left, Bryce right
    assert "Andre on screen-left and Bryce on screen-right" in p, p
    assert f"Screen-left: {andre_look} (looking screen-right)" in p, p
    assert f"Screen-right: {bryce_look} (looking screen-left)" in p, p
    assert kf["refs"][:2] == ["andre.png", "bryce.png"], kf["refs"]
    assert "Image 1 is the screen-left character identity" in p, p
    assert "Image 2 is the screen-right character identity" in p, p


def test_causal_state_and_blocking_coexist_in_keyframe_prompt(tmp_path):
    project = fx.make_project(tmp_path / "p", blocking=True)
    bible = json.loads((project / "story_bible.json").read_text(encoding="utf-8"))
    bible["world_rules"]["causal_state_v1"] = True
    bible["world_rules"]["ref_pack_v2"] = True
    bible["props_ledger"] = [
        {"id": "PROP_BUCKET", "name": "bucket of nails", "keywords": ["bucket"],
         "state_tracking": {"B1": "standing upright beside the fence post", "B5": "kicked over on its side, nails spilled"}}
    ]
    (project / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    _, doc = fx.digest(project)
    s5 = next(s for s in doc["manifest"]["shots"] if s["beat_id"] == "B5")
    kf5 = next(k for k in doc["kf"] if k["id"] == s5["keyframe_key"])
    # Causal state keeps "kicked over / nails spilled" out of B5's still and keeps "standing upright" in Starting state,
    # while blocking v2 supplies the side-crop plate for Bryce (screen-left).
    assert "Starting state (first frame, before the action)" in kf5["prompt"], kf5["prompt"]
    assert "standing upright" in kf5["prompt"] and "nails spilled" not in kf5["prompt"], kf5["prompt"]
    assert any(r.startswith("LOC_YARD__side_left_") for r in kf5["refs"]), kf5["refs"]


