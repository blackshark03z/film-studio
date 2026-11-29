"""WP D1 shot_design_v1: compile check (one position statement per character), opening written from the sent frame,
and rule-validated merges of one actor's consecutive silent beats."""
from __future__ import annotations

import copy
import json
from pathlib import Path

from PIL import Image

from muse_studio.core import shot_design as sd
from muse_studio.core import take_chaining as tc

BIBLE = {
    "world_rules": {sd.FLAG: True},
    "characters": [
        {"id": "ANDRE", "name": "Andre Quinn", "age": 44, "gender": "male", "look_verbatim": "tall"},
        {"id": "MOORE", "name": "Pastor Elton Moore", "age": 65, "gender": "male", "look_verbatim": "grey"},
    ],
}
MERGE_BIBLE = dict(BIBLE, world_rules={sd.FLAG: True, sd.MERGE_FLAG: True})
NAMES = {"ANDRE": ["Andre Quinn", "Andre", "Quinn"], "MOORE": ["Pastor Elton Moore", "Elton", "Moore", "Pastor"]}


# ------------------------------------------------------------------------------------------------ compile check
def test_contradiction_left_vs_right_found():
    p = ("Set layout lock: Andre stands in front of it at screen-right. "
         "[0-0.5s] Hold the exact opening state of image 1: Andre stands at screen-left by the door.")
    out = sd.contradictions(p, NAMES)
    assert out and out[0]["cid"] == "ANDRE" and set(out[0]["claims"]) == {"left", "right"}


def test_gaze_movement_and_prop_sides_are_not_claims():
    p = ("Andre stands at screen-right facing screen-left. Andre faces the heavy bag at screen-left. "
         "The heavy bag Andre has hung turns on its chain at screen-left. Andre walks from screen-right to screen-left. "
         "Andre lifts his eyes from the still bag at screen-left.")
    assert sd.contradictions(p, NAMES) == []
    assert [c["side"] for c in sd.position_claims(p, NAMES)] == ["right"]


def test_place_noun_keeps_the_claim():
    p = "Pastor Moore stands in the open barn doorway at screen-left. Moore waits at screen-right."
    assert sd.contradictions(p, NAMES)[0]["cid"] == "MOORE"


def test_only_the_first_side_after_a_name_is_its_position():
    p = ("Hold the exact opening state of image 1: Andre Quinn sits in the screen-right foreground with bent legs "
         "extending screen-left, a hanging porch swing screen-left background; a bench stands centre-left.")
    assert [c["side"] for c in sd.position_claims(p, NAMES)] == ["right"]
    two = "Moore stands screen-left, looking right, while Andre sits screen-right, a swing screen-left behind."
    assert [(c["cid"], c["side"]) for c in sd.position_claims(two, NAMES)] == [("MOORE", "left"), ("ANDRE", "right")]


def test_clause_without_a_prior_name_is_not_attributed():
    assert sd.position_claims("The bulb hangs at screen-right above Andre.", NAMES) == []


def test_strip_positions_drops_character_layout_and_whole_take_marks():
    p = ("Set layout lock: The bag hangs at screen-left; Andre stands at screen-right; The bulb hangs at screen-right. "
         "Subject: x. Blocking for the whole take: tall man on screen-right in the foreground. Every one of them "
         "stays on their mark and in frame; nobody else enters. [0-0.5s] Hold it.")
    out = sd._strip_positions(p, NAMES)
    assert "Andre stands" not in out and "The bag hangs at screen-left; The bulb hangs at screen-right." in out
    assert "Blocking for the whole take" not in out and sd.WHOLE_TAKE_LOCK in out


# ------------------------------------------------------------------------------------------------ openings
def _frame(tmp_path: Path, name="KF.png", color=(10, 20, 30)) -> Path:
    path = tmp_path / name
    Image.new("RGB", (32, 18), color).save(path)
    return path


def _manifest(frame: Path):
    prompt = ("Image 1 is the exact first frame of the shot. Set layout lock: Andre stands at screen-right. "
              "[0-0.5s] Hold the exact opening state of image 1: Andre stands at screen-right. [0.5-9.5s] Andre turns.")
    return {"shots": [{"shot_id": "S1", "characters_present": ["ANDRE"], "first_frame_path": str(frame),
                       "compiled_prompt": prompt}]}


