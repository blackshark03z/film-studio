"""WP-C (addressee_v1) + WP-R (persona_v1), phase 1: preprod schema, the shared addressee / persona modules, the staging
reaction line and the director_wiring hash. Flag off = today's output. Offline: tmp_path only."""
import copy
import json

from muse_studio.core import addressee as ad
from muse_studio.core import director_wiring as dw
from muse_studio.core import persona as pe
from muse_studio.core import preprod as pp
from muse_studio.core.staging import plan_staging
from muse_studio.tests.test_preprod_fast import LOOK, _beat, _bible, _fake_answers, _good_beats, _prepared

NAMES = {"CHAR_ANDRE": "Andre", "CHAR_BRYCE": "Bryce", "CHAR_MAE": "Mae"}


# ------------------------------------------------------------------------------------------------ addressee module
def test_resolve_authored_wins_and_one_other_is_the_default():
    assert ad.resolve("CHAR_ANDRE", ["CHAR_ANDRE", "CHAR_BRYCE"], [], "CHAR_MAE") == ("CHAR_MAE", ad.AUTHORED)
    assert ad.resolve("CHAR_ANDRE", ["CHAR_ANDRE", "CHAR_BRYCE"]) == ("CHAR_BRYCE", ad.ONE_OTHER)
    assert ad.resolve("CHAR_ANDRE", ["CHAR_ANDRE"], ["CHAR_ANDRE", "CHAR_MAE"]) == ("CHAR_MAE", ad.ONE_OTHER)
    assert ad.resolve("CHAR_ANDRE", ["CHAR_ANDRE"], ["CHAR_ANDRE"]) == (None, ad.NONE)


def test_three_people_without_an_addressee_is_ambiguous_not_guessed():
    assert ad.resolve("CHAR_ANDRE", ["CHAR_ANDRE", "CHAR_BRYCE", "CHAR_MAE"]) == (None, ad.AMBIGUOUS)
    assert ad.resolve("CHAR_ANDRE", ["CHAR_ANDRE"], ["CHAR_BRYCE", "CHAR_MAE"]) == (None, ad.AMBIGUOUS)
    assert ad.resolve("CHAR_ANDRE", ["CHAR_ANDRE", "CHAR_BRYCE"], ["CHAR_MAE"]) == ("CHAR_BRYCE", ad.ONE_OTHER)


def test_gaze_line_and_its_reverse_name_each_other_on_opposite_sides():
    assert ad.gaze_line("CHAR_ANDRE", "CHAR_BRYCE", "screen-left", NAMES) == "Andre speaks to Bryce, screen-left."
    assert ad.reverse_gaze_line("CHAR_ANDRE", "CHAR_BRYCE", "screen-right", NAMES) == "Bryce looks at Andre, screen-right."
    assert ad.gaze_line("CHAR_ANDRE", "SELF", "screen-left", NAMES) == "Andre speaks aloud to no one in particular."
    assert ad.gaze_line("CHAR_ANDRE", "PHONE:CHAR_MAE", None, NAMES) == "Andre speaks to Mae on the phone."
    assert ad.gaze_line("CHAR_ANDRE", None, "screen-left", NAMES) is None
    assert ad.reverse_gaze_line("CHAR_ANDRE", "CROWD", "screen-left", NAMES) is None   # a token has no face to place


def test_ambiguous_beats_lists_three_person_dialogue_without_addressee():
    beats = [{"beat_id": "B1", "dialogue": "x", "characters_present": list(NAMES)},
             {"beat_id": "B2", "dialogue": "x", "characters_present": list(NAMES), "addressee": "CHAR_MAE"},
             {"beat_id": "B3", "dialogue": "x", "characters_present": ["CHAR_ANDRE", "CHAR_MAE"]},
             {"beat_id": "B4", "characters_present": list(NAMES)}]
    assert ad.ambiguous_beats(beats) == ["B1"]


