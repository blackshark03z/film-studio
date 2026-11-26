"""WP-B preprod fidelity: F14 authored world_rules survive the bible rebuild, S02 a scene cut at a chunk edge keeps one
scene id, Q06 an intercut location change is not a HARD LOCATION_JUMP, H15 opening-state name match ignores
possessive substring hits. Offline: tmp_path only."""
import copy
import json

from muse_studio.core import preprod as pp
from muse_studio.core import preprod_review as rv
from muse_studio.tests.test_preprod_fast import _bible, _beat, _prepared
from muse_studio.tests.test_preprod_review import _beat_mini, _bible_mini


# ------------------------------------------------------------------------------------------------ F14
def test_authored_world_rules_flags_survive_the_bible_rebuild():
    ans = _bible()
    ans["world_rules"].update({"causal_state_v1": True, "treatment_v1": True, "setting": "rural Georgia, 2020s"})
    wr = pp.build_story_bible(ans, "src.srt")["world_rules"]
    assert wr["causal_state_v1"] is True and wr["treatment_v1"] is True and wr["setting"] == "rural Georgia, 2020s"
    assert wr["visual_style"] == "photoreal 35mm" and wr["audio_policy"] == "native clip audio"


def test_the_two_world_rules_defaults_still_apply_and_the_answer_is_not_mutated():
    ans = _bible()
    ans["world_rules"] = {"blocking_v1": True}
    wr = pp.build_story_bible(ans, "src.srt")["world_rules"]
    assert wr["blocking_v1"] is True and wr["visual_style"] and wr["audio_policy"]
    assert ans["world_rules"] == {"blocking_v1": True}
    ans.pop("world_rules")
    assert set(pp.build_story_bible(ans, "src.srt")["world_rules"]) == {"visual_style", "audio_policy"}


# ------------------------------------------------------------------------------------------------ S02
def _two_chunk_project(tmp_path, second_loc="LOC_RING", second_first_action=None, second_chapter=None,
                       second_transition=None, second_opening=None, second_narration=None):
    """Two consecutive chunks that split the narration segments; every beat is a narration beat of scene 'S1'
    (the local id both chunk answers use)."""
    P, man, segs = _prepared(tmp_path)
    text_ids = [s["id"] for s in segs if s["kind"] == "text"]
    cut = len(text_ids) // 2
    base = man["chunks"][0]
    chunks = []
    for n, ids in enumerate((text_ids[:cut], text_ids[cut:]), start=1):
        ch = dict(base, chunk_id=f"chunk_{n:02d}", segment_ids=ids,
                  answer=str(P / "preprod" / "answers" / f"chunk_{n:02d}.json"))
        if n == 2 and second_chapter:
            ch["chapter_id"] = second_chapter
        chunks.append(ch)
    man = dict(man, chunks=chunks)
    bible = _bible()
    bible["locations"].append(dict(bible["locations"][0], id="LOC_ROAD", name="Road"))
    (P / "preprod" / "answers" / "bible.json").write_text(json.dumps(bible), encoding="utf-8")
    for n, ch in enumerate(chunks, start=1):
        beats = []
        for i, sid in enumerate(ch["segment_ids"]):
            kw = {"location": second_loc} if n == 2 else {}
            if n == 2 and i == 0:
                if second_first_action:
                    kw["action_summary"] = second_first_action
                if second_transition:
                    kw["transition_in"] = second_transition
                if second_opening:
                    kw["opening_state"] = second_opening
                if second_narration:
                    next(x for x in segs if x["id"] == sid)["text"] = second_narration
            beats.append(_beat("narration", [sid], **kw))
        (P / "preprod" / "answers" / f"chunk_{n:02d}.json").write_text(
            json.dumps({"chunk_id": ch["chunk_id"], "beats": beats}), encoding="utf-8")
    return P, man, segs


def _scene_ids(beats, chunk):
    ids = set(chunk["segment_ids"])
    return {b["scene_id"] for b in beats if set(b["segment_ids"]) & ids}


