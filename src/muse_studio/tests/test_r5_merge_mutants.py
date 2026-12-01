"""WP R5 step 8, Codex r2 H1/H2/H3/H4/H6/M8: one test per merge fix that fails when that fix is disabled (a verifier
showed the step-8 suite stayed green under each mutant). Flag world_rules.preprod_patch_per_beat_v1 on throughout."""
from __future__ import annotations

import copy
import json
from pathlib import Path

from muse_studio.core import preprod_review as rv
from muse_studio.tests.test_r5_patch_per_beat import (
    BASE_OS, BOTH, EYES, JAW, TOWEL, _answer_merge, _load, _merge_task, _review_project, _rows, _tpr)

T = " Behind them " + TOWEL + "."
JAW_T, EYES_T, BOTH_T = JAW + T, EYES + T, BOTH + T


def _row(bid, value, text="the opening reads wrong", cls="ACTION_OPENING_STATE_MISMATCH"):
    return {"beat_id": bid, "severity": "HARD", "class": cls, "finding": text,
            "patch": value if isinstance(value, dict) else {"opening_state": value}}


def _towel_project(tmp_path, s1=False, on=()):
    """The step-8 review project with must_show = [TOWEL], shown only by the beats in `on` (opening_state)."""
    P = _review_project(tmp_path, s1=s1)
    beats = _load(P, "beats.json")
    for b in beats:
        if b["beat_id"] in on:
            b["opening_state"] = BASE_OS + T
    (P / "beats.json").write_text(json.dumps(beats), encoding="utf-8")
    bible = _load(P, "story_bible.json")
    bible["must_show"] = [{"what": TOWEL, "chapter_id": "CH01"}]
    (P / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    rv.review_prepare(P)
    return P


def _answers(P, continuity, generability):
    return _tpr._write_lens_answers(P, {("continuity", "CH01"): continuity, ("generability", "CH01"): generability})


def _towel_shown(P):
    return [b["beat_id"] for b in _load(P, "beats.json") if TOWEL in str(b.get("opening_state"))]


def _seed_applied(P, keys):
    rv.review_dir(P).mkdir(parents=True, exist_ok=True)
    (rv.review_dir(P) / rv.APPLIED_FILE).write_text(json.dumps({"applied": list(keys)}), encoding="utf-8")


def test_h1_a_merge_is_judged_on_the_film_the_lens_gate_accepted(tmp_path):
    """Codex r2 H1: a non-group patch on B002 drops the towel because the group's lens value put it on B001. The merge
    that leaves it out is judged on that film (towel only on B001), not on the beats before review (towel on B002)."""
    P = _towel_project(tmp_path, on=("B002",))
    _answers(P, [_row("B001", JAW_T, "the jaw is not set"), _row("B002", BASE_OS, "too much in frame", "CLUTTER")],
             [_row("B001", EYES_T, "the eyes read blank")])
    task, _, labels = _merge_task(rv.review_gate(P)[1])
    _answer_merge(task, {"opening_state": BOTH}, sorted(labels.values()))
    code, rep = rv.review_gate(P)
    assert code == rv.EXIT_REVIEW_WAITING, (code, rep.get("summary"))
    assert any("MUST_SHOW_DROPPED" in e for e in rep["merge"]["tasks"][0]["rejected"])
    assert _towel_shown(P) == ["B002"]


def test_h2_two_merges_at_the_cap_are_judged_on_each_others_lens_value(tmp_path):
    """Codex r2 H2: B003 drops the towel (non-group) while B001 and B002 each get it from a lens value; both merges hit
    the cap. B001's first patch passes only because B002's lens value shows the towel, so B002 must keep it: the
    fallback of B002 is judged on the film with B001's choice, and its first patch (no towel) is refused."""
    P = _towel_project(tmp_path, on=("B003",))
    _answers(P, [_row("B001", JAW, "b1 jaw"), _row("B002", EYES, "b2 eyes")],
             [_row("B001", JAW_T, "b1 towel"), _row("B002", EYES_T, "b2 towel"),
              _row("B003", BASE_OS, "too much in frame", "CLUTTER")])
    code, rep = rv.review_gate(P)
    tasks = rep["merge"]["tasks"]
    assert code == rv.EXIT_REVIEW_WAITING and len(tasks) == 2
    for _ in range(rv.MERGE_MAX_REJECTS):
        for t in tasks:
            bid = Path(t["task"]).name.split("_")[2]
            Path(t["answer"]).write_text(json.dumps({"beat_id": bid, "values": {"action_summary": "Andre waits."},
                                                     "fixes": ["F1"]}), encoding="utf-8")   # wrong field
        code, rep = rv.review_gate(P)
    assert code == rv.EXIT_REVIEW_OPEN, rep["summary"]
    beats = {b["beat_id"]: b["opening_state"] for b in _load(P, "beats.json")}
    assert (beats["B001"], beats["B002"], beats["B003"]) == (JAW, EYES_T, BASE_OS), beats
    assert _towel_shown(P) == ["B002"]
    st = {r["finding"]: r["status"] for r in rep["findings"] if r.get("source") in rv.LENSES}
    assert st == {"b1 jaw": "fixed", "b1 towel": "open", "b2 eyes": "open", "b2 towel": "fixed",
                  "too much in frame": "fixed"}, st


def test_h3_a_refused_patch_never_counts_in_the_lens_gate(tmp_path):
    """Codex r2 H3 (S1 on): a patch an earlier review refused is never written, so the lens gate does not judge the film
    with it: B002 dropping the towel is rejected though the refused B001 patch would show it."""
    P = _towel_project(tmp_path, s1=True, on=("B002",))
    refused = _row("B001", JAW_T, "the jaw is not set")
    _seed_applied(P, ["refused:" + rv._patch_key("continuity", refused)])
    _answers(P, [refused, _row("B002", BASE_OS, "too much in frame", "CLUTTER")], [])
    code, rep = rv.review_gate(P)
    errs = [e for v in rep["lens_answers"]["rejected"].values() for e in v]
    assert code == rv.EXIT_REVIEW_REJECTED, (code, rep.get("summary"))
    assert any("MUST_SHOW_DROPPED on B002" in e for e in errs), errs
    assert _towel_shown(P) == ["B002"]


def test_h4_a_merge_record_whose_group_changed_is_dropped_and_judged_again(tmp_path):
    """Codex r2 H4: after the merge wrote BOTH+towel, the generability finding loses its patch. The record no longer
    matches the group, so the remaining continuity patch (no towel) goes through the lens gate on the merged beat and
    is rejected, never written unjudged."""
    P = _towel_project(tmp_path)
    jaw = _row("B001", JAW, "the jaw is not set")
    _answers(P, [jaw], [_row("B001", EYES_T, "the eyes read blank")])
    task, _, labels = _merge_task(rv.review_gate(P)[1])
    _answer_merge(task, {"opening_state": BOTH_T}, sorted(labels.values()))
    code, rep = rv.review_gate(P)
    assert code in (0, rv.EXIT_REVIEW_OPEN) and _towel_shown(P) == ["B001"], rep.get("summary")
    _answers(P, [jaw], [{**_row("B001", EYES_T, "the eyes read blank"), "patch": None}])
    code, rep = rv.review_gate(P)
    errs = [e for v in rep["lens_answers"]["rejected"].values() for e in v]
    assert code == rv.EXIT_REVIEW_REJECTED, (code, rep.get("summary"))
    assert any("MUST_SHOW_DROPPED on B001" in e for e in errs), errs
    assert _towel_shown(P) == ["B001"]


def test_h6_a_row_closed_on_a_merged_beat_reopens_when_the_merge_overwrote_its_patch(tmp_path):
    """Codex r2 H6 (S1 on): a refused patch the beat matches reads fixed in _apply_patches; the merge then writes BOTH
    over that field, so the row reopens with the lost-patch note."""
    P = _review_project(tmp_path, s1=True)
    old = _row("B001", BASE_OS, "the opening must stay plain", "OPENING_STATE_CLUTTER")
    _seed_applied(P, ["refused:" + rv._patch_key("continuity", old)])
    _answers(P, [old, _row("B001", JAW, "the jaw is not set")], [_row("B001", EYES, "the eyes read blank")])
    task, _, labels = _merge_task(rv.review_gate(P)[1])
    _answer_merge(task, {"opening_state": BOTH}, sorted(labels.values()))
    code, rep = rv.review_gate(P)
    assert _load(P, "beats.json")[0]["opening_state"] == BOTH
    rows = {r["finding"]: r for r in rep["findings"] if r.get("source") in rv.LENSES}
    assert rows["the opening must stay plain"]["status"] == "open", rows["the opening must stay plain"]
    assert rows["the opening must stay plain"]["note"] == rv._LOST_NOTE
    assert code == rv.EXIT_REVIEW_OPEN


B5_OS = "Andre stands alone, hands empty, mouth closed."
B5_JAW, B5_EYES, B5_BOTH = (B5_OS[:-len("mouth closed.")] + x for x in
                            ("jaw set.", "eyes narrowed.", "jaw set, eyes narrowed."))


def test_m8_the_speaker_auto_fix_after_a_merge_keeps_the_rerun_idempotent(tmp_path):
    """Codex r2 M8: B005's speaker (Bryce) is missing from the cast; the merge keeps characters_present=[Andre], the
    speaker auto-fix then adds Bryce. A rerun reuses the record: no lens reject, same beat, same statuses."""
    P = _review_project(tmp_path)
    beats = _load(P, "beats.json")
    b5 = next(b for b in beats if b["beat_id"] == "B005")
    assert b5["speaker"] == "Bryce Holden"
    b5.update(characters_present=["CHAR_ANDRE"], opening_state=B5_OS)
    (P / "beats.json").write_text(json.dumps(beats), encoding="utf-8")
    rv.review_prepare(P)
    _answers(P, [_row("B005", {"characters_present": ["CHAR_ANDRE"], "opening_state": B5_JAW}, "the jaw is not set")],
             [_row("B005", B5_EYES, "the eyes read blank")])
    code, rep = rv.review_gate(P)
    assert code == rv.EXIT_REVIEW_WAITING, rep.get("lens_answers")
    task, _, labels = _merge_task(rep)
    Path(task["answer"]).write_text(json.dumps({"beat_id": "B005", "values": {"opening_state": B5_BOTH},
                                                "fixes": sorted(labels.values())}), encoding="utf-8")
    code, rep = rv.review_gate(P)
    assert code in (0, rv.EXIT_REVIEW_OPEN) and "merge" not in rep, rep.get("merge")
    b5 = next(b for b in _load(P, "beats.json") if b["beat_id"] == "B005")
    assert b5["opening_state"] == B5_BOTH and b5["characters_present"] == ["CHAR_ANDRE", "CHAR_BRYCE"]
    assert any(a["beat_id"] == "B005" for a in rep["auto_fixes"]), rep["auto_fixes"]
    before = (P / "beats.json").read_text(encoding="utf-8")
    statuses = {k: r["status"] for k, r in _rows(rep).items()}
    code2, rep2 = rv.review_gate(P)
    assert not rep2["lens_answers"]["rejected"], rep2["lens_answers"]["rejected"]
    assert code2 == code and "merge" not in rep2
    assert (P / "beats.json").read_text(encoding="utf-8") == before
    assert {k: r["status"] for k, r in _rows(rep2).items()} == statuses == {"continuity": "fixed",
                                                                             "generability": "fixed"}


def test_m8_a_first_merge_write_narrows_the_cast(tmp_path):
    """Verifier M8 follow-up: only a reused record keeps a grown cast. A first write of a merged characters_present
    that drops a character writes it (beat [a, b, c], merge [a, b] -> [a, b]), so the fixed row is true."""
    rv.review_dir(tmp_path).mkdir(parents=True, exist_ok=True)
    (rv.review_dir(tmp_path) / rv.MERGE_STATE).write_text(json.dumps({"beats": {}}), encoding="utf-8")
    beat = {"beat_id": "B001", "characters_present": ["a", "b", "c"], "opening_state": "x"}
    f1 = {"beat_id": "B001", "class": "PRESENCE", "severity": "HARD", "finding": "c is not here",
          "patch": {"characters_present": ["a", "b"]}}
    f2 = {"beat_id": "B001", "class": "CAST", "severity": "HARD", "finding": "b gone",
          "patch": {"characters_present": ["a", "c"]}}
    answers = [{"lens": "continuity", "findings": [f1]}, {"lens": "generability", "findings": [f2]}]
    rows = [dict(rv._lens_row("continuity", f1)), dict(rv._lens_row("generability", f2))]
    cand = {"characters_present": ["a", "b"]}
    res = {"source": "merge", "candidate": cand, "fixes": ["F1"], "fixed_keys": [rv._patch_key("continuity", f1)],
           "keys": [], "fields": ["characters_present"]}
    merge = {"groups": [{"beat_id": "B001", "fields": ["characters_present"],
                         "members": [("F1", "continuity", f1), ("F2", "generability", f2)], "resolved": res}]}
    rv._apply_merges(tmp_path, [beat], answers, merge, rows, {"B001": copy.deepcopy(beat)}, s1=False)
    assert beat["characters_present"] == ["a", "b"]
    assert rows[0]["status"] == "fixed" and rows[0]["patch"] == cand and rows[0]["no_change"] is False
    assert rows[1]["status"] == "open"