# ------------------------------------------------------------------------------------------------ chunk schema + task text
def test_flag_off_schemas_and_rules_are_unchanged():
    assert "gaze_target" not in pp.chunk_schema()["properties"]["beats"]["items"]["properties"]
    assert "traits" not in pp.bible_schema()["properties"]["characters"]["items"]["properties"]
    assert pp.chunk_schema() == pp.chunk_schema(addressee=False) and pp.bible_schema() == pp.bible_schema(persona=False)


def test_flag_on_schemas_gain_the_optional_fields_only():
    cp = pp.chunk_schema(addressee=True)["properties"]["beats"]["items"]
    assert "gaze_target" in cp["properties"] and "gaze_target" not in cp["required"]
    bp = pp.bible_schema(persona=True)["properties"]["characters"]["items"]
    assert {"traits", "emotion_line", "reaction_rules"} <= set(bp["properties"])
    assert not {"traits", "emotion_line", "reaction_rules"} & set(bp["required"])


def _write_flag(P, **rules):
    P.mkdir(parents=True, exist_ok=True)
    (P / "story_bible.json").write_text(json.dumps({"world_rules": rules}), encoding="utf-8")


def test_task_text_gains_the_rules_only_when_the_project_bible_has_the_flag(tmp_path):
    (tmp_path / "off").mkdir()
    P, man, _ = _prepared(tmp_path / "off")
    off_chunk = (P / "preprod" / "tasks" / f"{man['chunks'][0]['chunk_id']}_task.md").read_text(encoding="utf-8")
    off_bible = (P / "preprod" / "tasks" / "bible_task.md").read_text(encoding="utf-8")
    assert "addressee_v1" not in off_chunk and "persona_v1" not in off_bible

    on = tmp_path / "on"
    on.mkdir()
    _write_flag(on / "proj", addressee_v1=True, persona_v1=True)
    P2, man2, _ = _prepared(on)
    assert "addressee_v1" in (P2 / "preprod" / "tasks" / f"{man2['chunks'][0]['chunk_id']}_task.md").read_text(encoding="utf-8")
    assert "persona_v1" in (P2 / "preprod" / "tasks" / "bible_task.md").read_text(encoding="utf-8")


# ------------------------------------------------------------------------------------------------ validation
def _chunk_and_segs(tmp_path):
    P, man, segs = _prepared(tmp_path)
    return man["chunks"][0], {s["id"]: s for s in segs}


def _three_bible(**rules):
    b = _bible()
    b["characters"].append(dict(b["characters"][0], id="CHAR_MAE", name="Mae Ortiz", axis_gaze="looking screen-right"))
    b["world_rules"].update(rules)
    return b


def _dlg_answer(chunk, seg_by_id, **beat_kw):
    ids = chunk["segment_ids"]
    dlg = next(i for i in ids if seg_by_id[i]["kind"] == "text" and seg_by_id[i]["text"].startswith("Mr."))
    beats = []
    for i in ids:
        if i == dlg:
            beats.append(_beat("dialogue", [i], speaker="CHAR_ANDRE",
                               characters_present=["CHAR_ANDRE", "CHAR_BRYCE", "CHAR_MAE"], **beat_kw))
        elif seg_by_id[i]["kind"] == "sound":
            beats.append(_beat("sound", [i]))
        else:
            beats.append(_beat("narration", [i]))
    return {"chunk_id": chunk["chunk_id"], "beats": beats}


def test_validate_chunk_warns_on_a_three_person_beat_without_addressee_only_with_the_flag(tmp_path):
    chunk, seg_by_id = _chunk_and_segs(tmp_path)
    ans = _dlg_answer(chunk, seg_by_id)
    _, warn_off = pp.validate_chunk(ans, chunk, seg_by_id, _three_bible())
    _, warn_on = pp.validate_chunk(ans, chunk, seg_by_id, _three_bible(addressee_v1=True))
    assert not any("ADDRESSEE_AMBIGUOUS" in w for w in warn_off)
    assert any("ADDRESSEE_AMBIGUOUS" in w for w in warn_on)
    ok = _dlg_answer(chunk, seg_by_id, addressee="CHAR_BRYCE", gaze_target="CHAR_BRYCE")
    err, warn = pp.validate_chunk(ok, chunk, seg_by_id, _three_bible(addressee_v1=True))
    assert not err and not any("ADDRESSEE_AMBIGUOUS" in w for w in warn)


