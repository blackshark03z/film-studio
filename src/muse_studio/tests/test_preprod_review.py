"""Pre-production review gate (core/preprod_review.py): code checks, lens tasks, answer validation, one fix round,
exit codes, CLI flow. Offline: tmp_path only, no provider, no browser."""

import json
import re
from pathlib import Path

import pytest

from muse_studio.core import preprod as pp
from muse_studio.core import preprod_review as rv
from muse_studio.core.screenplay_compiler import ScreenplayCompiler
from muse_studio.tests.test_preprod_fast import _bible, _good_beats, _write


# ------------------------------------------------------------------------------------------------ fixtures
def _finished(tmp_path):
    """A project that went through prepare -> fake agents -> finish."""
    P = tmp_path / "proj"
    pp.prepare(P, _write(tmp_path))
    segs = json.loads((P / "preprod" / "segments.json").read_text(encoding="utf-8"))
    man = json.loads((P / "preprod" / "manifest.json").read_text(encoding="utf-8"))
    chunks = {c["chunk_id"]: c for c in man["chunks"]}
    build = _good_beats(segs)
    bible = _bible()
    bible["must_show"] = [{"what": "Andre and Bryce face each other in the ring", "chapter_id": "CH01"}]

    def fake_llm(prompt):
        if "story bible for" in prompt:
            return json.dumps(bible)
        cid = re.search(r"beats for (chunk_\d+)", prompt).group(1)
        return json.dumps({"chunk_id": cid, "beats": build(chunks[cid])})

    assert not pp.run_with_callable(P, fake_llm, max_workers=2)["errors"]
    code, rep = pp.finish(P)
    assert code == 0, rep.get("error") or rep.get("validation")
    return P


def _load(P, name):
    return json.loads((P / name).read_text(encoding="utf-8"))


def _write_lens_answers(P, per_lens=None):
    """Empty answers for every lens task; `per_lens` maps (lens, chapter) -> findings."""
    state = json.loads((rv.review_dir(P) / "review_state.json").read_text(encoding="utf-8"))
    for t in state["lens_tasks"]:
        findings = (per_lens or {}).get((t["lens"], t["chapter_id"]), [])
        Path(t["answer"]).write_text(json.dumps(
            {"lens": t["lens"], "chapter_id": t["chapter_id"], "findings": findings}), encoding="utf-8")
    return state


def _bible_mini():
    return {
        "characters": [{"id": "CHAR_A", "name": "Andre Quinn", "look_verbatim": "tan man"},
                       {"id": "CHAR_B", "name": "Bryce Holden", "look_verbatim": "big man"}],
        "locations": [{"id": "LOC_1", "name": "ring", "look_verbatim": "a ring"},
                      {"id": "LOC_2", "name": "road", "look_verbatim": "a road"}],
        "props_ledger": [{"id": "PROP_TOWEL", "name": "towel", "keywords": ["towel"],
                          "state_tracking": {"B02": "Pulled off the shoulder and thrown out of frame"}}],
        "must_show": ["Andre shoves a rope"],
    }


def _beat_mini(bid, **kw):
    b = {"beat_id": bid, "chapter_id": "CH01", "scene_id": "S1", "location": "LOC_1",
         "characters_present": ["CHAR_A", "CHAR_B"], "framing": "Medium Two-Shot",
         "action_summary": "Andre and Bryce stand in the ring.", "opening_state": "Both stand, hands empty.",
         "dialogue": [], "narration": []}
    b.update(kw)
    return b


def _classes(found, sev=None):
    return sorted({f["class"] for f in found if sev is None or f["severity"] == sev})


# ------------------------------------------------------------------------------------------------ code checks
def test_code_checks_flag_each_hard_class():
    beats = [
        _beat_mini("B01", dialogue=["Hi."], speaker="Bryce Holden", characters_present=["CHAR_A"],
                   opening_state="Bryce stands in front of Andre."),
        _beat_mini("B02", location="LOC_2"),            # same scene, location jump
        _beat_mini("B03", location="LOC_9"),            # unknown location
        _beat_mini("B04", dialogue=["Hey."], speaker="Nobody Known"),
    ]
    found = rv.code_checks(beats, _bible_mini())
    hard = _classes(found, "HARD")
    for cls in ("SPEAKER_NOT_PRESENT", "OPENING_STATE_UNLISTED_CHAR", "LOCATION_JUMP", "LOCATION_UNKNOWN",
                "SPEAKER_UNKNOWN", "MUST_SHOW_UNSHOWN"):
        assert cls in hard, (cls, hard)


