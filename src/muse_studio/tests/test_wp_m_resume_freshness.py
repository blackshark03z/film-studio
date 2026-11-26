"""WP-M (C12, L45): a resume reruns the director pass when the bible / blocking inputs changed, not only the source
beats. Offline: tmp_path only, never a real project."""

import copy
import json
import os

import pytest

from muse_studio.core import director_wiring as dw
from muse_studio.core import preprod as pp
from muse_studio.tests.test_director_pass_addressee import _bible, _monologue

CONTRACT = "addressee=Bryce; listener=OFFSCREEN_ANCHORED"


def _bible_with_marks(side="right", **rules):
    bible = _bible(blocking_v1=True, **rules)
    bible["scene_blocking"] = {"SC1": {"present": ["CHAR_ANDRE", "CHAR_BRYCE"],
                                       "marks": {"CHAR_BRYCE": {"side": side}, "CHAR_ANDRE": {"side": "left"}}}}
    return bible


def _project(tmp_path, bible, beats):
    P = tmp_path / "film"
    P.mkdir()
    (P / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    (P / "beats.json").write_text(json.dumps(beats), encoding="utf-8")
    return P


def _listener_texts(beats):
    return [b["action_summary"] for b in beats if (b.get("director_pass") or {}).get("class") == "listener"]


def test_edited_blocking_mark_is_stale_and_the_pass_reruns(tmp_path):
    beats = _monologue(CONTRACT)
    bible = _bible_with_marks("right")
    P = _project(tmp_path, bible, beats)
    first, info = dw.resolve(P, bible, beats)
    assert info["state"] == "built"
    assert _listener_texts(first) and all("from screen-right" in t for t in _listener_texts(first))
    assert dw.read_directed(P, beats, bible)[1] == "fresh"
    assert dw.resolve(P, bible, beats)[1] == {"state": "resumed"}

    moved = copy.deepcopy(bible)
    moved["scene_blocking"]["SC1"]["marks"]["CHAR_BRYCE"]["side"] = "left"
    assert dw.read_directed(P, beats, moved) == (None, "stale")
    second, info = dw.resolve(P, moved, beats)
    assert info["state"] == "rebuilt_stale"
    assert _listener_texts(second) and all("from screen-left" in t for t in _listener_texts(second))
    doc = json.loads((P / dw.DIRECTED_NAME).read_text(encoding="utf-8"))
    assert doc["inputs_sha256"] == dw.inputs_sha256(moved) != dw.inputs_sha256(bible)
    assert dw.read_directed(P, beats, moved)[1] == "fresh"   # rewritten: the next run resumes


def test_bible_fields_the_pass_reads_make_it_stale(tmp_path):
    beats = _monologue(CONTRACT)
    bible = _bible_with_marks()
    P = _project(tmp_path, bible, beats)
    dw.resolve(P, bible, beats)
    edits = {
        "location name": lambda b: b["locations"][0].update(name="Farm yard"),
        "character name": lambda b: b["characters"][0].update(name="Andre Quill"),
        "prop state": lambda b: b.setdefault("props_ledger", []).append(
            {"id": "PROP_PHONE", "name": "phone", "keywords": ["phone"], "state_tracking": {"B1": "raised"}}),
        "request_10s flag": lambda b: b["world_rules"].update(muse_request_10s=True),
        "blocking flag off": lambda b: b["world_rules"].update(blocking_v1=False),
        "axis_gaze (restage reads it too)": lambda b: b["characters"][0].update(axis_gaze="looking screen-left"),
        "scene present": lambda b: b["scene_blocking"]["SC1"].update(present=["CHAR_ANDRE"]),
        "mark side (a derived default may change)": lambda b: b["scene_blocking"]["SC1"]["marks"].pop("CHAR_BRYCE"),
    }
    for name, edit in edits.items():
        changed = copy.deepcopy(bible)
        edit(changed)
        assert dw.read_directed(P, beats, changed)[1] == "stale", name


def test_unrelated_bible_field_stays_fresh_and_nothing_is_rewritten(tmp_path):
    beats = _monologue(CONTRACT)
    bible = _bible_with_marks()
    P = _project(tmp_path, bible, beats)
    dw.resolve(P, bible, beats)
    before = (P / dw.DIRECTED_NAME).read_bytes()
    other = copy.deepcopy(bible)
    other["project_title"] = "Another title"
    other["characters"][0]["look_verbatim"] = "Andre wears a red hat."
    other["characters"][0]["anchor_image"] = "new.png"
    other["locations"][0]["look_verbatim"] = "A dusty farmyard with a fence."   # same as before: no change
    other["world_rules"]["treatment_v1"] = True
    other["must_show"] = ["the fence"]
    other["scene_blocking"]["SC1"]["notes"] = "Bryce stands by the gate."   # only present / mark sides are read
    other["scene_blocking"]["SC1"]["marks"]["CHAR_BRYCE"].update(depth="back", at="the gate")   # depth / at unread
    other["locations"][0]["set_facts"] = ["The gravel drive is screen-left."]                   # only shapes `at`
    assert dw.read_directed(P, beats, other)[1] == "fresh"
    assert dw.resolve(P, other, beats)[1] == {"state": "resumed"}
    assert (P / dw.DIRECTED_NAME).read_bytes() == before


def test_blocking_only_fields_are_ignored_while_blocking_is_off(tmp_path):
    beats = _monologue(CONTRACT)
    bible = _bible()   # no blocking_v1: the pass imports nothing from the marks
    P = _project(tmp_path, bible, beats)
    dw.resolve(P, bible, beats)
    other = copy.deepcopy(bible)
    other["scene_blocking"] = {"SC1": {"marks": {"CHAR_BRYCE": {"side": "left"}}}}
    other["locations"][0]["set_facts"] = ["The gravel drive is screen-left."]
    assert dw.read_directed(P, beats, other)[1] == "fresh"


def test_legacy_file_without_inputs_hash_is_stale_once_then_rewritten(tmp_path):
    beats = _monologue(CONTRACT)
    bible = _bible_with_marks()
    P = _project(tmp_path, bible, beats)
    dw.resolve(P, bible, beats)
    doc = json.loads((P / dw.DIRECTED_NAME).read_text(encoding="utf-8"))
    del doc["inputs_sha256"]
    (P / dw.DIRECTED_NAME).write_text(json.dumps(doc), encoding="utf-8")
    assert dw.read_directed(P, beats, bible) == (None, "stale")
    _, info = dw.resolve(P, bible, beats)
    assert info["state"] == "rebuilt_stale"
    assert json.loads((P / dw.DIRECTED_NAME).read_text(encoding="utf-8"))["inputs_sha256"] == dw.inputs_sha256(bible)
    assert dw.resolve(P, bible, beats)[1] == {"state": "resumed"}


def test_source_beat_change_is_still_stale(tmp_path):
    beats = _monologue(CONTRACT)
    bible = _bible_with_marks()
    P = _project(tmp_path, bible, beats)
    dw.resolve(P, bible, beats)
    changed = copy.deepcopy(beats)
    changed[1]["action_summary"] = "Andre speaks quietly."
    assert dw.read_directed(P, changed, bible) == (None, "stale")


def test_preflight_reports_pending_when_the_bible_changed_after_the_pass(tmp_path):
    beats = _monologue(CONTRACT)
    bible = _bible_with_marks(director_pass=True)
    P = _project(tmp_path, bible, beats)
    dw.resolve(P, bible, beats)
    assert not [e for e in dw.preflight_items(P, bible)[0] if "DIRECTOR_PASS_PENDING" in e["error"]]
    moved = copy.deepcopy(bible)
    moved["scene_blocking"]["SC1"]["marks"]["CHAR_BRYCE"]["side"] = "left"
    assert [e for e in dw.preflight_items(P, moved)[0] if "DIRECTOR_PASS_PENDING" in e["error"]]


# ------------------------------------------------------------------------------------------------ Codex BLOCK fixes


def _with_approved_fill(tmp_path, manifest, **rules):
    """A built project whose listener fill has an approved still; `manifest` False = no shots_manifest.json."""
    beats = _monologue(CONTRACT)
    for b in beats:   # Bryce is in the scene only through scene_blocking.present: removing it there drops the listener fill
        b["characters_present"] = [c for c in b.get("characters_present") or [] if c != "CHAR_BRYCE"]
    bible = _bible_with_marks("right", **rules)
    P = _project(tmp_path, bible, beats)
    first, _ = dw.resolve(P, bible, beats)
    fill = next(b for b in first if (b.get("director_pass") or {}).get("class") == "listener")
    kf = P / "assets" / "keyframes"
    kf.mkdir(parents=True)
    (kf / "keyframes_index.json").write_text(json.dumps({fill["shot_id"]: "s.png"}), encoding="utf-8")
    (kf / "s.png").write_bytes(b"x")
    if manifest:
        shots = [{"shot_id": b["shot_id"], "beat_id": b["beat_id"]} for b in first]
        (P / "shots_manifest.json").write_text(json.dumps({"shots": shots}), encoding="utf-8")
    return P, beats, bible, fill


def test_approved_fill_is_frozen_when_the_manifest_is_missing(tmp_path):
    P, beats, bible, fill = _with_approved_fill(tmp_path, manifest=False)
    assert fill["beat_id"] in dw.frozen_beat_ids(P, beats)


def test_rebuild_that_would_drop_an_approved_fill_is_refused_without_a_manifest(tmp_path):
    P, beats, bible, fill = _with_approved_fill(tmp_path, manifest=False)
    before = (P / dw.DIRECTED_NAME).read_bytes()
    gone = copy.deepcopy(bible)
    gone["scene_blocking"]["SC1"]["present"] = ["CHAR_ANDRE"]        # no listener in the scene: the fill would vanish
    with pytest.raises(dw.DirectorPassError, match="drops fill"):
        dw.resolve(P, gone, beats)
    assert (P / dw.DIRECTED_NAME).read_bytes() == before              # the approved fill is still on disk
    assert "drops fill" in json.loads((P / dw.REPORT_NAME).read_text(encoding="utf-8"))["error"]


def test_rebuild_keeps_the_approved_fill_verbatim_without_a_manifest(tmp_path):
    P, beats, bible, fill = _with_approved_fill(tmp_path, manifest=False)
    moved = copy.deepcopy(bible)
    moved["scene_blocking"]["SC1"]["marks"]["CHAR_BRYCE"]["side"] = "left"
    out, info = dw.resolve(P, moved, beats)
    assert info["state"] == "rebuilt_stale"
    kept = next(b for b in out if b["beat_id"] == fill["beat_id"])
    assert kept == fill and "from screen-right" in kept["action_summary"]   # the still was drawn for screen-right


def test_unreadable_directed_file_with_approved_stills_refuses_the_rebuild(tmp_path):
    P, beats, bible, fill = _with_approved_fill(tmp_path, manifest=False)
    (P / dw.DIRECTED_NAME).write_text('{"schema_version": 1, "beats": [', encoding="utf-8")   # cut mid-write
    moved = copy.deepcopy(bible)
    moved["scene_blocking"]["SC1"]["marks"]["CHAR_BRYCE"]["side"] = "left"
    with pytest.raises(dw.DirectorPassError, match="unreadable"):
        dw.resolve(P, moved, beats)
    assert (P / dw.DIRECTED_NAME).read_text(encoding="utf-8").endswith("[")   # nothing re-directed over it


def test_unreadable_directed_file_without_stills_is_rebuilt(tmp_path):
    beats = _monologue(CONTRACT)
    bible = _bible_with_marks()
    P = _project(tmp_path, bible, beats)
    (P / dw.DIRECTED_NAME).write_text("{", encoding="utf-8")
    _, info = dw.resolve(P, bible, beats)
    assert info["state"] == "built"
    assert dw.read_directed(P, beats, bible)[1] == "fresh"


def test_an_interrupted_write_leaves_the_old_directed_file_and_no_temp_file(tmp_path, monkeypatch):
    beats = _monologue(CONTRACT)
    bible = _bible_with_marks("right")
    P = _project(tmp_path, bible, beats)
    dw.resolve(P, bible, beats)
    before = (P / dw.DIRECTED_NAME).read_bytes()
    real = os.replace

    def cut(src, dst):
        if os.path.basename(dst) == dw.DIRECTED_NAME:
            raise OSError("power cut")
        return real(src, dst)

    monkeypatch.setattr(dw.os, "replace", cut)
    moved = copy.deepcopy(bible)
    moved["scene_blocking"]["SC1"]["marks"]["CHAR_BRYCE"]["side"] = "left"
    with pytest.raises(OSError):
        dw.resolve(P, moved, beats)
    assert (P / dw.DIRECTED_NAME).read_bytes() == before                     # old file intact and readable
    assert json.loads(before.decode("utf-8"))["beats"]
    assert not [p.name for p in P.iterdir() if p.name.endswith(".tmp")]
    assert dw.read_directed(P, beats, moved) == (None, "stale")              # the next run just rebuilds


def test_finish_does_not_resume_over_a_report_of_other_inputs(tmp_path, monkeypatch):
    from muse_studio.tests.test_director_wiring_invariants import _answers
    P = _answers(tmp_path)
    assert pp.finish(P)[0] == 0
    rep_path = P / dw.REPORT_NAME
    report = json.loads(rep_path.read_text(encoding="utf-8"))
    bible = json.loads((P / "story_bible.json").read_text(encoding="utf-8"))
    assert report["inputs_sha256"] == dw.inputs_sha256(bible)
    report["inputs_sha256"] = "report-of-another-bible"            # a cut left the report of bible B beside directed A
    rep_path.write_text(json.dumps(report), encoding="utf-8")
    calls = []
    real = dw.run_director_pass
    monkeypatch.setattr(dw, "run_director_pass", lambda *a, **k: calls.append(1) or real(*a, **k))
    code, rep = pp.finish(P)
    assert code == 0, rep.get("error")
    assert calls and rep["director_pass"].get("state") != "resumed"    # re-directed, not resumed over a foreign report
    assert json.loads(rep_path.read_text(encoding="utf-8"))["inputs_sha256"] == dw.inputs_sha256(bible)


# ------------------------------------------------------------------------------------------------ Codex round 2


def _gone(bible):
    g = copy.deepcopy(bible)
    g["scene_blocking"]["SC1"]["present"] = ["CHAR_ANDRE"]   # no listener in the scene: the fill would vanish
    return g


def test_fill_still_is_frozen_when_the_manifest_lists_only_source_shots(tmp_path):
    P, beats, bible, fill = _with_approved_fill(tmp_path, manifest=False)
    shots = [{"shot_id": b["shot_id"], "beat_id": b["beat_id"]} for b in beats if b.get("shot_id")]
    assert shots and all(s["beat_id"] != fill["beat_id"] for s in shots)
    (P / "shots_manifest.json").write_text(json.dumps({"shots": shots}), encoding="utf-8")
    assert fill["beat_id"] in dw.frozen_beat_ids(P, beats)
    with pytest.raises(dw.DirectorPassError, match="drops fill"):
        dw.resolve(P, _gone(bible), beats)


def test_fill_take_is_frozen_even_when_every_source_beat_has_a_still(tmp_path):
    P, beats, bible, fill = _with_approved_fill(tmp_path, manifest=False)
    kf = P / "assets" / "keyframes"
    ids = {b["shot_id"]: "s.png" for b in beats if b.get("shot_id")}        # every source beat has a still ...
    (kf / "keyframes_index.json").write_text(json.dumps(ids), encoding="utf-8")   # ... the fill has none, only a take
    (P / "qc_audit_report.json").write_text(json.dumps({"passed_clips": {fill["shot_id"]: "t.mp4"}}), encoding="utf-8")
    shots = [{"shot_id": b["shot_id"], "beat_id": b["beat_id"]} for b in beats if b.get("shot_id")]
    (P / "shots_manifest.json").write_text(json.dumps({"shots": shots}), encoding="utf-8")
    assert fill["beat_id"] in dw.frozen_beat_ids(P, beats)
    with pytest.raises(dw.DirectorPassError, match="drops fill"):
        dw.resolve(P, _gone(bible), beats)


def test_unmappable_take_still_freezes_the_fills_next_to_source_stills(tmp_path):
    P, beats, bible, fill = _with_approved_fill(tmp_path, manifest=False)
    (P / "qc_audit_report.json").write_text(json.dumps({"passed_clips": {"S999": "t.mp4"}}), encoding="utf-8")
    assert fill["beat_id"] in dw.frozen_beat_ids(P, beats)


def test_restoring_the_old_bible_after_a_refused_rebuild_clears_the_error_report(tmp_path):
    P, beats, bible, fill = _with_approved_fill(tmp_path, manifest=False, director_pass=True)
    with pytest.raises(dw.DirectorPassError):
        dw.resolve(P, _gone(bible), beats)
    assert dw.preflight_items(P, bible)[0]                                   # failed report is a blocker ...
    before = (P / dw.DIRECTED_NAME).read_bytes()
    out, info = dw.resolve(P, bible, beats)                                  # ... until the old bible compiles again
    assert info == {"state": "resumed"} and any(b["beat_id"] == fill["beat_id"] for b in out)
    assert (P / dw.DIRECTED_NAME).read_bytes() == before                     # the directed file is not touched
    rep = json.loads((P / dw.REPORT_NAME).read_text(encoding="utf-8"))
    assert "error" not in rep and rep["source_sha256"] == dw.beats_sha256(beats)
    assert rep["inputs_sha256"] == dw.inputs_sha256(bible) and rep["beats_after"] == len(out)
    assert dw.preflight_items(P, bible)[0] == []
    assert not [p.name for p in P.iterdir() if p.name.endswith(".tmp")]


def test_fill_with_its_own_still_by_beat_id_is_frozen_whatever_the_manifest_covers(tmp_path):
    P, beats, bible, fill = _with_approved_fill(tmp_path, manifest=False)
    kf = P / "assets" / "keyframes"
    (kf / "keyframes_index.json").write_text(json.dumps({fill["beat_id"]: "s.png"}), encoding="utf-8")   # key = beat id
    shots = [{"shot_id": b["shot_id"], "beat_id": b["beat_id"]} for b in beats if b.get("shot_id")]
    (P / "shots_manifest.json").write_text(json.dumps({"shots": shots}), encoding="utf-8")
    assert fill["beat_id"] in dw.frozen_beat_ids(P, beats)


def test_location_graph_is_hashed_only_when_its_flag_is_on():
    base = {"world_rules": {}, "location_graph": {"edges": [{"from": "LOC_A", "to": "LOC_B"}]}}
    other = {"world_rules": {}, "location_graph": {"edges": [{"from": "LOC_A", "to": "LOC_C"}]}}
    assert dw.inputs_sha256(base) == dw.inputs_sha256(other)          # flag off: the map is never read
    on = {**base, "world_rules": {"location_graph_v1": True}}
    on2 = {**other, "world_rules": {"location_graph_v1": True}}
    assert dw.inputs_sha256(on) != dw.inputs_sha256(on2)              # flag on: a map edit makes the file stale
    assert dw.inputs_sha256(on) != dw.inputs_sha256(base)