def test_validate_chunk_rejects_a_bad_addressee_with_the_flag_only(tmp_path):
    chunk, seg_by_id = _chunk_and_segs(tmp_path)
    for bad in ("CHAR_NOBODY", "CHAR_ANDRE"):       # unknown id; the speaker himself
        ans = _dlg_answer(chunk, seg_by_id, addressee=bad)
        assert any("addressee" in e for e in pp.validate_chunk(ans, chunk, seg_by_id, _three_bible(addressee_v1=True))[0])
        assert not any("addressee" in e for e in pp.validate_chunk(ans, chunk, seg_by_id, _three_bible())[0])
    ok = _dlg_answer(chunk, seg_by_id, addressee="PHONE:CHAR_MAE")
    assert not pp.validate_chunk(ok, chunk, seg_by_id, _three_bible(addressee_v1=True))[0]


# ------------------------------------------------------------------------------------------------ merge
def _merge(tmp_path, bible, beat_kw):
    P, man, segs = _prepared(tmp_path)
    base = _good_beats(segs)

    def build(ch):
        out = base(ch)
        for b in out:
            if b.get("speaker") == "CHAR_ANDRE":
                b.update(beat_kw)
        return out
    _fake_answers(P, segs, man, build)
    (P / "preprod" / "answers" / "bible.json").write_text(json.dumps(bible), encoding="utf-8")
    return pp.merge_answers(P, man, segs)


def _andre(beats):
    return next(b for b in beats if b.get("speaker") == "Andre Quinn")


def test_merge_flag_off_keeps_the_first_other_default_even_with_three_people(tmp_path):
    kw = {"characters_present": ["CHAR_ANDRE", "CHAR_BRYCE", "CHAR_MAE"]}
    _, beats, stats = _merge(tmp_path, _three_bible(), kw)
    a = _andre(beats)
    assert a["addressee"] == "CHAR_BRYCE" and "gaze_target" not in a and "addressee_ambiguous" not in stats


def test_merge_flag_on_does_not_guess_with_three_people(tmp_path):
    kw = {"characters_present": ["CHAR_ANDRE", "CHAR_BRYCE", "CHAR_MAE"]}
    _, beats, stats = _merge(tmp_path, _three_bible(addressee_v1=True), kw)
    a = _andre(beats)
    assert "addressee" not in a and "gaze_target" not in a and a["listener_anchor"] == "NONE"
    assert len(stats["addressee_ambiguous"]) == 1


def test_merge_flag_on_two_people_default_and_authored_gaze_target(tmp_path):
    _, beats, stats = _merge(tmp_path, _three_bible(addressee_v1=True), {})
    a = _andre(beats)
    assert a["addressee"] == "CHAR_BRYCE" and a["gaze_target"] == "CHAR_BRYCE" and "addressee_ambiguous" not in stats
    (tmp_path / "x").mkdir()
    _, beats, _ = _merge(tmp_path / "x", _three_bible(addressee_v1=True), {"addressee": "CHAR_MAE", "gaze_target": "LENS",
                         "characters_present": ["CHAR_ANDRE", "CHAR_BRYCE", "CHAR_MAE"]})
    a = _andre(beats)
    assert a["addressee"] == "CHAR_MAE" and a["gaze_target"] == "LENS"


# ------------------------------------------------------------------------------------------------ persona module + bible
PERSONA = {"traits": ["quiet, slow to anger", "stands with weight on the heels", "rubs one thumb on the knuckles",
                      "never looks away first"],
           "emotion_line": "anger: goes still, jaw tight, never shouts\nfear: breath held, eyes drop",
           "reaction_rules": ["jaw tight, eyes steady on the speaker", "does not nod"]}


