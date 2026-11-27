"""world_rules.set_facts_guard_v1: a location fact that feeds the still "Layout:" line must not name a character.

Found on farmer25_s3: set_facts placing named people made stills with strangers / a second copy. Offline: tmp_path only.
"""

import json

import pytest

from muse_studio.core import preprod as pp
from muse_studio.core import preprod_director as pd
from muse_studio.core import preprod_review as rv
from muse_studio.core import set_facts_guard as guard
from muse_studio.tests.test_preprod_fast import _write
from muse_studio.tests.test_preprod_review import _finished
from muse_studio.tests.test_wp_mf_preprod_director import _director_fix, _fake_model, no_fact_audit  # noqa: F401

CLEAN = "ring ropes cross from screen-left to screen-right"


def _mini(flag=True, facts=("Andre stands by the truck", "Holden Combat Academy gym"), **loc):
    bible = {
        "characters": [{"id": "CHAR_A", "name": "Andre Quinn"}, {"id": "CHAR_B", "name": "Bryce Holden"}],
        "locations": [{"id": "LOC_GYM", "name": "Holden Combat Academy", "set_facts": list(facts), **loc}],
    }
    if flag is not None:
        bible["world_rules"] = {guard.FLAG: flag}
    return bible


def _load(P, name):
    return json.loads((P / name).read_text(encoding="utf-8"))