def test_a_scene_cut_at_a_chunk_edge_keeps_one_scene_id(tmp_path):
    P, man, segs = _two_chunk_project(tmp_path)
    _, beats, _ = pp.merge_answers(P, man, segs)
    assert {b["scene_id"] for b in beats} == {"chunk_01::S1"}
    # invariants: source order and one beat per segment kept, ids unique
    assert [s for b in beats for s in b["segment_ids"]] == sorted(s for b in beats for s in b["segment_ids"])
    assert [b["beat_id"] for b in beats] == [f"B{n:03d}" for n in range(1, len(beats) + 1)]


def test_a_new_location_a_time_cue_or_a_new_chapter_still_opens_a_new_scene(tmp_path):
    cases = {
        "location": dict(second_loc="LOC_ROAD"),
        "time cue": dict(second_first_action="Three hours later, Andre waits in the ring."),
        "fade": dict(second_transition="fade_in"),
        "chapter": dict(second_chapter="CH02"),
        "time cue only in opening_state": dict(second_opening="Three hours later, Andre waits in the ring, hands empty."),
        "time cue only in the source narration": dict(second_narration="The next morning, the ring was empty."),
    }
    for name, kw in cases.items():
        sub = tmp_path / name.replace(" ", "_")
        sub.mkdir()
        P, man, segs = _two_chunk_project(sub, **kw)
        _, beats, _ = pp.merge_answers(P, man, segs)
        first, second = (_scene_ids(beats, c) for c in man["chunks"])
        assert first == {"chunk_01::S1"} and second == {"chunk_02::S1"}, name


# ------------------------------------------------------------------------------------------------ Q06
def _jump(beats):
    return [f for f in rv.code_checks(beats, _bible_mini()) if f["class"] == "LOCATION_JUMP"]


def test_a_phone_intercut_inside_one_scene_is_not_a_location_jump():
    call = dict(location="LOC_2", dialogue="Are you there?", speaker="Bryce Holden", addressee="PHONE:Andre",
                contract="Bryce Holden -> Andre; phone; listener NONE; gaze looking screen-left")
    beats = [_beat_mini("B01"), _beat_mini("B02", **call), _beat_mini("B03")]     # A-B-A
    assert _jump(beats) == []
    parallel = [_beat_mini("B01"), _beat_mini("B02", location="LOC_2", transition_in="intercut"), _beat_mini("B03")]
    assert _jump(parallel) == []


def test_a_location_change_without_an_intercut_mark_is_still_hard():
    found = _jump([_beat_mini("B01"), _beat_mini("B02", location="LOC_2"), _beat_mini("B03")])
    assert [(f["beat_id"], f["severity"]) for f in found] == [("B02", "HARD"), ("B03", "HARD")]
    # a visible-listener contract is not a remote mode
    face = dict(location="LOC_2", dialogue="Hi.", speaker="Bryce Holden", addressee="CHAR_A",
                contract="Bryce Holden -> Andre Quinn; listener VISIBLE; gaze looking screen-left; props spare")
    assert len(_jump([_beat_mini("B01"), _beat_mini("B02", **face)])) == 1


# ------------------------------------------------------------------------------------------------ H15
def _bible_possessive():
    bible = _bible_mini()
    bible["characters"].append({"id": "CHAR_STUDENT", "name": "Bryce's student", "look_verbatim": "young"})
    return bible


def _unlisted(text, present, bible=None):
    beats = [_beat_mini("B01", opening_state=text, characters_present=present)]
    found = rv.code_checks(beats, bible or _bible_possessive())
    return sorted(f["finding"].split(" names ")[1].split(" (")[0] + "/" + f["finding"].split("(")[1].split(")")[0]
                  for f in found if f["class"] == "OPENING_STATE_UNLISTED_CHAR")


def test_a_possessive_name_is_not_matched_inside_another_characters_name():
    names = rv._first_names(_bible_possessive())
    assert names["CHAR_STUDENT"][0] == "Bryce's student" and names["CHAR_B"][0] == "Bryce"
    # student present, Bryce absent: "Bryce" inside "Bryce's student" is the student, not a missing Bryce
    assert _unlisted("Bryce's student stands at the ropes, hands empty.", ["CHAR_STUDENT"]) == []
    # Bryce present, student absent: the student is the real unlisted character
    assert _unlisted("Bryce's student stands at the ropes.", ["CHAR_B"]) == ["Bryce's student/CHAR_STUDENT"]