def test_persona_fields_enter_the_bible_only_with_the_flag():
    ans = _bible()
    ans["characters"][0].update(copy.deepcopy(PERSONA))
    off = pp.build_story_bible(ans, "s.srt")["characters"][0]
    assert not {"traits", "emotion_line", "reaction_rules"} & set(off)
    ans["world_rules"]["persona_v1"] = True
    on = pp.build_story_bible(ans, "s.srt")["characters"][0]
    assert on["traits"] == PERSONA["traits"] and on["reaction_rules"] == PERSONA["reaction_rules"]
    assert on["emotion_line"].startswith("anger:")
    assert "traits" not in pp.build_story_bible(ans, "s.srt")["characters"][1]   # no field -> no key


def test_validate_bible_checks_persona_types_only_with_the_flag():
    ans = _bible()
    ans["characters"][0]["traits"] = "not a list"
    assert not any("traits" in e for e in pp.validate_bible(ans, [])[0])
    ans["world_rules"]["persona_v1"] = True
    assert any("traits" in e for e in pp.validate_bible(ans, [])[0])
    ans["characters"][0]["traits"] = ["one", "two"]
    err, warn = pp.validate_bible(ans, [])
    assert not any("traits" in e for e in err) and any("traits" in w for w in warn)


def test_persona_text_helpers():
    c = copy.deepcopy(PERSONA)
    assert pe.traits_text(c).startswith("quiet, slow to anger; stands")
    assert pe.emotion_behaviour(c, "Andre is angry at the shove") is None      # "angry" is not the entry word "anger"
    assert pe.emotion_behaviour(c, "rising anger under the calm") == "goes still, jaw tight, never shouts"
    assert pe.reaction_rule(c, "") == "jaw tight, eyes steady on the speaker"
    assert pe.reaction_text(c, "Bryce", "") == "Bryce listens without a word: jaw tight, eyes steady on the speaker."
    assert pe.reaction_text({}, "Bryce") is None and pe.traits_text(None) == ""


# ------------------------------------------------------------------------------------------------ staging
def _staging_bible(persona, rules=("jaw tight, eyes steady on the speaker",)):
    char = {"id": "CHAR_B", "name": "Bryce", "axis_gaze": "looking screen-left"}
    if rules:
        char["reaction_rules"] = list(rules)
    return {"world_rules": {"persona_v1": True} if persona else {},
            "characters": [{"id": "CHAR_A", "name": "Andre"}, char], "props_ledger": []}


def _beat_with_reaction(**extra):
    reaction = {"kind": "reaction", "purpose": "Hold on the listener.", "source_field": "dialogue",
                "source_excerpt": "Say it again.", "character_id": "CHAR_B", **extra}
    beats = [{"beat_id": f"B{n}", "shot_id": f"S{n}", "chapter_id": "CH01", "location": "LOC_X", "scene_id": "S",
              "dialogue": "Say it again.", "speaker": "Andre", "characters_present": ["CHAR_A", "CHAR_B"]}
             for n in range(1, 6)]   # 5 beats: the optional-coverage budget is 20% of the beats
    beats[0]["staging"] = reaction
    return beats


def _reaction_shot(bible, beats):
    shots, review = plan_staging(bible, beats, include_optional=True)
    assert [r["outcome"] for r in review] == ["planned"], review
    return next(s for s in shots if s.get("cutaway_type") == "reaction")


def test_reaction_uses_the_listener_rule_with_persona_on_and_the_stock_line_off():
    stock = "Bryce silently takes in the line with a restrained reaction."
    assert _reaction_shot(_staging_bible(False), _beat_with_reaction())["action_summary"] == stock
    assert _reaction_shot(_staging_bible(True, rules=()), _beat_with_reaction())["action_summary"] == stock
    shot = _reaction_shot(_staging_bible(True), _beat_with_reaction())
    assert shot["action_summary"] == "Bryce listens without a word: jaw tight, eyes steady on the speaker."
    assert shot["target_trim_duration_s"] == 2.5


