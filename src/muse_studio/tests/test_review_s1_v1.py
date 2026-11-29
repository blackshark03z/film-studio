"""world_rules.review_s1_v1: ship-blocking lens findings are HARD until an applied patch or a lead waiver closes them.

Found on farmer25_s3: 18 story_flow findings stayed open while the review reported HARD 0. Offline: tmp_path only.
"""

import json
from pathlib import Path

import pytest

from muse_studio.core import preprod_review as rv
from muse_studio.tests.test_presence_edge_v1 import _porch
from muse_studio.tests.test_preprod_review import (_bible_mini, _beat_mini, _finished, _load, _write_lens_answers)

S3_CLASSES = ["TIME_OF_DAY_CONTRADICTION", "ACTION_OPENING_STATE_MISMATCH", "UNEXPLAINED_ARRIVAL", "MUST_SHOW_MISSED",
              "PROP_CUSTODY", "LOCKED_TRUNK_JUMP", "PROP_STATE_JUMP", "UNESTABLISHED_ELEMENT",
              "CHARACTER_EXIT_MISSING", "TIME_PLACE_JUMP_BAG_ALREADY_HUNG", "NIGHT_INTO_DAY", "UNPLANTED_PAYOFF",
              "CHARACTER_APPEARS_FROM_NOWHERE", "STATE_JUMP", "PROP_STATE", "PROP_CUSTODY_COFFEE_MUG",
              "HANDS_SMALL_PROP_STATE_CHANGE"]
OTHER_CLASSES = ["DIALOGUE_ATTRIBUTION_LOST_REPLY", "REPEATED_BEAT", "UNSET_REFERENT", "CHAPTER_OPEN_NO_CONTEXT",
                 "CHAPTER_CLOSE_NO_RESOLUTION", "NEAR_DUPLICATE_BEAT", "REPEATS_PREVIOUS_BEAT", "JUMP",
                 "PROPOSAL_NOT_ANSWERED", "TIMING_OF_LINE", "BLOCKING_CONFUSION",
                 # WP P round 4b (B010/B044): a prop alone is a generability advisory, not a blocking class
                 "HAND_ON_SMALL_PROP", "TEXT_NUMBER_ON_PROP", "SMALL_PROP_HANDS_CLOSEUP", "SMALL_PROP_TEXT"]