def _edit_bible(P, flag, facts):
    bible = _load(P, "story_bible.json")
    if flag is not None:
        bible.setdefault("world_rules", {})[guard.FLAG] = flag
    bible["locations"][0]["set_facts"] = facts
    (P / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")


# ------------------------------------------------------------------------------------------------ matching
def test_a_named_fact_offends_and_a_location_name_does_not():
    rows = guard.offending(_mini())
    assert [(r["location_id"], r["field"], r["index"], r["characters"]) for r in rows] == [
        ("LOC_GYM", "set_facts", 0, ["CHAR_A (Andre Quinn)"])]
    text = guard.message(rows[0])
    for part in ("story_bible.json", "LOC_GYM", "set_facts[0]", "Andre Quinn", "Andre stands by the truck"):
        assert part in text


def test_alias_reverse_facts_and_a_bare_shared_word_offend():
    bible = _mini(facts=["the cage at screen-left; Holden waits", "mats at screen-right"],
                  reverse_facts=["Dre leans on the door"])
    bible["characters"][0]["aliases"] = ["Dre"]
    assert [(guard.ref(r), r["characters"]) for r in guard.offending(bible)] == [
        ("LOC_GYM.set_facts[0]", ["CHAR_B (Bryce Holden)"]),
        ("LOC_GYM.reverse_facts[0]", ["CHAR_A (Andre Quinn)"])]


def test_the_article_of_a_role_name_names_nobody():
    bible = _mini(facts=["the cage stands at screen-left", "the Referee's stool at screen-right"])
    bible["characters"].append({"id": "CHAR_R", "name": "The Referee"})
    assert [r["index"] for r in guard.offending(bible)] == [1]


@pytest.mark.parametrize("flag", [None, False, "true", 1])
def test_only_json_true_turns_the_guard_on(flag):
    assert not guard.enabled(_mini(flag))
    assert rv._set_fact_rows(_mini(flag)) == []


# ------------------------------------------------------------------------------------------------ review gate
def test_review_gate_reports_one_hard_finding_per_offending_fact(tmp_path):
    P = _finished(tmp_path)
    _edit_bible(P, True, ["Andre stands by the truck", "Bryce at screen-right", CLEAN])
    code, rep = rv.review_gate(P, code_only=True)
    rows = [f for f in rep["findings"] if f["class"] == guard.CODE]
    assert code == rv.EXIT_REVIEW_OPEN and rep["keyframes_blocked"]
    assert [(f["severity"], f["status"], f["fact_ref"]) for f in rows] == [
        ("HARD", "open", "LOC_RING.set_facts[0]"), ("HARD", "open", "LOC_RING.set_facts[1]")]
    found = [f for f in pd.open_findings(P) if f["class"] == guard.CODE]
    assert [f["key"] for f in found] == ["code|SET_FACT_NAMES_CHARACTER|-|-|LOC_RING.set_facts[0]",
                                        "code|SET_FACT_NAMES_CHARACTER|-|-|LOC_RING.set_facts[1]"]
    assert {f["s"] for f in found} == {"S1"}
    assert rep["checks_version"] == rv.CHECKS_VERSION_S1


def test_flag_off_review_and_director_task_are_unchanged(tmp_path):
    P = _finished(tmp_path)
    _edit_bible(P, None, ["Andre stands by the truck"])
    _, absent = rv.review_gate(P, code_only=True)
    absent_task = pd.write_director_task(P, 1, pd.open_findings(P)).read_text(encoding="utf-8")
    _edit_bible(P, False, ["Andre stands by the truck"])
    _, off = rv.review_gate(P, code_only=True)
    assert off["findings"] == absent["findings"] and off["checks_version"] == absent["checks_version"]
    assert not [f for f in off["findings"] if f["class"] == guard.CODE or "fact_ref" in f]
    off_task = pd.write_director_task(P, 1, pd.open_findings(P)).read_text(encoding="utf-8")
    assert off_task == absent_task and guard.OP not in off_task
    assert pd.finding_key({"source": "code", "class": "X"}) == "code|X|-|-"


# ------------------------------------------------------------------------------------------------ director op
def _apply(bible, op, answering=True):
    new, _, _, errs = pd.apply_ops(bible, [], [op], [], open_keys={} if answering else None)
    return new, errs


def _op(facts, field="set_facts", lid="LOC_GYM"):
    return {"op": guard.OP, "location_id": lid, "field": field, "facts": facts}


def test_location_facts_rewrites_one_list_and_refuses_a_character():
    bible = _mini()
    new, errs = _apply(bible, _op([f" {CLEAN} "]))
    assert not errs and new["locations"][0]["set_facts"] == [CLEAN]
    assert bible["locations"][0]["set_facts"][0] == "Andre stands by the truck"   # a copy is patched
    assert guard.offending(new) == []
    new, errs = _apply(bible, _op([], "reverse_facts"))
    assert not errs and new["locations"][0]["reverse_facts"] == []
    for bad, words in ((_op(["Bryce by the door"]), "still names CHAR_B"), (_op([]), "at least one"),
                       (_op([CLEAN], "look_verbatim"), "field must be"), (_op([CLEAN], lid="LOC_NO"), "location id"),
                       (_op("a string"), "list of non-empty strings")):
        _, errs = _apply(bible, bad)
        assert errs and words in errs[0], (bad, errs)


def test_location_facts_is_not_offered_with_the_flag_off_but_an_accepted_patch_replays():
    off = _mini(False)
    _, errs = _apply(off, _op([CLEAN]))
    assert errs == [f"ops[0]: op must be one of {pd.OPS}"]
    new, errs = _apply(off, _op([CLEAN]), answering=False)
    assert not errs and new["locations"][0]["set_facts"] == [CLEAN]
    _, errs = _apply(_mini(), {"op": "nope"})
    assert guard.OP in errs[0]


def test_director_task_lists_the_offending_lists(tmp_path):
    P = _finished(tmp_path)
    _edit_bible(P, True, ["Andre stands by the truck", CLEAN])
    rv.review_gate(P, code_only=True)
    text = pd.write_director_task(P, 1, pd.open_findings(P)).read_text(encoding="utf-8")
    assert f'"op": "{guard.OP}"' in text
    assert f'- LOC_RING set_facts = ["Andre stands by the truck", "{CLEAN}"]' in text
    assert "code|SET_FACT_NAMES_CHARACTER|-|-|LOC_RING.set_facts[0]" in text


def test_two_letter_names_are_caught_case_sensitively():
    bible = _mini(facts=["Li stands by the truck", "a li of paint on the wall", "Dr and In signs at screen-left",
                         "DJ booth at screen-right", "the Bo Diner counter", "Bo waits at the diner door"])
    bible["characters"] = [{"id": "CHAR_L", "name": "Li"}, {"id": "CHAR_W", "name": "Dr. Wu"},
                           {"id": "CHAR_G", "name": "Girl In Red"}, {"id": "CHAR_D", "name": "Max", "aliases": "DJ"},
                           {"id": "CHAR_B", "name": "Bo Reed"}]
    bible["locations"].append({"id": "LOC_DINER", "name": "Bo Diner Counter"})
    assert [(r["index"], r["characters"]) for r in guard.offending(bible)] == [
        (0, ["CHAR_L (Li)"]), (3, ["CHAR_D (Max)"]), (5, ["CHAR_B (Bo Reed)"])]
    assert guard.named_in("Wu leans on the rail", bible) == ["CHAR_W (Dr. Wu)"]
    assert guard.named_in("Bo sits on a stool", bible) == ["CHAR_B (Bo Reed)"]
    _, errs = _apply(bible, _op(["Li by the door"]))
    assert errs and "still names CHAR_L" in errs[0]
    # review round 2: a place word elsewhere in the clause does not hide the name; an article is not a name
    assert guard.named_in("Bo stands at the diner door", bible) == ["CHAR_B (Bo Reed)"]
    bible["characters"].append({"id": "CHAR_N", "name": "An Nguyen"})
    assert guard.named_in("An iron gate stands screen-left", bible) == []
    assert guard.named_in("Nguyen stands screen-left", bible) == ["CHAR_N (An Nguyen)"]


def test_a_refinish_keeps_the_guard_of_the_current_bible(tmp_path):
    P = _finished(tmp_path)
    _edit_bible(P, True, ["ring ropes at screen-left"])
    code, rep = pp.finish(P, force=True)   # the answer does not carry the flag, the current bible does
    assert code == 0, rep.get("error") or rep.get("validation")
    assert guard.enabled(_load(P, "story_bible.json"))
    _edit_bible(P, False, ["ring ropes at screen-left"])
    assert pp.finish(P, force=True)[0] == 0 and not guard.enabled(_load(P, "story_bible.json"))


# ------------------------------------------------------------------------------------------------ bible task + loop
def _seed(P, **rules):
    P.mkdir(parents=True, exist_ok=True)
    (P / "story_bible.json").write_text(json.dumps({"world_rules": rules}), encoding="utf-8")


def _bible_task(tmp_path, name, **rules):
    P = tmp_path / name
    if rules:
        _seed(P, **rules)
    pp.prepare(P, _write(tmp_path), title="T")
    text = (P / "preprod" / "tasks" / "bible_task.md").read_text(encoding="utf-8")
    return text.replace(P.resolve().as_posix(), "<P>")


def test_bible_task_forbids_names_only_with_the_flag(tmp_path):
    absent = _bible_task(tmp_path, "a")
    off = _bible_task(tmp_path, "b", **{guard.FLAG: False})
    on = _bible_task(tmp_path, "c", **{guard.FLAG: True})
    assert off == absent and guard.RULE_OFF in absent and guard.RULE_ON not in absent
    assert guard.RULE_ON in on and on == absent.replace(guard.RULE_OFF, guard.RULE_ON)


def test_model_first_loop_rewrites_the_offending_set_facts(tmp_path, no_fact_audit):  # noqa: F811
    P = tmp_path / "proj"
    _seed(P, **{pd.FLAG: True, guard.FLAG: True})
    pp.prepare(P, _write(tmp_path))
    segs = _load(P, "preprod/segments.json")
    man = _load(P, "preprod/manifest.json")
    seen = []

    def director(P, rnd, prompt):
        others = "\n".join(line for line in prompt.splitlines() if f"|{guard.CODE}|" not in line)
        answer = _director_fix(P, rnd, others)
        if f"|{guard.CODE}|" in prompt:
            seen.append(rnd)
            answer["ops"].append(_op([CLEAN], lid="LOC_RING"))
        return answer

    code, info = pd.auto_run(P, _fake_model(P, segs, man, director=director))
    report = _load(P, "preprod/director/MODEL_FIRST_REPORT.json")
    assert any(guard.CODE in k for k in report["reviews"][0]["keys"]), report["reviews"]
    assert seen == [1] and code in (pd.EXIT_PASS, pd.EXIT_WARN), info["summary"]
    assert not [f for f in report["open"] if f["class"] == guard.CODE]
    assert _load(P, "story_bible.json")["locations"][0]["set_facts"] == [CLEAN]
    assert pp.finish(P)[0] == 0   # a plain re-finish replays the accepted patch
    assert _load(P, "story_bible.json")["locations"][0]["set_facts"] == [CLEAN]