def test_authored_visible_behavior_wins_over_the_persona_rule():
    shot = _reaction_shot(_staging_bible(True), _beat_with_reaction(visible_behavior="Bryce laughs once, short."))
    assert shot["action_summary"] == "Bryce laughs once, short."


def test_flag_off_reaction_shot_is_identical_with_or_without_the_persona_fields():
    with_rules = _reaction_shot(_staging_bible(False), _beat_with_reaction())
    without = _reaction_shot(_staging_bible(False, rules=()), _beat_with_reaction())
    assert with_rules == without


# ------------------------------------------------------------------------------------------------ resume hash
def test_inputs_hash_ignores_the_new_fields_unless_their_flag_is_on():
    b = _bible()
    base = dw.inputs_sha256(b)
    b2 = copy.deepcopy(b)
    b2["characters"][0].update(copy.deepcopy(PERSONA))
    assert dw.inputs_sha256(b2) == base                         # flag off: a persona edit never stales the pass
    b["world_rules"]["persona_v1"] = True
    b2["world_rules"]["persona_v1"] = True
    assert dw.inputs_sha256(b) != dw.inputs_sha256(b2)          # flag on: it does
    b3 = copy.deepcopy(b2)
    b3["characters"][0]["reaction_rules"] = ["something else"]
    assert dw.inputs_sha256(b3) != dw.inputs_sha256(b2)
    c = _bible()
    c["world_rules"]["addressee_v1"] = True
    assert dw.inputs_sha256(c) != base


# ------------------------------------------------------------------------------------------------ review fixes
def test_flags_set_only_in_story_bible_json_survive_validation_and_rebuild(tmp_path):
    _write_flag(tmp_path / "proj", addressee_v1=True, persona_v1=True)
    answer = _three_bible()                                    # the answer itself carries no flag
    answer["characters"][0].update(copy.deepcopy(PERSONA))
    kw = {"characters_present": ["CHAR_ANDRE", "CHAR_BRYCE", "CHAR_MAE"], "performance": "Andre smiles."}
    bible, beats, stats = _merge(tmp_path, answer, kw)
    assert bible["world_rules"]["addressee_v1"] is True and bible["world_rules"]["persona_v1"] is True
    assert bible["characters"][0]["traits"] == PERSONA["traits"]
    a = _andre(beats)
    assert "addressee" not in a and len(stats["addressee_ambiguous"]) == 1
    assert a["performance"] == "Andre smiles."
    assert "->" not in a["contract"] and "no one" not in a["contract"]
    result = pp.validate_answers(tmp_path / "proj")
    assert any("ADDRESSEE_AMBIGUOUS" in w for w in result["warnings"])


def test_flag_off_merge_ignores_performance_and_keeps_the_contract_arrow(tmp_path):
    _, beats, _ = _merge(tmp_path, _three_bible(), {"performance": "Andre smiles."})
    a = _andre(beats)
    assert "performance" not in a and a["contract"].startswith("Andre Quinn -> ")


def test_a_later_arrival_is_not_the_listener_of_an_earlier_solo_line(tmp_path):
    _, beats, _ = _merge(tmp_path, _three_bible(addressee_v1=True), {"characters_present": ["CHAR_ANDRE"]})
    first = _andre(beats)
    earlier = beats[:beats.index(first)]
    seen = {c for b in earlier if b["scene_id"] == first["scene_id"] for c in b["characters_present"]} - {"CHAR_ANDRE"}
    assert first.get("addressee") == (next(iter(seen)) if len(seen) == 1 else None)


def test_malformed_cast_is_rejected_without_a_crash(tmp_path):
    chunk, seg_by_id = _chunk_and_segs(tmp_path)
    ans = _dlg_answer(chunk, seg_by_id)
    next(b for b in ans["beats"] if b.get("speaker"))["characters_present"] = 1
    assert pp.validate_chunk(ans, chunk, seg_by_id, _three_bible(addressee_v1=True))[0]