def test_apply_uses_model_opening_only_for_the_same_frame(tmp_path):
    frame = _frame(tmp_path)
    text = "Andre stands at screen-left by the bench, facing screen-right, hands empty, mouth closed"
    res = sd.describe_openings(tmp_path, _manifest(frame), BIBLE, describer=lambda f, s, n: text, workers=1)
    assert res["described"] == ["S1"]
    m = _manifest(frame)
    out = sd.apply(tmp_path, BIBLE, m)
    p = m["shots"][0]["compiled_prompt"]
    assert out["opening_from_frame"] == ["S1"] and text in p and "Andre stands at screen-right" not in p
    assert m["shots"][0]["shot_design"]["opening_source"] == "model"
    assert sd.contradictions(p, NAMES) == []
    # the frame changed after it was described: the cached text is not used
    _frame(tmp_path, color=(200, 0, 0))
    m2 = _manifest(frame)
    out2 = sd.apply(tmp_path, BIBLE, m2)
    assert out2["opening_planned"] == ["S1"] and text not in m2["shots"][0]["compiled_prompt"]


def test_describe_openings_skips_cached_frames(tmp_path):
    frame = _frame(tmp_path)
    calls = []
    desc = lambda f, s, n: calls.append(1) or "Andre stands at screen-left, hands empty, mouth closed"  # noqa: E731
    sd.describe_openings(tmp_path, _manifest(frame), BIBLE, describer=desc, workers=1)
    sd.describe_openings(tmp_path, _manifest(frame), BIBLE, describer=desc, workers=1)
    assert len(calls) == 1