def test_real_unlisted_characters_still_fail_hard():
    assert _unlisted("Bryce stands at the ropes.", ["CHAR_A"]) == ["Bryce/CHAR_B"]
    assert _unlisted("Bryce's hands rest on the ropes.", ["CHAR_A"]) == ["Bryce/CHAR_B"]
    assert _unlisted("Bryce's student and Bryce wait.", ["CHAR_A"]) == ["Bryce's student/CHAR_STUDENT", "Bryce/CHAR_B"]
    assert _unlisted("Andre and Bryce's student stand.", ["CHAR_A", "CHAR_B"]) == ["Bryce's student/CHAR_STUDENT"]


def test_a_remote_word_outside_the_mode_segment_does_not_hide_a_location_jump():
    # PHONE is only a prop here: the mode segment says listener VISIBLE
    props = dict(location="LOC_2", dialogue="Hi.", speaker="Bryce Holden", addressee="CHAR_A",
                 contract="Bryce Holden -> Andre Quinn; listener VISIBLE; gaze looking screen-left; "
                          "props PROP_KEYS: held; PROP_PHONE: on the table")
    assert len(_jump([_beat_mini("B01"), _beat_mini("B02", **props)])) == 1
    # a character called "Pa" is not a public-address line, a dict contract is read by its mode
    pa = dict(location="LOC_2", dialogue="Hi.", addressee="Pa", contract="Bryce Holden -> Pa; face to face; listener VISIBLE")
    assert len(_jump([_beat_mini("B01"), _beat_mini("B02", **pa)])) == 1
    remote = dict(location="LOC_2", dialogue="Hi.", contract={"mode": "phone call", "listener": "NONE"})
    assert _jump([_beat_mini("B01"), _beat_mini("B02", **remote), _beat_mini("B03")]) == []


def test_a_curly_apostrophe_is_the_same_possessive_name():
    assert _unlisted("Bryce\u2019s student stands at the ropes.", ["CHAR_B"]) == ["Bryce's student/CHAR_STUDENT"]
    assert _unlisted("Bryce\u2019s student stands at the ropes.", ["CHAR_STUDENT"]) == []
    curly = _bible_possessive()
    curly["characters"][-1]["name"] = "Bryce\u2019s student"
    assert _unlisted("Bryce's student stands.", ["CHAR_B"], curly) == ["Bryce's student/CHAR_STUDENT"]


# ------------------------------------------------------------------------------------------------ beat_merge flag
def test_beat_merge_needs_the_json_true_not_a_string():
    from muse_studio.core import beat_merge as bm
    from muse_studio.core.screenplay_compiler import ScreenplayCompiler
    on = {"world_rules": {bm.KEY: True, ScreenplayCompiler.REQUEST_10S_KEY: True}}
    assert bm.enabled(on) is True
    for bad in ("false", "true", 1, "0"):
        assert bm.enabled({"world_rules": {bm.KEY: bad, ScreenplayCompiler.REQUEST_10S_KEY: True}}) is False


def test_a_scene_joined_across_a_chunk_edge_is_not_beat_merged_across_it():
    from muse_studio.core import beat_merge as bm
    from muse_studio.tests.test_beat_merge import _b, _bible as _merge_bible
    beats = [_b(1), _b(2, "Anna sets the cup down."), _b(3, "Anna leans on the desk.")]   # one scene id
    _, together = bm.merge_beats(beats, _merge_bible())
    assert together["beats_after"] < 3      # without a chunk edge the silent chain merges
    chunk_of = {"B001": "chunk_01", "B002": "chunk_01", "B003": "chunk_02"}
    out, rep = bm.merge_beats(beats, _merge_bible(), chunk_of=chunk_of)
    assert all(len({chunk_of[i] for i in b.get("merged_from") or [b["beat_id"]]}) == 1 for b in out)
    assert [b["beat_id"] for b in out][-1] == "B003" and rep["refusals"].get("different_chunk") == 1