def test_code_checks_clean_package_has_no_hard():
    beats = [_beat_mini("B01", action_summary="Andre shoves a rope hard.", dialogue=["Hi."], speaker="Andre Quinn",
                        addressee="CHAR_B"),
             _beat_mini("B02", action_summary="Bryce answers.", dialogue=["No."], speaker="Bryce Holden",
                        addressee="CHAR_A")]
    assert _classes(rv.code_checks(beats, _bible_mini()), "HARD") == []


def test_prop_after_removal_flags_reappearance_but_not_negation_or_new_state():
    bible = _bible_mini()
    beats = [_beat_mini("B01", opening_state="Andre has a towel over his shoulder."),
             _beat_mini("B02", action_summary="Bryce yanks the towel away."),
             _beat_mini("B03", opening_state="Andre stands, no towel on his shoulder."),   # negated: fine
             _beat_mini("B04", opening_state="Andre wipes his face with the towel.")]      # reappears
    found = [f for f in rv.code_checks(beats, bible) if f["class"] == "PROP_AFTER_REMOVAL"]
    assert [f["beat_id"] for f in found] == ["B04"]
    # a newer tracked state re-introduces the prop on purpose
    bible["props_ledger"][0]["state_tracking"]["B04"] = "Back on the shoulder"
    assert not [f for f in rv.code_checks(beats, bible) if f["class"] == "PROP_AFTER_REMOVAL"]


def test_prop_after_removal_does_not_match_inside_other_words():
    bible = _bible_mini()
    bible["props_ledger"][0]["keywords"] = ["mat"]
    beats = [_beat_mini("B02"), _beat_mini("B03", action_summary="Bryce matches Andre's stance.")]
    assert not [f for f in rv.code_checks(beats, bible) if f["class"] == "PROP_AFTER_REMOVAL"]


def test_must_show_accepts_dict_items():
    bible = _bible_mini()
    bible["must_show"] = [{"what": "Andre shoves a rope", "chapter_id": "CH01"}]
    beats = [_beat_mini("B01", action_summary="Andre shoves a rope.")]
    assert "MUST_SHOW_UNSHOWN" not in _classes(rv.code_checks(beats, bible))


def test_hand_authored_contract_beat_needs_no_addressee():
    beats = [_beat_mini("B01", dialogue=["Hi."], speaker="Andre Quinn", contract={"x": 1})]
    assert "ADDRESSEE_MISSING" not in _classes(rv.code_checks(beats, _bible_mini()))


# ------------------------------------------------------------------------------------------------ tasks
def test_review_prepare_writes_views_and_one_task_per_lens_and_chapter(tmp_path):
    P = _finished(tmp_path)
    plan = rv.review_prepare(P)
    chapters = plan["chapters"]
    assert chapters and len(plan["plan"]) == len(chapters) * len(rv.LENSES)
    t = plan["plan"][0]
    body = Path(t["task"]).read_text(encoding="utf-8")
    assert Path(t["task"]).name.endswith("_task.md") and "Answer file" in body and t["answer"] in body
    assert "REPORT ONLY" in Path(next(x for x in plan["plan"] if x["lens"] == "story_flow")["task"]).read_text(
        encoding="utf-8")
    view = (rv.review_dir(P) / f"{chapters[0]}_view.md").read_text(encoding="utf-8")
    assert "## Beats" in view and "- B001 " in view


# ------------------------------------------------------------------------------------------------ answers
def test_gate_waits_for_missing_answers_then_rejects_bad_ones(tmp_path):
    P = _finished(tmp_path)
    rv.review_prepare(P)
    code, rep = rv.review_gate(P)
    assert code == rv.EXIT_REVIEW_WAITING and rep["lens_answers"]["missing"]
    state = _write_lens_answers(P)
    ch = state["chapters"][0]
    bad = {("continuity", ch): [{"beat_id": "B01", "severity": "HARD", "class": "X", "finding": "y",
                                 "patch": {"dialogue": "changed"}}]}
    _write_lens_answers(P, bad)
    code, rep = rv.review_gate(P)
    assert code == rv.EXIT_REVIEW_REJECTED
    assert any("not allowed" in e for errs in rep["lens_answers"]["rejected"].values() for e in errs)