def _accept(tmp_path: Path, manifest) -> None:
    from muse_studio.core.design_check import render_fingerprint, resolve_paths

    (tmp_path / "shots_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    clip = tmp_path / "S1.mp4"
    clip.write_bytes(b"clip")
    shot = manifest["shots"][0]
    qc = {"passed_clips": {"S1": str(clip)},
          "render_fingerprints": {"S1": render_fingerprint(resolve_paths(tmp_path, shot), False)}}
    (tmp_path / "qc_audit_report.json").write_text(json.dumps(qc), encoding="utf-8")


def test_an_accepted_shot_keeps_its_opening_when_the_cache_fills_later(tmp_path):
    frame = _frame(tmp_path)
    sent = _manifest(frame)
    sd.apply(tmp_path, BIBLE, sent)   # no cache yet: planned opening
    assert sent["shots"][0]["shot_design"]["opening_source"] == "planned"
    _accept(tmp_path, sent)
    text = "Andre stands at screen-left by the bench, facing screen-right, hands empty, mouth closed"
    sd.describe_openings(tmp_path, _manifest(frame), BIBLE, describer=lambda f, s, n: text, workers=1)
    again = _manifest(frame)
    sd.apply(tmp_path, BIBLE, again)
    assert again["shots"][0]["compiled_prompt"] == sent["shots"][0]["compiled_prompt"]
    assert again["shots"][0]["shot_design"]["opening_source"] == "planned"
    # without the accepted take the filled cache is used
    (tmp_path / "qc_audit_report.json").unlink()
    fresh = _manifest(frame)
    sd.apply(tmp_path, BIBLE, fresh)
    assert text in fresh["shots"][0]["compiled_prompt"]


def test_an_accepted_model_opening_keeps_its_recorded_text(tmp_path):
    frame = _frame(tmp_path)
    first = "Andre stands at screen-left by the bench, facing screen-right, hands empty, mouth closed"
    sd.describe_openings(tmp_path, _manifest(frame), BIBLE, describer=lambda f, s, n: first, workers=1)
    sent = _manifest(frame)
    sd.apply(tmp_path, BIBLE, sent)
    _accept(tmp_path, sent)
    cache = json.loads((tmp_path / sd.OPENINGS_FILE).read_text(encoding="utf-8"))
    cache["shots"]["S1"]["text"] = "Andre sits on the bench at screen-left, hands in his lap, mouth closed"
    (tmp_path / sd.OPENINGS_FILE).write_text(json.dumps(cache), encoding="utf-8")
    again = _manifest(frame)
    sd.apply(tmp_path, BIBLE, again)
    assert again["shots"][0]["compiled_prompt"] == sent["shots"][0]["compiled_prompt"]


def test_a_new_first_frame_of_an_accepted_shot_uses_its_own_description(tmp_path):
    old_frame = _frame(tmp_path)
    sent = _manifest(old_frame)
    sd.apply(tmp_path, BIBLE, sent)   # planned opening on frame A, accepted
    _accept(tmp_path, sent)
    new_frame = _frame(tmp_path, name="KF_B.png", color=(90, 90, 90))
    text = "Andre stands at screen-left by the bench, facing screen-right, hands empty, mouth closed"
    sd.describe_openings(tmp_path, _manifest(new_frame), BIBLE, describer=lambda f, s, n: text, workers=1)
    again = _manifest(new_frame)
    sd.apply(tmp_path, BIBLE, again)
    assert text in again["shots"][0]["compiled_prompt"]
    assert again["shots"][0]["shot_design"]["opening_source"] == "model"


def test_report_and_a_cached_describe_do_not_rewrite_files(tmp_path):
    import os

    frame = _frame(tmp_path)
    desc = lambda f, s, n: "Andre stands at screen-left, hands empty, mouth closed"  # noqa: E731
    sd.describe_openings(tmp_path, _manifest(frame), BIBLE, describer=desc, workers=1)
    m = _manifest(frame)
    res = sd.apply(tmp_path, BIBLE, m)
    sd.report(tmp_path, BIBLE, m, {}, res)
    for name in (sd.REPORT_FILE, sd.OPENINGS_FILE):
        os.utime(tmp_path / name, ns=(10**9, 10**9))
    sd.describe_openings(tmp_path, _manifest(frame), BIBLE, describer=desc, workers=1)
    sd.report(tmp_path, BIBLE, m, {}, res)
    assert all((tmp_path / n).stat().st_mtime_ns == 10**9 for n in (sd.REPORT_FILE, sd.OPENINGS_FILE))


def test_continuity_states_drop_the_mark_under_the_flag():
    shot = {"shot_id": "S1", "order": 1, "beat_id": "B1", "chapter_id": "CH1", "location": "BARN",
            "characters_present": ["ANDRE"], "compiled_prompt": "x", "action_summary": "Andre waits.",
            "transition_in": "cut", "wardrobe_resolved": "grey hoodie",
            "blocking": {"in_frame": ["ANDRE"], "marks": {"ANDRE": {"side": "right", "depth": "front", "at": "the bulb"}}}}
    beats = [{"beat_id": "B1", "chapter_id": "CH1"}]
    base = {"world_rules": {tc.FLAG: True}, "characters": BIBLE["characters"],
            "locations": [{"id": "BARN", "name": "Barn", "look_verbatim": "An old barn."}]}
    on_bible = copy.deepcopy(base)
    on_bible["world_rules"]["shot_design_v1"] = True
    off = tc.continuity_states(base, beats, [copy.deepcopy(shot)])["S1"]["characters"]["ANDRE"]
    on = tc.continuity_states(on_bible, beats, [copy.deepcopy(shot)])["S1"]["characters"]["ANDRE"]
    assert "screen-right" in off.get("position", "") and "position" not in on


# ------------------------------------------------------------------------------------------------ merges
def beat(i, actor="ANDRE", **kw):
    b = {"shot_id": f"S{i:03d}", "beat_id": f"B{i:03d}", "scene_id": "SC1", "location": "BARN",
         "characters_present": [actor] if actor else [], "framing": "Wide Shot", "action_summary": f"Andre does {i}.",
         "opening_state": "", "narration": f"line {i}", "source_start_s": float(i), "source_end_s": float(i + 1),
         "segment_ids": [i], "prop_states": {}}
    b.update(kw)
    return b


def test_candidates_need_one_silent_actor_without_contact():
    beats = [beat(1), beat(2), beat(3, dialogue="We stay."), beat(4), beat(5, action_summary="Andre hugs Moore."),
             beat(6), beat(7), beat(8, actor=None), beat(9), beat(10, actor="MOORE"),
             beat(11), beat(12, director_pass={"inserted": True}), beat(13), beat(14, chapter_id="CH02")]
    assert sd.merge_candidates(beats) == [["S001", "S002"], ["S006", "S007"]]


def _group(beats, ids, actions=None, framing="Wide Shot"):
    by = {b["shot_id"]: b for b in beats}
    return {"beats": ids, "framing": framing, "actions": actions or [f"Andre does step {i}" for i in ids],
            "fingerprints": {i: sd._fingerprint(by[i]) for i in ids}}


def test_validate_group_rules():
    beats = [beat(i) for i in range(1, 6)]
    assert sd.validate_group(_group(beats, ["S001", "S002"]), beats) is None
    assert "3 actions > 2" in sd.validate_group(_group(beats, ["S001", "S002", "S003"]), beats)  # wide budget
    assert sd.validate_group(_group(beats, ["S001", "S002", "S003", "S004"]), beats)  # > 3
    assert sd.validate_group(_group(beats, ["S001", "S003"]), beats)  # not consecutive
    assert sd.validate_group(_group(beats, ["S001", "S002"], framing="Close-up"), beats)  # not the first's framing
    assert sd.validate_group(_group(beats, ["S001", "S002"], actions=['Andre says "no"', "Andre sits down"]), beats)
    carded = [beat(1, scene_card_overlay="Dawn"), beat(2, scene_card_overlay="Next morning")]
    assert "card" in sd.validate_group(_group(carded, ["S001", "S002"]), carded)
    voiced = [beat(1), beat(2, voiceover_text="He never came back.")]
    assert "voice-over" in sd.validate_group(_group(voiced, ["S001", "S002"]), voiced)
    jump = [beat(1), beat(2, transition_in="dissolve")]
    assert "time jump" in sd.validate_group(_group(jump, ["S001", "S002"]), jump)
    ms = [beat(1, framing="Medium Shot"), beat(2)]
    assert "2 actions > 1" in sd.validate_group(_group(ms, ["S001", "S002"], framing="Medium Shot"), ms)
    long_ = [beat(1), beat(2, duration_s=10)]  # 3.5 s + 8 s of kept screen time > the 8 s a wide holds
    assert "members keep 11.5 s > 8 s" in sd.validate_group(_group(long_, ["S001", "S002"]), long_)
    prop = [beat(1), beat(2, prop_states={"lamp": "lit"})]
    assert "story state" in sd.validate_group(_group(prop, ["S001", "S002"]), prop)
    g = _group(beats, ["S001", "S002"])
    beats[1]["action_summary"] = "changed"
    assert "changed" in sd.validate_group(g, beats)


def test_merge_beats_applies_valid_groups_only(tmp_path):
    beats = [beat(i) for i in range(1, 6)]
    plan = {"groups": [_group(beats, ["S001", "S002"]), _group(beats, ["S003", "S005"])]}
    (tmp_path / sd.PLAN_FILE).write_text(json.dumps(plan), encoding="utf-8")
    out, res = sd.merge_beats(tmp_path, copy.deepcopy(beats), MERGE_BIBLE)
    assert [b["shot_id"] for b in out] == ["S001", "S003", "S004", "S005"]
    head = out[0]
    assert head["merged_from"] == ["S001", "S002"] and head["duration_s"] == 10
    assert head["target_trim_duration_s"] == 7.0 and head["source_end_s"] == 3.0 and head["segment_ids"] == [1, 2]
    assert head["narration"] == "line 1 line 2" and "Then" in head["action_summary"]
    assert "scene_card_overlay" not in head
    assert res["applied"] == [["S001", "S002"]] and res["rejected"][0]["beats"] == ["S003", "S005"]


def test_merge_carries_a_later_members_card_to_the_head(tmp_path):
    beats = [beat(1), beat(2, scene_card_overlay="Holden Combat Academy")]
    (tmp_path / sd.PLAN_FILE).write_text(json.dumps({"groups": [_group(beats, ["S001", "S002"])]}), encoding="utf-8")
    out, _ = sd.merge_beats(tmp_path, copy.deepcopy(beats), MERGE_BIBLE)
    assert len(out) == 1 and out[0]["scene_card_overlay"] == "Holden Combat Academy"


def test_merge_beats_without_plan_is_identity(tmp_path):
    beats = [beat(i) for i in range(1, 4)]
    out, res = sd.merge_beats(tmp_path, copy.deepcopy(beats), MERGE_BIBLE)
    assert out == beats and res == {"applied": [], "rejected": []}


def test_merge_apply_needs_its_own_flag(tmp_path):
    """shot_design_v1 alone never merges, even with a valid plan on disk (merge apply is OFF until its defects are fixed)."""
    beats = [beat(i) for i in range(1, 4)]
    (tmp_path / sd.PLAN_FILE).write_text(json.dumps({"groups": [_group(beats, ["S001", "S002"])]}), encoding="utf-8")
    out, res = sd.merge_beats(tmp_path, copy.deepcopy(beats), BIBLE)
    assert out == beats and res == {"applied": [], "rejected": []}
    assert not sd.merge_enabled(BIBLE) and sd.merge_enabled(MERGE_BIBLE)
    assert not sd.merge_enabled({"world_rules": {sd.MERGE_FLAG: True}})


def test_plan_merges_keeps_only_valid_groups(tmp_path):
    beats = [beat(i) for i in range(1, 4)]
    reply = json.dumps({"groups": [{"beats": ["S001", "S002"], "framing": "Wide Shot",
                                    "actions": ["Andre lifts the bag", "Andre hangs it on the chain"], "why": "one"},
                                   {"beats": ["S002", "S003", "S001"], "actions": ["a long action", "b long action"]}]})
    seen = []
    doc = sd.plan_merges(tmp_path, beats, runner=lambda prompt: seen.append(prompt) or "noise " + reply)
    assert "silent:wide: usable 8 s per generation; up to 2 ordered action(s)" in seen[0]
    assert [g["beats"] for g in doc["groups"]] == [["S001", "S002"]] and len(doc["rejected"]) == 1
    assert json.loads((tmp_path / sd.PLAN_FILE).read_text(encoding="utf-8"))["groups"][0]["fingerprints"]


def test_compile_flag_off_never_calls_the_hooks_and_flag_on_merges(tmp_path, monkeypatch):
    from muse_studio.core.screenplay_compiler import ScreenplayCompiler

    bible = {"characters": [{"id": "A", "name": "Asha", "look_verbatim": "Asha wears an orange jacket.",
                             "anchor_image": "a.png"}],
             "locations": [{"id": "OFFICE", "look_verbatim": "A small room with a walnut desk."}]}
    beats = [{"beat_id": f"B{i}", "chapter_id": "CH01", "scene_id": "SC1", "location_id": "OFFICE",
              "location": "OFFICE", "action_summary": f"Asha does thing {i}.", "characters_present": ["A"],
              "framing": "Wide Shot"} for i in (1, 2, 3)]
    off, on, merge = tmp_path / "off", tmp_path / "on", tmp_path / "merge"
    rules = {off: None, on: {sd.FLAG: True}, merge: {sd.FLAG: True, sd.MERGE_FLAG: True}}
    for folder, flag in rules.items():
        folder.mkdir()
        b = dict(bible, world_rules=flag) if flag else dict(bible)
        (folder / "story_bible.json").write_text(json.dumps(b), encoding="utf-8")
        (folder / "beats.json").write_text(json.dumps(beats), encoding="utf-8")
    plan = {"groups": [{"beats": ["B1", "B2"], "framing": "Wide Shot",
                        "actions": ["Asha opens the drawer", "Asha takes out the key"],
                        "fingerprints": {i: sd._fingerprint(b) for i, b in (("B1", beats[0]), ("B2", beats[1]))}}]}
    (off / sd.PLAN_FILE).write_text(json.dumps(plan), encoding="utf-8")
    (on / sd.PLAN_FILE).write_text(json.dumps(plan), encoding="utf-8")
    (merge / sd.PLAN_FILE).write_text(json.dumps(plan), encoding="utf-8")
    boom = lambda *a, **k: (_ for _ in ()).throw(AssertionError("called with the flag off"))  # noqa: E731
    for name in ("merge_beats", "apply", "report"):
        monkeypatch.setattr(sd, name, boom)
    _, _, manifest_off = ScreenplayCompiler.compile_project_dir(off)
    monkeypatch.undo()
    assert len(manifest_off["shots"]) == 3 and all("shot_design" not in s for s in manifest_off["shots"])
    assert not (off / sd.REPORT_FILE).exists()
    _, _, manifest_on = ScreenplayCompiler.compile_project_dir(on)
    assert len(manifest_on["shots"]) == 3 and all("merged_from" not in s["shot_design"] for s in manifest_on["shots"])
    _, _, manifest_merge = ScreenplayCompiler.compile_project_dir(merge)
    assert len(manifest_merge["shots"]) == 2
    head = manifest_merge["shots"][0]
    assert head["shot_design"]["merged_from"] == ["B1", "B2"] and "Then Asha takes out the key" in head["compiled_prompt"]
    rep = json.loads((merge / sd.REPORT_FILE).read_text(encoding="utf-8"))
    assert rep["generations"] == 2 and rep["contradictions_total"] == 0