def _rules(P, **rules):
    bible = _load(P, "story_bible.json")
    bible.setdefault("world_rules", {}).update(rules)
    (P / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")


def _project(tmp_path, flag=True):
    P = _finished(tmp_path)
    if flag is not None:
        _rules(P, review_s1_v1=flag)
    rv.review_prepare(P)
    return P


def _row(P, cls="TIME_OF_DAY_CONTRADICTION", patch=None, severity="WARN", beat=0, text="night follows noon"):
    return {"beat_id": _load(P, "beats.json")[beat]["beat_id"], "severity": severity, "class": cls, "finding": text,
            "patch": patch}


def _answer(P, *rows, lens="story_flow"):
    ch = _load(P, "beats.json")[0]["chapter_id"]
    return _write_lens_answers(P, {(lens, ch): list(rows)})


def _waive(P, *waivers):
    (rv.review_dir(P) / rv.WAIVERS_FILE).write_text(json.dumps({"waivers": list(waivers)}), encoding="utf-8")


def _lens_rows(rep):
    return [f for f in rep["findings"] if f["source"] in rv.LENSES]


# ------------------------------------------------------------------------------------------------ classes
@pytest.mark.parametrize("name", S3_CLASSES)
def test_s1_class_words(name):
    assert rv.is_s1_class(name)


@pytest.mark.parametrize("name", OTHER_CLASSES)
def test_other_classes_stay_advisory(name):
    assert not rv.is_s1_class(name)


# ------------------------------------------------------------------------------------------------ the s3 case
def test_an_open_story_flow_s1_finding_blocks_and_is_counted(tmp_path):
    P = _project(tmp_path)
    _answer(P, _row(P), _row(P, "REPEATED_BEAT", beat=1))
    code, rep = rv.review_gate(P)
    assert code == rv.EXIT_REVIEW_OPEN and rep["keyframes_blocked"] and rv.keyframes_block(P)
    s1_row, other = _lens_rows(rep)
    assert (s1_row["severity"], s1_row["lens_severity"], s1_row["status"]) == ("HARD", "WARN", "open")
    assert (other["severity"], other["status"]) == ("WARN", "noted")
    assert rep["summary"]["lens"] == {"story_flow": {"HARD": 1, "WARN": 1, "hard_open": 1}}
    assert rep["summary"]["hard_open"] == 1 and rep["checks_version"] == "preprod-review/4"
    md = (P / "PREPROD_REVIEW.md").read_text(encoding="utf-8")
    assert "lens story_flow: HARD 1 (open 1), WARN 1" in md and f"(waiver key {s1_row['key']})" in md


def test_an_applied_story_flow_patch_clears_it(tmp_path):
    P = _project(tmp_path)
    state = "Andre stands by the ropes in noon light, hands at his sides."
    _answer(P, _row(P, patch={"opening_state": state}))
    code, rep = rv.review_gate(P)
    assert code == 0 and not rv.keyframes_block(P), rep["summary"]
    assert _load(P, "beats.json")[0]["opening_state"] == state
    assert _lens_rows(rep)[0]["status"] == "fixed"
    assert rep["summary"]["lens"]["story_flow"] == {"HARD": 1, "WARN": 0, "hard_open": 0}
    for code_only in (False, True):
        assert rv.review_gate(P, code_only=code_only)[0] == 0


def test_the_story_flow_task_asks_for_patches_only_with_the_flag(tmp_path):
    P = _project(tmp_path)
    tasks = {p.name: p.read_text(encoding="utf-8") for p in rv.review_dir(P).glob("*_task.md")}
    story = [t for n, t in tasks.items() if n.startswith("review_story_flow")]
    assert story and all("REPORT ONLY" not in t and "Propose a patch" in t for t in story)
    assert all("Blocking classes" in t for t in tasks.values())


@pytest.mark.parametrize("value", [None, False, "true", 1])
def test_without_json_true_nothing_changes(tmp_path, value):
    P = _project(tmp_path, flag=value)
    tasks = [p.read_text(encoding="utf-8") for p in rv.review_dir(P).glob("*_task.md")]
    assert any("REPORT ONLY" in t for t in tasks) and not any("Blocking classes" in t for t in tasks)
    first = _load(P, "beats.json")[0]
    _answer(P, _row(P), _row(P, "PROP_CUSTODY", {"opening_state": "changed"}, beat=1))
    _waive(P, {"key": "x"})
    code, rep = rv.review_gate(P)
    assert code == 0 and not rep["keyframes_blocked"]
    assert [(f["severity"], f["status"]) for f in _lens_rows(rep)] == [("WARN", "noted")] * 2
    assert not any("key" in f or "lens_severity" in f for f in rep["findings"])
    assert not {"lens", "hard_waived"} & set(rep["summary"]) and "waivers_problem" not in rep
    assert rep["checks_version"] == rv.CHECKS_VERSION == "preprod-review/3"
    assert _load(P, "beats.json")[0] == first
    code, rep = rv.review_gate(P, code_only=True)
    assert code == 0 and not _lens_rows(rep)


# ------------------------------------------------------------------------------------------------ waivers
def test_only_a_waiver_with_a_reason_closes_a_finding(tmp_path):
    P = _project(tmp_path)
    before = _load(P, "beats.json")[0]
    _answer(P, _row(P, "PROP_CUSTODY"))
    key = _lens_rows(rv.review_gate(P)[1])[0]["key"]
    _waive(P, {"key": key, "reason": "  "})
    code, rep = rv.review_gate(P)
    assert code == rv.EXIT_REVIEW_OPEN and "waive nothing" in rep["waivers_problem"]
    _waive(P, {"key": key, "reason": "the cut to the barn covers the hand-over"})
    for code_only in (False, True, False):
        code, rep = rv.review_gate(P, code_only=code_only)
        row = _lens_rows(rep)[0]
        assert code == 0 and not rv.keyframes_block(P), rep["summary"]
        assert row["status"] == "waived" and row["waiver_reason"].startswith("the cut")
        assert rep["summary"]["hard_waived"] == 1 and rep["summary"]["lens"]["story_flow"]["hard_open"] == 0
    assert "(waived: the cut to the barn covers the hand-over)" in (P / "PREPROD_REVIEW.md").read_text(encoding="utf-8")
    assert _load(P, "beats.json")[0] == before
    _waive(P)   # the lead takes the waiver back
    for code_only in (True, False):
        assert rv.review_gate(P, code_only=code_only)[0] == rv.EXIT_REVIEW_OPEN


def test_a_waiver_does_not_cover_a_reworded_finding_and_its_patch_is_not_applied(tmp_path):
    P = _project(tmp_path)
    before = _load(P, "beats.json")[0]
    row = _row(P, patch={"opening_state": "Andre stands in noon light."})
    key = rv._lens_key(rv._lens_row("story_flow", row))
    _waive(P, {"key": key, "reason": "intended"})
    _answer(P, row)
    code, rep = rv.review_gate(P)
    assert code == 0 and _lens_rows(rep)[0]["status"] == "waived"
    assert _load(P, "beats.json")[0] == before
    _answer(P, _row(P, text="a different problem"))
    assert rv.review_gate(P)[0] == rv.EXIT_REVIEW_OPEN


@pytest.mark.parametrize("raw", ["{", "[]", '{"waivers": 3}'])
def test_an_unreadable_waiver_file_waives_nothing(tmp_path, raw):
    P = _project(tmp_path)
    _answer(P, _row(P))
    (rv.review_dir(P) / rv.WAIVERS_FILE).write_text(raw, encoding="utf-8")
    code, rep = rv.review_gate(P)
    assert code == rv.EXIT_REVIEW_OPEN and "nothing is waived" in rep["waivers_problem"]


# ------------------------------------------------------------------------------------------------ runs that write no beat
def test_a_code_only_run_judges_the_answers_on_disk(tmp_path):
    P = _project(tmp_path)
    before = (P / "beats.json").read_bytes()
    _answer(P, _row(P), _row(P, "PROP_CUSTODY", {"opening_state": "Andre holds nothing."}, beat=1))
    code, rep = rv.review_gate(P, code_only=True)
    assert code == rv.EXIT_REVIEW_OPEN and rv.keyframes_block(P)
    assert rep["summary"]["lens"]["story_flow"] == {"HARD": 2, "WARN": 0, "hard_open": 2}
    assert "run the full review" in _lens_rows(rep)[1]["note"]
    assert (P / "beats.json").read_bytes() == before and not (rv.review_dir(P) / rv.APPLIED_FILE).exists()


def test_a_code_only_run_counts_a_patch_the_beat_already_carries(tmp_path):
    P = _project(tmp_path)
    beats = _load(P, "beats.json")
    _answer(P, _row(P, patch={"opening_state": beats[0]["opening_state"]}))   # applied before the applied file existed
    code, rep = rv.review_gate(P, code_only=True)
    assert code == 0 and _lens_rows(rep)[0]["status"] == "fixed", rep["summary"]
    assert not (rv.review_dir(P) / rv.APPLIED_FILE).exists()


def test_a_report_from_before_the_flag_cannot_hide_its_noted_findings(tmp_path):
    P = _project(tmp_path, flag=None)
    _answer(P, _row(P))
    assert rv.review_gate(P)[0] == 0
    _rules(P, review_s1_v1=True)
    (rv.review_dir(P) / "review_state.json").unlink()   # no answers are read: only the old report is left
    code, rep = rv.review_gate(P, code_only=True)
    assert code == rv.EXIT_REVIEW_OPEN and rep["summary"]["hard_open"] == 1


def test_an_early_stop_already_blocks_on_the_answers_that_arrived(tmp_path):
    P = _project(tmp_path)
    state = _answer(P, _row(P))
    next(Path(t["answer"]) for t in state["lens_tasks"] if t["lens"] == "generability").unlink()
    code, rep = rv.review_gate(P)
    assert code == rv.EXIT_REVIEW_WAITING and rep["keyframes_blocked"]
    assert "1 open HARD" in rv.keyframes_block(P)
    assert rep["summary"]["lens"]["story_flow"]["hard_open"] == 1
    assert "HARD 1 (open 1" in (P / "PREPROD_REVIEW.md").read_text(encoding="utf-8")


def test_a_rejected_answer_blocks_a_code_only_run(tmp_path):
    P = _project(tmp_path)
    _answer(P, _row(P, patch={"dialogue": "never"}))
    code, rep = rv.review_gate(P, code_only=True)
    assert code == rv.EXIT_REVIEW_OPEN
    assert [f["class"] for f in rv.hard_open(rep["findings"])] == ["LENS_ANSWER_UNREADABLE"]


# ------------------------------------------------------------------------------------------------ one field, two patches
def test_a_clashing_patch_stays_open_until_the_beat_or_a_waiver_closes_it(tmp_path):
    P = _project(tmp_path)
    one, two = "Andre stands at noon.", "Andre sits at night."
    rows = (_row(P, patch={"opening_state": one}), _row(P, "PROP_CUSTODY", {"opening_state": two}, text="the towel moved"))
    _answer(P, *rows)
    for _ in range(3):
        code, rep = rv.review_gate(P)
        assert code == rv.EXIT_REVIEW_OPEN
        assert [f["status"] for f in _lens_rows(rep)] == ["fixed", "open"]
        assert "patch refused" in _lens_rows(rep)[1]["note"]
        assert _load(P, "beats.json")[0]["opening_state"] == one
    beats = _load(P, "beats.json")
    beats[0]["opening_state"] = two   # the lead edits the beat to what the refused patch asked for
    (P / "beats.json").write_text(json.dumps(beats), encoding="utf-8")
    assert rv.review_gate(P)[0] == rv.EXIT_REVIEW_WAITING   # D30: an edited chapter is asked again, never replayed
    _answer(P, *rows)
    code, rep = rv.review_gate(P)   # the field now holds the second patch: the first fix is gone from the beat
    assert code == rv.EXIT_REVIEW_OPEN and [f["status"] for f in _lens_rows(rep)] == ["open", "fixed"]
    assert "no longer carries" in _lens_rows(rep)[0]["note"]
    _waive(P, {"key": _lens_rows(rep)[0]["key"], "reason": "the second patch is the one the lead wants"})
    code, rep = rv.review_gate(P)
    assert code == 0 and _load(P, "beats.json")[0]["opening_state"] == two


def test_a_blocking_finding_patches_before_an_advisory_one(tmp_path):
    P = _project(tmp_path)
    _answer(P, _row(P, "REPEATED_BEAT", {"action_summary": "Andre waits."}),
            _row(P, "PROP_CUSTODY", {"action_summary": "Andre holds the rope."}))
    code, rep = rv.review_gate(P)
    assert code == 0, rep["summary"]
    assert _load(P, "beats.json")[0]["action_summary"] == "Andre holds the rope."
    assert {f["class"]: f["status"] for f in _lens_rows(rep)} == {"PROP_CUSTODY": "fixed", "REPEATED_BEAT": "noted"}


def test_a_restage_that_rewrites_a_patched_field_reopens_the_finding(tmp_path, monkeypatch):
    P = _project(tmp_path)
    _answer(P, _row(P, patch={"action_summary": "Andre stands in noon light."}))
    rate = rv.P.rate_manifest
    calls = []

    def red_once(manifest, bible):
        ratings = rate(manifest, bible)
        if not calls:
            next(iter(ratings.values()))["level"] = "RED"
        calls.append(1)
        return ratings

    def restage(beats, *_a, **_k):
        beats[0]["action_summary"] = "restaged"
        return [{"beat_id": beats[0]["beat_id"], "choice": "frame-out"}]

    monkeypatch.setattr(rv.P, "rate_manifest", red_once)
    monkeypatch.setattr(rv.P, "restage_red", restage)
    code, rep = rv.review_gate(P)
    assert code == rv.EXIT_REVIEW_OPEN and _lens_rows(rep)[0]["status"] == "open"
    assert _load(P, "beats.json")[0]["action_summary"] == "restaged"
    code, rep = rv.review_gate(P)   # a rerun does not read it as fixed, and does not write the patch again
    assert code == rv.EXIT_REVIEW_OPEN and _load(P, "beats.json")[0]["action_summary"] == "restaged"


# ------------------------------------------------------------------------------------------------ code classes
@pytest.mark.parametrize("flag,severity", [(True, "HARD"), (None, "WARN"), ("true", "WARN")])
def test_addressee_missing_is_hard_with_addressee_v1(flag, severity):
    bible = _bible_mini()
    if flag is not None:
        bible["world_rules"] = {"addressee_v1": flag}
    beats = [_beat_mini("B01", dialogue="Hi.", speaker="Andre Quinn")]
    assert [f["severity"] for f in rv.code_checks(beats, bible) if f["class"] == "ADDRESSEE_MISSING"] == [severity]


@pytest.mark.parametrize("rules,version", [({}, "preprod-review/3"), ({"addressee_v1": True}, "preprod-review/4"),
                                           ({"presence_edge_v1": True}, "preprod-review/3"),
                                           ({"blocking_v1": True, "presence_edge_v1": True}, "preprod-review/4"),
                                           ({"review_s1_v1": True}, "preprod-review/4")])
def test_the_checks_version_moves_only_for_films_judged_differently(rules, version):
    assert rv._checks_version({"world_rules": rules}) == version


def test_presence_cut_hidden_blocks_the_review_with_the_edge_on(tmp_path):
    P = _porch(tmp_path, edge=True, name="on")
    from muse_studio.core.screenplay_compiler import ScreenplayCompiler
    ScreenplayCompiler.compile_project_dir(P)
    code, rep = rv.review_gate(P, code_only=True)
    assert code == rv.EXIT_REVIEW_OPEN and rep["summary"]["hard_by_class"]["PRESENCE_CUT_HIDDEN"] == 1
    assert rep["checks_version"] == "preprod-review/4"


# ------------------------------------------------------------------------------------------------ Codex round
def test_a_patch_an_earlier_review_applied_counts_only_while_the_beat_carries_it(tmp_path, monkeypatch):
    P = _project(tmp_path)
    mine = "Andre stands in noon light."
    _answer(P, _row(P, patch={"opening_state": mine}))
    assert rv.review_gate(P)[0] == 0
    beats = _load(P, "beats.json")
    beats[0]["opening_state"] = "restaged elsewhere"   # a later restage or edit moved the field away from the fix
    (P / "beats.json").write_text(json.dumps(beats), encoding="utf-8")
    for code_only in (True, False, True):   # D30: the edited chapter has no verdict until the lens answers again
        code, rep = rv.review_gate(P, code_only=code_only)
        assert code == rv.EXIT_REVIEW_WAITING and rv.keyframes_block(P)
    _answer(P, _row(P, patch={"opening_state": mine}))
    for code_only in (False, True):
        code, rep = rv.review_gate(P, code_only=code_only)
        row = _lens_rows(rep)[0]
        assert code == rv.EXIT_REVIEW_OPEN and row["status"] == "open"
        assert "no longer carries" in row["note"] or "last full review" in row["note"]
    assert _load(P, "beats.json")[0]["opening_state"] == "restaged elsewhere"
    beats[0]["opening_state"] = mine   # the lead puts it back
    (P / "beats.json").write_text(json.dumps(beats), encoding="utf-8")
    assert rv.review_gate(P)[0] == rv.EXIT_REVIEW_WAITING   # D30: the beat changed again, so it is asked again
    _answer(P, _row(P, patch={"opening_state": mine}))
    assert rv.review_gate(P)[0] == 0


def test_a_restage_in_a_later_review_reopens_an_earlier_fix(tmp_path, monkeypatch):
    P = _project(tmp_path)
    _answer(P, _row(P, patch={"opening_state": "Andre stands in noon light."}))
    assert rv.review_gate(P)[0] == 0
    _answer(P, _row(P, patch={"opening_state": "Andre stands in noon light."}),
            _row(P, "PROP_CUSTODY", {"action_summary": "Andre holds the rope."}, beat=1))
    rate, calls = rv.P.rate_manifest, []

    def red_once(manifest, bible):
        ratings = rate(manifest, bible)
        if not calls:
            next(iter(ratings.values()))["level"] = "RED"
        calls.append(1)
        return ratings

    def restage(beats, *_a, **_k):
        beats[0]["opening_state"] = "restaged"
        return [{"beat_id": beats[0]["beat_id"], "choice": "frame-out"}]

    monkeypatch.setattr(rv.P, "rate_manifest", red_once)
    monkeypatch.setattr(rv.P, "restage_red", restage)
    code, rep = rv.review_gate(P)
    assert code == rv.EXIT_REVIEW_OPEN
    assert [(f["class"], f["status"]) for f in _lens_rows(rep)] == [("TIME_OF_DAY_CONTRADICTION", "open"),
                                                                     ("PROP_CUSTODY", "fixed")]
    assert rv.review_gate(P, code_only=True)[0] == rv.EXIT_REVIEW_OPEN


def test_a_waived_finding_survives_a_code_only_run_after_its_answer_is_gone(tmp_path):
    P = _project(tmp_path)
    state = _answer(P, _row(P, "PROP_CUSTODY"))
    key = _lens_rows(rv.review_gate(P)[1])[0]["key"]
    _waive(P, {"key": key, "reason": "covered by the cut"})
    assert rv.review_gate(P)[0] == 0
    for t in state["lens_tasks"]:
        Path(t["answer"]).unlink()
    code, rep = rv.review_gate(P, code_only=True)
    assert code == 0 and [f["status"] for f in _lens_rows(rep)] == ["waived"]
    _waive(P)   # the lead takes the waiver back: the finding must come back with it
    assert rv.review_gate(P, code_only=True)[0] == rv.EXIT_REVIEW_OPEN and rv.keyframes_block(P)


def test_an_early_stop_with_a_rejected_answer_or_a_code_hard_still_blocks(tmp_path):
    P = _project(tmp_path)
    state = _answer(P, _row(P, patch={"dialogue": "never"}))
    code, rep = rv.review_gate(P)
    assert code == rv.EXIT_REVIEW_REJECTED and rep["keyframes_blocked"] and rv.keyframes_block(P)
    assert rep["summary"]["hard_open"] >= 1
    (tmp_path / "b").mkdir()
    P2 = _project(tmp_path / "b")
    state = _answer(P2, _row(P2, "REPEATED_BEAT"))
    next(Path(t["answer"]) for t in state["lens_tasks"] if t["lens"] == "generability").unlink()
    code, rep = rv.review_gate(P2)
    assert code == rv.EXIT_REVIEW_WAITING and rep["keyframes_blocked"] and rv.keyframes_block(P2)


def test_a_cached_row_without_a_severity_reads_as_an_unreadable_report(tmp_path):
    P = _project(tmp_path)
    _answer(P, _row(P))
    rv.review_gate(P)
    rep = json.loads((P / "PREPROD_REVIEW.json").read_text(encoding="utf-8"))
    for f in rep["findings"]:
        if f["source"] in rv.LENSES:
            del f["severity"]
    (P / "PREPROD_REVIEW.json").write_text(json.dumps(rep), encoding="utf-8")
    code, rep = rv.review_gate(P, code_only=True)
    assert code == rv.EXIT_REVIEW_OPEN
    assert "PRIOR_REVIEW_UNREADABLE" in {f["class"] for f in rv.hard_open(rep["findings"])}