def test_gate_rejects_beat_outside_chapter_and_bad_framing(tmp_path):
    P = _finished(tmp_path)
    rv.review_prepare(P)
    state = json.loads((rv.review_dir(P) / "review_state.json").read_text(encoding="utf-8"))
    ch = state["chapters"][0]
    _write_lens_answers(P, {("generability", ch): [
        {"beat_id": "B99", "severity": "WARN", "class": "X", "finding": "y", "patch": None},
        {"beat_id": "B01", "severity": "HARD", "class": "X", "finding": "y", "patch": {"framing": "Giant Blimp"}}]})
    code, rep = rv.review_gate(P)
    assert code == rv.EXIT_REVIEW_REJECTED
    msgs = " ".join(e for errs in rep["lens_answers"]["rejected"].values() for e in errs)
    assert "not in" in msgs and "framing" in msgs


# ------------------------------------------------------------------------------------------------ fix round
def test_patch_is_applied_recompiled_and_does_not_trip_the_overwrite_guard(tmp_path):
    P = _finished(tmp_path)
    rv.review_prepare(P)
    beats = _load(P, "beats.json")
    first = beats[0]
    new_action = "Andre waits quietly by the ropes, hands at his sides."
    ch = first["chapter_id"]
    _write_lens_answers(P, {("continuity", ch): [
        {"beat_id": first["beat_id"], "severity": "HARD", "class": "CUSTODY", "finding": "hands unclear",
         "patch": {"action_summary": new_action}}]})
    code, rep = rv.review_gate(P)
    assert code == 0, rep["summary"]
    assert _load(P, "beats.json")[0]["action_summary"] == new_action
    row = next(f for f in rep["findings"] if f["class"] == "CUSTODY")
    assert row["status"] == "fixed" and rep["summary"]["hard_fixed"] >= 1
    man = _load(P, "shots_manifest.json")
    assert all("generability" in s for s in man["shots"])
    assert (P / "PREPROD_REVIEW.json").is_file() and (P / "PREPROD_REVIEW.md").is_file()
    assert pp.finish(P)[0] == 0   # beats.json sha was refreshed, so finish still treats it as ours


def test_story_flow_patch_is_ignored_and_hard_stays_open(tmp_path):
    P = _finished(tmp_path)
    rv.review_prepare(P)
    first = _load(P, "beats.json")[0]
    _write_lens_answers(P, {("story_flow", first["chapter_id"]): [
        {"beat_id": first["beat_id"], "severity": "HARD", "class": "JUMP", "finding": "cannot follow",
         "patch": {"action_summary": "x y z"}}]})
    code, rep = rv.review_gate(P)
    assert code == rv.EXIT_REVIEW_OPEN and rep["keyframes_blocked"]
    assert _load(P, "beats.json")[0]["action_summary"] == first["action_summary"]
    assert rep["summary"]["hard_open"] == 1


def test_hard_code_finding_that_no_patch_fixes_blocks_with_exit_6(tmp_path):
    P = _finished(tmp_path)
    bible = _load(P, "story_bible.json")
    beats = _load(P, "beats.json")
    bible["props_ledger"] = [{"id": "PROP_TOWEL", "name": "towel", "description": "towel", "keywords": ["towel"],
                              "state_tracking": {beats[0]["beat_id"]: "Pulled off and thrown out of frame"}}]
    (P / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    beats[1]["opening_state"] = "Andre holds the towel against his chest."
    (P / "beats.json").write_text(json.dumps(beats), encoding="utf-8")
    code, rep = rv.review_gate(P, code_only=True)
    assert code == rv.EXIT_REVIEW_OPEN
    assert rep["summary"]["hard_by_class"].get("PROP_AFTER_REMOVAL") == 1
    assert "PROP_AFTER_REMOVAL" in (P / "PREPROD_REVIEW.md").read_text(encoding="utf-8")


def test_speaker_missing_from_cast_is_auto_fixed(tmp_path):
    P = _finished(tmp_path)
    beats = _load(P, "beats.json")
    spk = next(b for b in beats if b.get("dialogue") and b.get("speaker"))
    bible = _load(P, "story_bible.json")
    cid = next(c["id"] for c in bible["characters"] if c["name"] == spk["speaker"])
    spk["characters_present"] = [c for c in spk["characters_present"] if c != cid] or ["CHAR_ANDRE"]
    if cid in spk["characters_present"]:
        spk["characters_present"].remove(cid)
    (P / "beats.json").write_text(json.dumps(beats), encoding="utf-8")
    code, rep = rv.review_gate(P, code_only=True)
    assert any(a["beat_id"] == spk["beat_id"] for a in rep["auto_fixes"]), rep
    fixed = next(b for b in _load(P, "beats.json") if b["beat_id"] == spk["beat_id"])
    assert cid in fixed["characters_present"]


# ------------------------------------------------------------------------------------------------ CLI
def test_cli_review_flow_exit_codes(tmp_path):
    from muse_studio import cli
    P = _finished(tmp_path)
    assert cli.main(["preprod", "review", str(P)]) == 2           # writes lens tasks
    assert (rv.review_dir(P) / "review_state.json").is_file()
    assert cli.main(["preprod", "review", str(P)]) == 2           # still waiting for answers
    _write_lens_answers(P)
    assert cli.main(["preprod", "review", str(P)]) == 0
    assert cli.main(["preprod", "review", str(P), "--code-only"]) == 0


def test_cli_review_reports_a_missing_beats_file_without_a_traceback(tmp_path, capsys):
    from muse_studio import cli
    P = _finished(tmp_path)
    (P / "beats.json").unlink()
    capsys.readouterr()
    assert cli.main(["preprod", "review", str(P), "--code-only"]) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["success"] is False and out["error"] == "REVIEW_INPUT_MISSING" and out["missing"] == ["beats.json"]


def test_finish_report_records_args_for_review(tmp_path):
    P = _finished(tmp_path)
    rep = _load(P, "preprod_report.json")
    assert rep["finish_args"]["audio_mode"] in ("native_drama", "hybrid_narrated")


# ------------------------------------------------------------------------------------------------ farmer s2 defects
def _unrate(P):
    man = _load(P, "shots_manifest.json")
    for s in man["shots"]:
        s.pop("generability", None)
    man.pop("generability_summary", None)
    (P / "shots_manifest.json").write_text(json.dumps(man), encoding="utf-8")
    beats = _load(P, "beats.json")
    for b in beats:
        b.pop("generability", None)
    (P / "beats.json").write_text(json.dumps(beats), encoding="utf-8")
    return man


def test_unrated_manifest_is_reviewed_without_a_crash_and_blocks(tmp_path):
    P = _finished(tmp_path)
    man = _unrate(P)
    code, rep = rv.review_gate(P, code_only=True)
    assert code == rv.EXIT_REVIEW_OPEN and rep["keyframes_blocked"]
    assert rep["summary"]["hard_by_class"]["RATING_MISSING"] == len(man["shots"])
    assert rep["levels_final"]["UNRATED"] == len(man["shots"])
    rv.review_prepare(P)   # the chapter view shows "?" for an unrated shot
    view = next(rv.review_dir(P).glob("*_view.md")).read_text(encoding="utf-8")
    assert ":?" in view


def test_a_beat_rating_covers_a_shot_without_its_own():
    beats = [_beat_mini("B01", generability="GREEN"), _beat_mini("B02", generability={"level": "RED"}),
             _beat_mini("B03")]
    shots = [{"shot_id": f"S{n}", "beat_id": f"B0{n}", "location": "LOC_1", "compiled_prompt": "a ring"}
             for n in (1, 2, 3)]
    found = rv.code_checks(beats, _bible_mini(), {"shots": shots})
    assert [(f["class"], f["shot_id"]) for f in found if f["class"] in ("RED_SHOT_OPEN", "RATING_MISSING")] == [
        ("RED_SHOT_OPEN", "S2"), ("RATING_MISSING", "S3")]


def test_look_drift_is_a_warning_only_on_a_face_free_insert_that_keeps_the_rest_of_the_look():
    look = "lean old farmer, grey hair, sun-browned skin, blue work shirt"
    stripped = ScreenplayCompiler.strip_face_traits(look)
    assert stripped != look and "blue work shirt" in stripped
    bible = _bible_mini()
    bible["characters"][0]["look_verbatim"] = look
    insert = {"framing": "Macro Insert", "lead_face_required": False}
    beats = [_beat_mini("B01", **insert), _beat_mini("B02"), _beat_mini("B03", **insert)]
    prompts = {"B01": f"a ring. {stripped}.", "B02": f"a ring. {stripped}.", "B03": "a ring. two hands."}
    shots = [{"shot_id": f"S_{bid}", "beat_id": bid, "location": "LOC_1", "primary_character_id": "CHAR_A",
              "compiled_prompt": text, "generability": {"level": "GREEN"}} for bid, text in prompts.items()]
    found = [f for f in rv.code_checks(beats, bible, {"shots": shots}) if f["class"] == "LOOK_TOKEN_DRIFT"]
    assert [(f["beat_id"], f["severity"]) for f in found] == [("B01", "WARN"), ("B02", "HARD"), ("B03", "HARD")]


def test_an_article_led_name_is_matched_as_a_phrase_not_by_the_article():
    bible = _bible_mini()
    bible["characters"] += [{"id": "CHAR_DOG", "name": "the farm dog"}, {"id": "CHAR_BOY", "name": "a stable boy"},
                            {"id": "CHAR_AN", "name": "An Nguyen"}]
    names = rv._first_names(bible)
    assert names["CHAR_DOG"][0] == "farm dog" and names["CHAR_BOY"][0] == "stable boy"
    assert "CHAR_AN" not in names   # a two-letter first name is skipped, as before; never the surname

    def unlisted(text):
        found = rv.code_checks([_beat_mini("B01", opening_state=text)], bible)
        return [f["finding"] for f in found if f["class"] == "OPENING_STATE_UNLISTED_CHAR"]

    assert unlisted("The ropes are slack; a towel lies on the floor.") == []
    assert len(unlisted("The Farm Dog sleeps by the door.")) == 1


def test_keyframes_block_follows_the_last_report(tmp_path):
    assert rv.keyframes_block(tmp_path) == ""   # never reviewed
    report = tmp_path / rv.REPORT_FILE
    report.write_text(json.dumps({"keyframes_blocked": True, "summary": {"hard_open": 2}}), encoding="utf-8")
    assert "2 open HARD" in rv.keyframes_block(tmp_path)
    report.write_text(json.dumps({"keyframes_blocked": False}), encoding="utf-8")
    assert rv.keyframes_block(tmp_path) == ""
    for broken in ("{", "[]"):
        report.write_text(broken, encoding="utf-8")
        assert "cannot be read" in rv.keyframes_block(tmp_path)


def test_a_warning_that_turns_hard_in_the_fix_round_stays_open(tmp_path, monkeypatch):
    P = _finished(tmp_path)
    severities = iter(["WARN", "HARD"])   # first pass, then after the fix round
    monkeypatch.setattr(rv, "code_checks",
                        lambda *a: [rv._finding("LOOK_TOKEN_DRIFT", next(severities), "B001", "drift", "S1")])
    code, rep = rv.review_gate(P, code_only=True)
    assert code == rv.EXIT_REVIEW_OPEN and rep["summary"]["hard_open"] == 1


def test_a_code_only_rerun_cannot_close_an_open_lens_finding(tmp_path):
    P = _finished(tmp_path)
    rv.review_prepare(P)
    first = _load(P, "beats.json")[0]
    answer = {("story_flow", first["chapter_id"]): [
        {"beat_id": first["beat_id"], "severity": "HARD", "class": "JUMP", "finding": "cannot follow", "patch": None}]}
    _write_lens_answers(P, answer)
    assert rv.review_gate(P)[0] == rv.EXIT_REVIEW_OPEN
    for _ in range(2):
        code, rep = rv.review_gate(P, code_only=True)
        assert code == rv.EXIT_REVIEW_OPEN and rep["summary"]["hard_open"] == 1 and rv.keyframes_block(P)
    state = _write_lens_answers(P)
    next(Path(t["answer"]) for t in state["lens_tasks"]).unlink()   # an early stop, then code-only again
    assert rv.review_gate(P)[0] == rv.EXIT_REVIEW_WAITING
    assert rv.review_gate(P, code_only=True)[0] == rv.EXIT_REVIEW_OPEN
    _write_lens_answers(P)   # the full review with the finding gone closes it
    assert rv.review_gate(P)[0] == 0 and not rv.keyframes_block(P)
    assert rv.review_gate(P, code_only=True)[0] == 0


@pytest.mark.parametrize("broken", ["{", "[]", '{"findings": [1]}'])
def test_a_code_only_rerun_cannot_lift_the_block_of_an_unreadable_report(tmp_path, broken):
    P = _finished(tmp_path)
    (P / rv.REPORT_FILE).write_text(broken, encoding="utf-8")
    for _ in range(2):
        code, rep = rv.review_gate(P, code_only=True)
        assert code == rv.EXIT_REVIEW_OPEN and rv.keyframes_block(P)
        assert [f["class"] for f in rv.hard_open(rep["findings"])] == ["PRIOR_REVIEW_UNREADABLE"]
    rv.review_prepare(P)
    _write_lens_answers(P)
    assert rv.review_gate(P)[0] == 0 and not rv.keyframes_block(P)


def test_a_rerun_that_stops_early_does_not_lift_an_earlier_block(tmp_path):
    P = _finished(tmp_path)
    _unrate(P)
    assert rv.review_gate(P, code_only=True)[0] == rv.EXIT_REVIEW_OPEN
    code, rep = rv.review_gate(P)   # full review: lens answers are missing
    assert code == rv.EXIT_REVIEW_WAITING and rep["keyframes_blocked"] and rv.keyframes_block(P)
