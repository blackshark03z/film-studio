"""WP-S3 take chaining: continuity state, chain plan, refresh (ref/cap/idempotence/guards), annotate, check, CLI."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from muse_studio.core import take_chaining as tc
from muse_studio.core.design_check import render_fingerprint, resolve_paths
from muse_studio.core.screenplay_compiler import ScreenplayCompiler

ANCHOR_A, ANCHOR_M = "assets/anchors/CHAR_ANDRE.png", "assets/anchors/CHAR_MIA.png"
PLATE = "assets/keyframes/LOC_BARN__master_plate.png"
PROMPT = "Wide barn shot. Look. [0-4s] Andre waits. [4-8s] He turns."

BIBLE = {
    "world_rules": {tc.FLAG: True},
    "characters": [
        {"id": "ANDRE", "name": "Andre Quinn", "look_verbatim": "Andre is tall.",
         "wardrobe_by_chapter": {"CH01-CH03": "grey hoodie"}},
        {"id": "MIA", "name": "Mia Tran", "look_verbatim": "Mia is short."},
    ],
    "locations": [
        {"id": "BARN", "name": "Barn", "look_verbatim": "An old barn interior with hay bales.",
         "lighting_mood": "hard rig light"},
        {"id": "YARD", "name": "Yard", "look_verbatim": "A farm yard under a grey sky, rain falling."},
    ],
    "props_ledger": [
        {"id": "PROP_TOWEL", "name": "white towel",
         "state_tracking": {"B02-B03": "Andre is holding the white towel", "B05": "The white towel lies on the bench"}},
    ],
}


def shot(i, chars=("ANDRE",), loc="BARN", chapter="CH01", **kw):
    base = {
        "shot_id": f"S{i}", "order": i, "beat_id": f"B{i:02d}", "chapter_id": chapter, "location": loc,
        "characters_present": list(chars), "compiled_prompt": PROMPT, "first_frame_path": f"assets/ff/S{i}.png",
        "extra_refs": [ANCHOR_A], "duration_s": 8, "audio_mode": "native_drama", "dialogue": None, "speaker": None,
        "lighting_mood": None, "transition_in": "cut", "is_flashback": False, "scene_card_overlay": None,
        "action_summary": "Andre waits.", "shot_role": "reaction_or_action", "wardrobe_resolved": "grey hoodie", "target_trim_duration_s": None,
    }
    base.update(kw)
    return base


def beats_for(shots, **by_beat):
    return [dict({"beat_id": s["beat_id"], "chapter_id": s["chapter_id"]}, **by_beat.get(s["beat_id"], {})) for s in shots]


# ------------------------------------------------------------------------------------------------ continuity state
def test_enabled_flag():
    assert tc.enabled(BIBLE) and not tc.enabled({}) and not tc.enabled({"world_rules": {tc.FLAG: False}})
    assert not tc.enabled({"world_rules": None})


def test_state_derivation_inheritance_reset_and_override():
    shots = [
        shot(1, action_summary="Andre, bruised wrist, wipes his face.", opening_state="late at night"),
        shot(2, action_summary="He stands, sweaty shirt clings."),
        shot(3, action_summary="He waits."),
        shot(4, transition_in="dissolve", wardrobe_resolved="blue coat", action_summary="Andre reads."),
        shot(5, action_summary="Andre exhales."),
    ]
    beats = beats_for(shots, B05={"continuity": {"time_of_day": "dawn", "light": False,
                                                 "characters": {"ANDRE": {"injury": False, "dirty": "mud on boots"}}}})
    st = tc.continuity_states(BIBLE, beats, shots)
    s1, s2, s3, s4, s5 = (st[f"S{i}"] for i in range(1, 6))
    assert s1["time_of_day"] == "night" and s1["light"] == "hard rig light" and s1["weather"] == "indoors, dry"
    assert s1["characters"]["ANDRE"]["injury"] == "bruised wrist"
    assert s1["characters"]["ANDRE"]["wardrobe"] == "grey hoodie" and s1["characters"]["ANDRE"]["wardrobe_id"]
    assert s2["time_of_day"] == "night"  # inherited within the scene
    assert s2["characters"]["ANDRE"]["wet"] == "sweaty shirt clings"
    assert s2["characters"]["ANDRE"]["injury"] == "bruised wrist"  # film-wide until cleared
    assert s2["characters"]["ANDRE"]["held_props"] == ["white towel"]  # beat window B02-B03
    assert s3["characters"]["ANDRE"]["held_props"] == ["white towel"] and s3["scene_key"] == s1["scene_key"]
    assert s4["scene_key"][2] == s1["scene_key"][2] + 1  # dissolve = new scene
    assert s4["characters"]["ANDRE"]["held_props"] == []  # new scene resets held props
    assert s4["characters"]["ANDRE"]["wet"] is None  # wardrobe id changed on the new scene
    assert s4["characters"]["ANDRE"]["injury"] == "bruised wrist"
    assert s4["time_of_day"] is None  # not inherited across a scene break
    assert s5["time_of_day"] == "dawn" and s5["light"] is None
    assert s5["characters"]["ANDRE"]["injury"] is None and s5["characters"]["ANDRE"]["dirty"] == "mud on boots"


def test_wet_persists_into_a_new_scene_with_the_same_wardrobe():
    shots = [shot(1, action_summary="Andre is soaked."), shot(2, transition_in="fade_out"), shot(3)]
    st = tc.continuity_states(BIBLE, beats_for(shots), shots)
    assert st["S1"]["characters"]["ANDRE"]["wet"] == "Andre is soaked"
    assert st["S2"]["scene_key"][2] != st["S1"]["scene_key"][2]
    assert st["S2"]["characters"]["ANDRE"]["wet"] == "Andre is soaked"


def test_clause_attribution_by_name_and_single_character_rule():
    shots = [shot(1, chars=("ANDRE", "MIA"), wardrobe_resolved="x",
                  action_summary="Mia has a bloody lip; Andre stands with muddy boots, she waits."),
             shot(2, chars=("ANDRE", "MIA"), action_summary="Someone is drenched.")]
    st = tc.continuity_states(BIBLE, beats_for(shots), shots)
    chars = st["S1"]["characters"]
    assert chars["MIA"]["injury"] == "Mia has a bloody lip" and chars["ANDRE"]["injury"] is None
    assert chars["ANDRE"]["dirty"] == "Andre stands with muddy boots"
    assert st["S2"]["characters"]["ANDRE"]["wet"] is None  # unattributed in a two-character shot


def test_facts_trimmed_to_80_chars_around_the_keyword():
    long_clause = "Andre " + "keeps walking along the endless corridor " * 3 + "with a bruised wrist " + "and a tired smile " * 3
    shots = [shot(1, action_summary=long_clause)]
    inj = tc.continuity_states(BIBLE, beats_for(shots), shots)["S1"]["characters"]["ANDRE"]["injury"]
    assert len(inj) <= 80 and "bruised" in inj


def test_scene_break_rules():
    base = [shot(1), shot(2)]
    key = lambda shots, **b: [tc.continuity_states(BIBLE, beats_for(shots, **b), shots)[s["shot_id"]]["scene_key"] for s in shots]
    k = key(base)
    assert k[0][:2] == k[1][:2] and k[0][2] == k[1][2]
    assert key([shot(1), shot(2, loc="YARD")])[1][2] == 2
    assert key([shot(1), shot(2, chapter="CH02")])[1][2] == 2
    assert key([shot(1), shot(2, transition_in="dissolve")])[1][2] == 2
    assert key([shot(1), shot(2, scene_card_overlay="BARN")])[1][2] == 2
    assert key([shot(1, scene_card_overlay="BARN"), shot(2)])[1][2] == 1  # only a NEW, different overlay breaks
    assert key([shot(1), shot(2, is_flashback=True)])[1][2] == 2
    assert key([shot(1), shot(2)], B02={"continuity": {"time_jump": True}})[1][2] == 2
    # a default flashback dissolve (no authored transition) is not a time cut; two visits to a place are two scenes
    fb = [shot(1, is_flashback=True, transition_in="dissolve"), shot(2, is_flashback=True, transition_in="dissolve")]
    assert key(fb)[1][2] == 1
    back = [shot(1), shot(2, loc="YARD"), shot(3)]
    scenes = key(back)
    assert scenes[0][:2] == scenes[2][:2] and scenes[0][2] != scenes[2][2]


def test_window_keys_for_props_and_wardrobe():
    bible = copy.deepcopy(BIBLE)
    bible["props_ledger"] = [
        {"id": "PROP_LANTERN", "name": "lantern", "state_tracking": {"B09-B14": "Mia grips the lantern"}},
        {"id": "PROP_CRATE", "name": "crate", "state_tracking": {"CH01-CH03": "Andre carries the crate", "B21": "Andre is empty-handed"}},
    ]
    mk = lambda i, **kw: shot(i, chars=("ANDRE", "MIA"), chapter="CH02", beat_id=f"B{i:02d}", **kw)
    shots = [mk(10), mk(11), mk(21), mk(22)]
    st = tc.continuity_states(bible, beats_for(shots), shots)
    assert st["S10"]["characters"]["MIA"]["held_props"] == ["lantern"]
    assert st["S10"]["characters"]["ANDRE"]["held_props"] == ["crate"]  # chapter window on the scene's first shot
    assert st["S11"]["characters"]["ANDRE"]["held_props"] == ["crate"]  # carried; chapter window never re-applies
    assert st["S21"]["characters"]["ANDRE"]["held_props"] == []  # beat state names no holder: dropped
    assert st["S22"]["characters"]["ANDRE"]["held_props"] == []  # the chapter window does not bring it back
    assert st["S10"]["characters"]["ANDRE"]["wardrobe"] == "grey hoodie"  # "CH01-CH03" via _resolve_chapter_wardrobe
    assert st["S10"]["characters"]["MIA"]["wardrobe"] is None


def test_sentence_format_insertion_and_idempotence():
    state = {"time_of_day": "night", "light": "hard rig light", "weather": "indoors, dry",
             "characters": {"ANDRE": {"name": "Andre Quinn", "injury": "bruised wrist", "wet": None, "dirty": None,
                                      "held_props": ["the white towel"]}, "MIA": {"name": "Mia", "held_props": []}}}
    sentence = tc.continuity_sentence(state)
    assert sentence == ("Continuity (visible facts, keep exactly): time of day: night; light: hard rig light; "
                        "weather: indoors, dry; Andre Quinn: bruised wrist, holding the white towel.")
    assert tc.continuity_sentence({"characters": {}}) == ""
    assert tc.continuity_still_facts({"continuity": state}) == sentence and tc.continuity_still_facts({}) == ""
    inserted = tc._insert_sentence("Wide shot. [0-4s] Go.", sentence)
    assert inserted == f"Wide shot. {sentence} [0-4s] Go."
    assert tc._insert_sentence(inserted, sentence) == inserted
    assert tc._remove_piece(inserted, sentence) == "Wide shot. [0-4s] Go."
    assert tc._insert_sentence("No timing here.", sentence) == f"No timing here. {sentence}"
    assert tc._remove_piece(tc._insert_sentence("No timing here.", sentence), sentence) == "No timing here."
    assert tc._remove_piece(tc._insert_sentence("[0-4s] Go.", sentence), sentence) == "[0-4s] Go."


# ------------------------------------------------------------------------------------------------------ chain plan
def test_chain_plan_reasons_and_dependencies():
    shots = [
        shot(1), shot(2), shot(3, chars=("ANDRE", "MIA")), shot(4, chars=("MIA",)), shot(5, chars=()),
        shot(6, loc="YARD"), shot(7, loc="YARD", design_kind="anchor"), shot(8, loc="YARD"),
    ]
    plan = tc.chain_plan(shots, tc.continuity_states(BIBLE, beats_for(shots), shots))
    assert plan["S1"]["decision"] == "NONE" and plan["S1"]["prev_shot_id"] is None
    assert plan["S2"]["decision"] == "CHAIN" and plan["S2"]["prev_shot_id"] == "S1" and plan["S2"]["depth"] == 2
    assert plan["S2"]["reason"] == "action -> consequence" and plan["S1"]["depth"] == 1
    assert plan["S3"]["decision"] == "NONE" and "not in previous" in plan["S3"]["reason"]  # MIA absent from S2
    assert plan["S4"]["decision"] == "CHAIN"  # MIA is within S3's characters
    assert plan["S5"]["reason"] == "no characters in shot"
    assert plan["S6"]["reason"] == "scene break"
    assert plan["S8"]["reason"] == "previous is a design still"
    assert plan["S2"]["option_b"] == tc.OPTION_B and plan["S2"]["applied"] is None and plan["S2"]["waiting"] is None
    deps = tc.chain_dependencies(shots)
    assert deps["S2"] == "S1" and deps["S1"] is None and deps["S3"] is None and deps["S4"] == "S3"
    block = {"decision": "CHAIN", "prev_shot_id": "S9"}
    assert tc.chain_dependencies([shot(1, chain=block)]) == {"S1": "S9"}  # a recorded block wins


def test_depth_cap_makes_a_chained_shot_never_depend_on_a_chained_shot():
    shots = [shot(i) for i in range(1, 7)]
    states = tc.continuity_states(BIBLE, beats_for(shots), shots)
    plan = tc.chain_plan(shots, states)
    assert [plan[f"S{i}"]["decision"] for i in range(1, 7)] == ["NONE", "CHAIN", "NONE", "CHAIN", "NONE", "CHAIN"]
    assert plan["S3"]["reason"] == "depth cap: re-anchor on keyframe/anchor refs"
    assert [plan[f"S{i}"]["depth"] for i in range(1, 7)] == [1, 2, 1, 2, 1, 2]
    deep = tc.chain_plan(shots, states, max_depth=3)
    assert [deep[f"S{i}"]["decision"] for i in range(1, 7)] == ["NONE", "CHAIN", "CHAIN", "NONE", "CHAIN", "CHAIN"]
    assert deep["S3"]["depth"] == 3 and deep["S4"]["reason"].startswith("depth cap")


def test_world_rules_override_depth_and_pairs():
    mk = lambda **rules: {"world_rules": dict(rules)}
    assert tc._rules(mk()) == (tc.MAX_CHAIN_DEPTH, "filtered") == (2, "filtered")
    assert tc._rules(mk(take_chaining_max_depth=4, take_chaining_pairs="ALL")) == (4, "all")
    for bad in (1, 0, -3, "4", 2.5, True, None):
        assert tc._rules(mk(take_chaining_max_depth=bad))[0] == 2
    assert tc._rules({}) == (2, "filtered")


def test_pair_filter_rules():
    plan = lambda shots, **kw: tc.chain_plan(shots, tc.continuity_states(BIBLE, beats_for(shots), shots), **kw)
    # establishing on either side re-anchors
    assert plan([shot(1), shot(2, shot_role="establishing")])["S2"]["reason"] == "establishing shot"
    assert plan([shot(1, shot_role="establishing"), shot(2)])["S2"]["reason"] == "establishing shot"
    # shot / reverse-shot exchanges re-anchor
    dlg = plan([shot(1, shot_role="dialogue"), shot(2, shot_role="dialogue")])
    assert dlg["S2"]["decision"] == "NONE" and dlg["S2"]["reason"] == "dialogue exchange"
    # a dialogue shot followed by an action shot with no state change is not an action -> consequence
    quiet = plan([shot(1, shot_role="dialogue", beat_id="B10"), shot(2, beat_id="B11")])  # B02/B03 would hand Andre the towel
    assert quiet["S2"]["decision"] == "NONE" and quiet["S2"]["reason"] == "no action consequence or state change"
    # ... but a state change between the two chains
    wet = plan([shot(1, shot_role="dialogue"), shot(2, action_summary="Andre is soaked.")])
    assert wet["S2"]["decision"] == "CHAIN" and wet["S2"]["reason"] == "state change: ANDRE wet"
    held = plan([shot(1, shot_role="dialogue", beat_id="B01"), shot(2, shot_role="dialogue", beat_id="B02", dialogue="x")])
    assert held["S2"]["reason"] == "dialogue exchange"  # dialogue pair wins over any state change
    prop = plan([shot(1, shot_role="dialogue", beat_id="B01"), shot(2, shot_role="insert", beat_id="B02")])
    assert prop["S2"]["reason"] == "state change: ANDRE held_props"  # towel taken in B02
    # action -> consequence
    assert plan([shot(1), shot(2)])["S2"]["reason"] == "action -> consequence"
    # take_chaining_pairs "all" disables only the pair filter
    allp = plan([shot(1, shot_role="dialogue"), shot(2, shot_role="dialogue")], pairs="all")
    assert allp["S2"]["decision"] == "CHAIN"
    assert plan([shot(1), shot(2, loc="YARD")], pairs="all")["S2"]["reason"] == "scene break"
    assert plan([shot(1), shot(2), shot(3)], pairs="all")["S3"]["reason"].startswith("depth cap")


def test_annotate_reads_the_world_rules_for_depth_and_pairs(tmp_path):
    raw = [shot(1, shot_role="dialogue"), shot(2, shot_role="dialogue"), shot(3, shot_role="dialogue")]
    bible = copy.deepcopy(BIBLE)
    bible["world_rules"].update(take_chaining_pairs="all", take_chaining_max_depth=3)
    manifest = {"shots": copy.deepcopy(raw)}
    tc.annotate(tmp_path, bible, beats_for(raw), manifest)
    assert [by_id(manifest, f"S{i}")["chain"]["decision"] for i in (1, 2, 3)] == ["NONE", "CHAIN", "CHAIN"]
    assert by_id(manifest, "S3")["chain"]["depth"] == 3
    default = {"shots": copy.deepcopy(raw)}
    tc.annotate(tmp_path, BIBLE, beats_for(raw), default)
    assert by_id(default, "S2")["chain"]["reason"] == "dialogue exchange"


def test_frame_time_follows_the_master_assembler_cut():
    ft = tc._frame_time
    window = lambda **tw: {"metrics": {"trim_window": tw}}
    # face-gate-shortened trim_out
    assert ft({}, window(trim_in_s=0.0, trim_out_s=4.75), 8.0) == (4.7, "qc_trim_window")
    assert ft({"target_trim_duration_s": 6.0}, window(trim_out_s=4.75), None) == (4.7, "qc_trim_window")
    assert ft({"target_trim_duration_s": 2.5}, None, 8.0) == (2.45, "target_trim")
    assert ft({"target_trim_duration_s": 2.5}, {}, None) == (2.45, "target_trim")  # plan mode: raw duration unknown
    assert ft({"target_trim_duration_s": 9.0}, None, 8.0) == (7.95, "raw_last")  # target beyond the clip: the clip end wins
    assert ft({}, None, 8.0) == (7.95, "raw_last") and ft({}, None, None) == (None, "raw_last")
    assert ft({"target_trim_duration_s": 0}, None, None) == (None, "raw_last")
    # a window that ends within 0.5 s of its start falls back to the whole clip
    assert ft({}, window(trim_in_s=0.0, trim_out_s=0.4), 8.0) == (None, "raw_last")
    assert ft({}, window(trim_in_s=3.0, trim_out_s=3.5), 8.0) == (None, "raw_last")
    assert ft({}, window(trim_in_s=1.0, trim_out_s=1.51), 8.0) == (1.46, "qc_trim_window")
    assert ft({}, window(trim_out_s=0.3), None) == (None, "raw_last")


# ------------------------------------------------------------------------------------------------ project fixtures
class Extractor:
    def __init__(self):
        self.calls = []

    def __call__(self, clip, out, t):
        self.calls.append((Path(clip).name, Path(out).name, t))
        Path(out).write_bytes(b"PNG:" + Path(clip).name.encode() + repr(t).encode())
        return True


def write_film(tmp_path, shots, bible=None, beats=None, annotate=True):
    """Raw (compiler-like) shots -> optionally annotated -> shots_manifest.json."""
    bible = copy.deepcopy(BIBLE if bible is None else bible)
    beats = beats if beats is not None else beats_for(shots)
    (tmp_path / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    (tmp_path / "beats.json").write_text(json.dumps(beats), encoding="utf-8")
    manifest = {"shots": copy.deepcopy(shots)}
    if annotate:
        tc.annotate(tmp_path, bible, beats, manifest)
    (tmp_path / "shots_manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    return manifest


def read_manifest(tmp_path):
    return json.loads((tmp_path / "shots_manifest.json").read_text(encoding="utf-8"))


def by_id(manifest, sid):
    return next(s for s in manifest["shots"] if s["shot_id"] == sid)


def accept(tmp_path, sid, clip_bytes=b"clip-bytes"):
    manifest = read_manifest(tmp_path)
    clip = tmp_path / "media" / f"{sid}.mp4"
    clip.parent.mkdir(parents=True, exist_ok=True)
    clip.write_bytes(clip_bytes + sid.encode())
    qc_path = tmp_path / "qc_audit_report.json"
    qc = json.loads(qc_path.read_text(encoding="utf-8")) if qc_path.exists() else {"passed_clips": {}, "render_fingerprints": {}}
    qc["passed_clips"][sid] = str(clip)
    qc["render_fingerprints"][sid] = render_fingerprint(resolve_paths(tmp_path, by_id(manifest, sid)), False)
    qc_path.write_text(json.dumps(qc), encoding="utf-8")
    return clip


def two_shots(extras2=None, **kw2):
    return [shot(1), shot(2, extra_refs=list(extras2 if extras2 is not None else [ANCHOR_A]), **kw2)]


# ------------------------------------------------------------------------------------------------------- refresh
def test_refresh_appends_the_last_frame_of_an_accepted_predecessor(tmp_path):
    write_film(tmp_path, two_shots())
    before = by_id(read_manifest(tmp_path), "S2")
    assert before["chain"]["decision"] == "CHAIN" and before["chain"]["applied"] is None
    accept(tmp_path, "S1")
    ex = Extractor()
    summary = tc.refresh(tmp_path, extractor=ex)
    assert summary["applied"] == ["S2"] and summary["written"] and summary["waiting"] == []
    s2 = by_id(read_manifest(tmp_path), "S2")
    ref = s2["extra_refs"][-1]
    assert s2["extra_refs"][:-1] == [ANCHOR_A] and ref.startswith("assets/chain/S1__") and ref.endswith("__tlast.png")
    assert (tmp_path / ref).is_file() and ex.calls[0][2] is None
    # first frame is image 1, the anchor image 2, the chain frame image 3
    assert s2["compiled_prompt"].endswith(tc._chain_sentence(3)) and s2["chain"]["applied"]["ref"] == ref
    assert s2["chain"]["applied"]["dropped_ref"] is None and s2["chain"]["waiting"] is None
    assert tc.continuity_sentence(s2["continuity"]) in s2["compiled_prompt"]


def test_refresh_uses_the_trim_window_end_and_the_frame_cache_key_has_the_time(tmp_path):
    shots = [shot(1, target_trim_duration_s=2.5), shot(2)]
    write_film(tmp_path, shots)
    accept(tmp_path, "S1")
    ex = Extractor()
    tc.refresh(tmp_path, extractor=ex)
    ref = by_id(read_manifest(tmp_path), "S2")["extra_refs"][-1]
    assert ref.endswith("__t2450.png") and ex.calls[0][2] == 2.45
    applied = by_id(read_manifest(tmp_path), "S2")["chain"]["applied"]
    assert applied["frame_s"] == 2.45 and applied["frame_source"] == "target_trim"
    # same clip, other window -> another file; the first one is not overwritten
    first = (tmp_path / ref).read_bytes()
    shots2 = [shot(1, target_trim_duration_s=3.0), shot(2)]
    other = tmp_path / "other"
    other.mkdir()
    write_film(other, shots2)
    accept(other, "S1", clip_bytes=b"clip-bytes")
    tc.refresh(other, extractor=ex)
    ref2 = by_id(read_manifest(other), "S2")["extra_refs"][-1]
    assert ref2.endswith("__t2950.png") and ref2 != ref and (tmp_path / ref).read_bytes() == first


def test_refresh_is_idempotent_and_the_frame_is_content_addressed(tmp_path):
    write_film(tmp_path, two_shots())
    accept(tmp_path, "S1")
    ex = Extractor()
    tc.refresh(tmp_path, extractor=ex)
    text = (tmp_path / "shots_manifest.json").read_bytes()
    frame = (tmp_path / by_id(json.loads(text), "S2")["extra_refs"][-1])
    stamp = frame.stat().st_mtime_ns
    again = tc.refresh(tmp_path, extractor=ex)
    assert again["written"] is False and again["applied"] == ["S2"]
    assert (tmp_path / "shots_manifest.json").read_bytes() == text and len(ex.calls) == 1
    assert frame.stat().st_mtime_ns == stamp
    assert not list((tmp_path / "assets" / "chain").glob("*.part.png"))
    # a different clip (re-render) gets its own frame name
    accept(tmp_path, "S1", clip_bytes=b"another take")
    tc.refresh(tmp_path, extractor=ex)
    new_ref = by_id(read_manifest(tmp_path), "S2")["extra_refs"][-1]
    assert new_ref != frame.relative_to(tmp_path).as_posix() and len(by_id(read_manifest(tmp_path), "S2")["extra_refs"]) == 2


def test_refresh_waits_when_the_predecessor_has_no_accepted_take(tmp_path):
    write_film(tmp_path, two_shots())
    summary = tc.refresh(tmp_path, extractor=Extractor())
    s2 = by_id(read_manifest(tmp_path), "S2")
    assert summary["waiting"] == ["S2"] and summary["applied"] == []
    assert s2["chain"]["waiting"] == "predecessor has no accepted take" and s2["chain"]["applied"] is None
    assert s2["extra_refs"] == [ANCHOR_A]


def test_refresh_removes_a_stale_chain_ref_when_the_predecessor_is_no_longer_accepted(tmp_path):
    write_film(tmp_path, two_shots())
    accept(tmp_path, "S1")
    tc.refresh(tmp_path, extractor=Extractor())
    (tmp_path / "qc_audit_report.json").unlink()
    tc.refresh(tmp_path, extractor=Extractor())
    s2 = by_id(read_manifest(tmp_path), "S2")
    assert s2["extra_refs"] == [ANCHOR_A]
    assert "last frame of the previous shot" not in s2["compiled_prompt"] and s2["chain"]["applied"] is None


def test_cap_displaces_only_a_trailing_plate(tmp_path):
    write_film(tmp_path, two_shots(extras2=[ANCHOR_A, ANCHOR_M, PLATE]))
    accept(tmp_path, "S1")
    tc.refresh(tmp_path, extractor=Extractor())
    s2 = by_id(read_manifest(tmp_path), "S2")
    applied = s2["chain"]["applied"]
    assert s2["extra_refs"][:2] == [ANCHOR_A, ANCHOR_M] and s2["extra_refs"][2] == applied["ref"]
    assert applied["dropped_ref"] == PLATE and applied["dropped_index"] == 2 and len(s2["extra_refs"]) == 3
    assert s2["compiled_prompt"].endswith(tc._chain_sentence(4))
    # stripping restores the plate exactly
    assert tc._strip_chain(s2)["extra_refs"] == [ANCHOR_A, ANCHOR_M, PLATE]


@pytest.mark.parametrize("extras", [[ANCHOR_A, ANCHOR_M, "assets/anchors/CHAR_X.png"],  # all anchors
                                    [ANCHOR_A, PLATE, ANCHOR_M]])  # plate not last: image numbers must not move
def test_cap_without_a_trailing_plate_is_none(tmp_path, extras):
    write_film(tmp_path, two_shots(extras2=extras))
    accept(tmp_path, "S1")
    summary = tc.refresh(tmp_path, extractor=Extractor())
    s2 = by_id(read_manifest(tmp_path), "S2")
    assert summary["none"].count("S2") == 1 and summary["applied"] == []
    assert s2["chain"]["decision"] == "NONE" and s2["chain"]["reason"] == "ref cap: no trailing plate to replace"
    assert s2["extra_refs"] == extras and "last frame of the previous shot" not in s2["compiled_prompt"]
    assert tc.chain_dependencies(read_manifest(tmp_path)["shots"])["S2"] is None  # released from the dependency


def test_a_passed_successor_is_never_modified(tmp_path):
    write_film(tmp_path, two_shots())
    accept(tmp_path, "S1")
    accept(tmp_path, "S2")
    text = (tmp_path / "shots_manifest.json").read_bytes()
    summary = tc.refresh(tmp_path, extractor=Extractor())
    assert summary["kept_passed"] == ["S2"] and summary["applied"] == [] and not summary["written"]
    assert (tmp_path / "shots_manifest.json").read_bytes() == text


def _outstanding_entry(tmp_path, sid, job="J1"):
    fp = render_fingerprint(resolve_paths(tmp_path, by_id(read_manifest(tmp_path), sid)), False)
    jobs = tmp_path / "jobs" / job
    jobs.mkdir(parents=True)
    (jobs / "unconfirmed_submissions.json").write_text(json.dumps({"entries": [
        {"shot_id": sid, "fingerprint": fp, "status": "PENDING_SEND", "slot_id": "slot1", "batch_id": job,
         "request_id": "r1"}]}), encoding="utf-8")


def test_an_outstanding_wave_shot_is_skipped_and_reported(tmp_path):
    write_film(tmp_path, two_shots())
    accept(tmp_path, "S1")
    _outstanding_entry(tmp_path, "S2")
    text = (tmp_path / "shots_manifest.json").read_bytes()
    summary = tc.refresh(tmp_path, extractor=Extractor())
    assert summary["skipped_outstanding"] == ["S2"] and summary["applied"] == [] and not summary["written"]
    assert (tmp_path / "shots_manifest.json").read_bytes() == text


def test_an_in_flight_job_shot_is_untouched_until_the_job_has_a_result(tmp_path):
    write_film(tmp_path, two_shots())
    accept(tmp_path, "S1")
    job = tmp_path / "jobs" / "J2"
    job.mkdir(parents=True)
    (job / "batch_request.json").write_text(json.dumps({"slots": [{"shot_id": "S2", "slot_id": "s"}]}), encoding="utf-8")
    text = (tmp_path / "shots_manifest.json").read_bytes()
    summary = tc.refresh(tmp_path, extractor=Extractor())
    assert summary["skipped_in_flight"] == ["S2"] and (tmp_path / "shots_manifest.json").read_bytes() == text
    (job / "lane_result.json").write_text("{}", encoding="utf-8")
    assert tc.refresh(tmp_path, extractor=Extractor())["applied"] == ["S2"]


def test_flag_off_refresh_refuses_and_writes_nothing(tmp_path):
    bible = copy.deepcopy(BIBLE)
    bible["world_rules"] = {}
    write_film(tmp_path, two_shots(), bible=bible, annotate=False)
    accept(tmp_path, "S1")
    before = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*"))
    text = (tmp_path / "shots_manifest.json").read_bytes()
    assert tc.refresh(tmp_path, extractor=Extractor()) == {"error": "FLAG_OFF"}
    assert tc.check(tmp_path, extractor=Extractor()) == {"error": "FLAG_OFF"}
    assert sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*")) == before
    assert (tmp_path / "shots_manifest.json").read_bytes() == text
    assert tc.main(["refresh", str(tmp_path)]) == 2
    assert tc.main(["plan", str(tmp_path)]) == 0  # plan is a read-only dry run either way


# ------------------------------------------------------------------------------------------------------- annotate
def test_turning_the_flag_on_never_stales_an_accepted_take(tmp_path):
    raw = [shot(1), shot(2), shot(3)]
    write_film(tmp_path, raw, annotate=False)  # flag OFF era: plain compiled manifest
    accept(tmp_path, "S2")
    old = by_id(read_manifest(tmp_path), "S2")
    manifest = {"shots": copy.deepcopy(raw)}
    tc.annotate(tmp_path, BIBLE, beats_for(raw), manifest)
    s2, s3 = by_id(manifest, "S2"), by_id(manifest, "S3")
    assert s2["compiled_prompt"] == old["compiled_prompt"] and s2["extra_refs"] == old["extra_refs"]
    assert s2["chain"]["frozen"] == "accepted take" and s2["continuity"]["sentence"] is None
    assert "Continuity (visible facts" in s3["compiled_prompt"]  # the other shots do get the sentence
    fp_old = render_fingerprint(resolve_paths(tmp_path, old), False)
    assert render_fingerprint(resolve_paths(tmp_path, s2), False) == fp_old
    (tmp_path / "shots_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    assert tc._accepted(tmp_path, manifest["shots"]).keys() == {"S2"}  # still a valid passed take


def test_a_compiler_design_change_is_not_masked_for_an_accepted_take(tmp_path):
    raw = [shot(1), shot(2)]
    write_film(tmp_path, raw, annotate=False)
    accept(tmp_path, "S2")
    changed = copy.deepcopy(raw)
    changed[1]["compiled_prompt"] = "A different compiled prompt. [0-4s] New."
    manifest = {"shots": changed}
    tc.annotate(tmp_path, BIBLE, beats_for(raw), manifest)
    s2 = by_id(manifest, "S2")
    assert "frozen" not in s2["chain"] and s2["compiled_prompt"].startswith("A different compiled prompt.")


def test_an_in_flight_shot_keeps_its_old_prompt_on_recompile(tmp_path):
    raw = [shot(1), shot(2)]
    write_film(tmp_path, raw, annotate=False)
    job = tmp_path / "jobs" / "J1"
    job.mkdir(parents=True)
    (job / "batch_request.json").write_text(json.dumps({"slots": [{"shot_id": "S2"}]}), encoding="utf-8")
    manifest = {"shots": copy.deepcopy(raw)}
    tc.annotate(tmp_path, BIBLE, beats_for(raw), manifest)
    s2 = by_id(manifest, "S2")
    assert s2["compiled_prompt"] == PROMPT and s2["chain"]["frozen"] == "in flight"
    assert "Continuity" in by_id(manifest, "S1")["compiled_prompt"]


def test_recompile_replays_the_recorded_ref_when_the_chain_is_unchanged(tmp_path):
    raw = two_shots()
    write_film(tmp_path, raw)
    accept(tmp_path, "S1")
    tc.refresh(tmp_path, extractor=Extractor())
    refreshed = read_manifest(tmp_path)
    manifest = {"shots": copy.deepcopy(raw)}
    tc.annotate(tmp_path, BIBLE, beats_for(raw), manifest)
    assert by_id(manifest, "S2") == by_id(refreshed, "S2")


def test_recompile_drops_a_replayed_ref_when_the_scene_breaks(tmp_path):
    raw = two_shots()
    write_film(tmp_path, raw)
    accept(tmp_path, "S1")
    tc.refresh(tmp_path, extractor=Extractor())
    broke = two_shots(loc="YARD")
    manifest = {"shots": copy.deepcopy(broke)}
    tc.annotate(tmp_path, BIBLE, beats_for(broke), manifest)
    s2 = by_id(manifest, "S2")
    assert s2["chain"]["decision"] == "NONE" and s2["chain"]["applied"] is None
    assert s2["extra_refs"] == [ANCHOR_A] and "last frame of the previous shot" not in s2["compiled_prompt"]


def test_recompile_drops_a_replayed_ref_when_the_predecessor_changes(tmp_path):
    raw = [shot(1, loc="YARD"), shot(2), shot(3)]
    write_film(tmp_path, raw)
    accept(tmp_path, "S2")
    tc.refresh(tmp_path, extractor=Extractor())
    assert by_id(read_manifest(tmp_path), "S3")["chain"]["applied"]
    reordered = [shot(1, loc="YARD"), shot(3, order=2), shot(2, order=3)]  # S3 now follows S1
    manifest = {"shots": copy.deepcopy(reordered)}
    tc.annotate(tmp_path, BIBLE, beats_for(reordered), manifest)
    s3 = by_id(manifest, "S3")
    assert s3["chain"]["prev_shot_id"] == "S1" and s3["chain"]["applied"] is None and s3["extra_refs"] == [ANCHOR_A]


def test_compile_flag_off_is_untouched_and_flag_on_annotates(tmp_path, monkeypatch):
    bible = {"characters": [{"id": "A", "name": "Asha", "look_verbatim": "Asha wears an orange jacket.", "anchor_image": "a.png"}],
             "locations": [{"id": "OFFICE", "look_verbatim": "A small room with a walnut desk."}]}
    beats = [{"beat_id": "B1", "chapter_id": "CH01", "speaker": "A", "dialogue": "Wait here.", "location_id": "OFFICE",
              "action_summary": "Asha waits.", "characters_present": ["A"]},
             {"beat_id": "B2", "chapter_id": "CH01", "speaker": "A", "dialogue": "Now.", "location_id": "OFFICE",
              "action_summary": "Asha nods.", "characters_present": ["A"]}]
    off, on = tmp_path / "off", tmp_path / "on"
    for folder, flag in ((off, False), (on, True)):
        folder.mkdir()
        b = dict(bible, world_rules={tc.FLAG: True}) if flag else dict(bible)
        (folder / "story_bible.json").write_text(json.dumps(b), encoding="utf-8")
        (folder / "beats.json").write_text(json.dumps(beats), encoding="utf-8")
    monkeypatch.setattr(tc, "annotate", lambda *a, **k: (_ for _ in ()).throw(AssertionError("called with the flag off")))
    _, _, manifest_off = ScreenplayCompiler.compile_project_dir(off)
    assert all("chain" not in s and "continuity" not in s for s in manifest_off["shots"])
    monkeypatch.undo()
    _, _, manifest_on = ScreenplayCompiler.compile_project_dir(on)
    for s_off, s_on in zip(manifest_off["shots"], manifest_on["shots"]):
        assert tc._base(s_on)["compiled_prompt"] == s_off["compiled_prompt"]
        assert s_on["continuity"]["version"] == tc.VERSION and s_on["chain"]["version"] == tc.VERSION
        assert tc.continuity_sentence(s_on["continuity"]) in s_on["compiled_prompt"]
    assert manifest_on["shots"][1]["chain"]["decision"] == "NONE"  # two dialogue shots: shot/reverse-shot re-anchors
    assert manifest_on["shots"][1]["chain"]["reason"] == "dialogue exchange"
    assert json.loads((on / "shots_manifest.json").read_text(encoding="utf-8")) == manifest_on


# ----------------------------------------------------------------------------------------------------- check / plan
def png_extractor(shades):
    from PIL import Image

    def run(clip, out, t):
        Image.new("RGB", (160, 90), shades[Path(clip).name]).save(out, format="PNG")
        return True
    return run


def test_check_flags_a_light_jump_and_is_report_only(tmp_path):
    write_film(tmp_path, two_shots())
    accept(tmp_path, "S1")
    accept(tmp_path, "S2")
    manifest_bytes = (tmp_path / "shots_manifest.json").read_bytes()
    report = tc.check(tmp_path, extractor=png_extractor({"S1.mp4": (30, 30, 40), "S2.mp4": (230, 200, 150)}),
                      judge=lambda clip, s, previous=None: {"CONTINUITY": "jump"})
    pair = report["pairs"][0]
    assert report["advisory"] is True and (pair["prev"], pair["next"]) == ("S1", "S2")
    assert pair["flag"] and {"luma_jump", "color_temperature_jump"} <= set(pair["flags"]) and pair["continuity"] == "jump"
    assert json.loads((tmp_path / tc.REPORT_NAME).read_text(encoding="utf-8")) == report
    assert (tmp_path / "shots_manifest.json").read_bytes() == manifest_bytes
    calm = tc.check(tmp_path, extractor=png_extractor({"S1.mp4": (100, 90, 80), "S2.mp4": (102, 90, 80)}))
    assert calm["pairs"][0]["flag"] is False and calm["pairs"][0]["flags"] == []


def test_check_skips_pairs_without_two_accepted_takes_or_across_scenes(tmp_path):
    write_film(tmp_path, [shot(1), shot(2), shot(3, loc="YARD")])
    accept(tmp_path, "S1")
    accept(tmp_path, "S3")
    report = tc.check(tmp_path, extractor=png_extractor({"S1.mp4": (1, 1, 1), "S3.mp4": (9, 9, 9)}))
    assert report["pairs"] == []


def test_plan_report_is_read_only_and_names_the_ref_it_would_drop(tmp_path):
    write_film(tmp_path, two_shots(extras2=[ANCHOR_A, ANCHOR_M, PLATE]))
    before = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*"))
    report = tc.plan_report(tmp_path)
    row = next(r for r in report["shots"] if r["shot_id"] == "S2")
    assert report["flag"] and row["decision"] == "CHAIN" and row["would_drop"] == PLATE and row["prev_shot_id"] == "S1"
    assert sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*")) == before
    assert tc.main(["plan", str(tmp_path), "--json"]) == 0
    assert tc.main(["check", str(tmp_path / "missing")]) == 2


# ------------------------------------------------------------------------------- frame time in refresh / plan / check
def accept_with_window(tmp_path, sid, **trim_window):
    clip = accept(tmp_path, sid)
    qc_path = tmp_path / "qc_audit_report.json"
    qc = json.loads(qc_path.read_text(encoding="utf-8"))
    qc.setdefault("per_shot_qc", {})[sid] = {"metrics": {"trim_window": trim_window}}
    qc_path.write_text(json.dumps(qc), encoding="utf-8")
    return clip


def test_refresh_takes_the_frame_at_the_kept_trim_out(tmp_path):
    write_film(tmp_path, [shot(1, target_trim_duration_s=6.0), shot(2)])
    accept_with_window(tmp_path, "S1", trim_in_s=0.0, trim_out_s=4.75)  # face-gate shortened the cut
    ex = Extractor()
    assert tc.refresh(tmp_path, extractor=ex, duration_probe=lambda clip: 8.0)["applied"] == ["S2"]
    applied = by_id(read_manifest(tmp_path), "S2")["chain"]["applied"]
    assert ex.calls[0][2] == 4.7 and applied["frame_s"] == 4.7 and applied["frame_source"] == "qc_trim_window"
    assert applied["ref"].endswith("__t4700.png")


def test_refresh_without_any_trim_uses_the_raw_last_frame(tmp_path):
    write_film(tmp_path, two_shots())
    accept(tmp_path, "S1")
    ex = Extractor()
    tc.refresh(tmp_path, extractor=ex, duration_probe=lambda clip: 8.0)
    applied = by_id(read_manifest(tmp_path), "S2")["chain"]["applied"]
    assert ex.calls[0][2] == 7.95 and applied["frame_s"] == 7.95 and applied["frame_source"] == "raw_last"


def test_plan_report_columns(tmp_path):
    write_film(tmp_path, [shot(1), shot(2, extra_refs=[ANCHOR_A, ANCHOR_M, PLATE]), shot(3, loc="YARD", shot_role="dialogue"),
                          shot(4, loc="YARD", shot_role="dialogue"), shot(5, loc="YARD", shot_role="dialogue")])
    accept_with_window(tmp_path, "S1", trim_in_s=0.0, trim_out_s=4.75)
    rows = {r["shot_id"]: r for r in tc.plan_report(tmp_path)["shots"]}
    assert set(rows["S2"]) >= {"shot_id", "prev_shot_id", "decision", "reason", "depth", "would_drop", "frame_source", "frame_s"}
    assert (rows["S2"]["decision"], rows["S2"]["depth"], rows["S2"]["prev_shot_id"]) == ("CHAIN", 2, "S1")
    assert rows["S2"]["would_drop"] == PLATE and rows["S2"]["frame_source"] == "qc_trim_window" and rows["S2"]["frame_s"] == 4.7
    assert rows["S3"]["decision"] == "NONE" and rows["S3"]["reason"] == "scene break" and rows["S3"]["frame_source"] is None
    assert rows["S5"]["reason"] == "dialogue exchange" and rows["S5"]["depth"] == 1
    # an accepted predecessor with no qc window and no trim reports the raw last frame
    other = tmp_path / "o"
    other.mkdir()
    write_film(other, two_shots())
    accept(other, "S1")
    row = next(r for r in tc.plan_report(other)["shots"] if r["shot_id"] == "S2")
    assert (row["frame_source"], row["frame_s"]) == ("raw_last", None)
    waiting = tmp_path / "w"
    waiting.mkdir()
    write_film(waiting, two_shots())
    row = next(r for r in tc.plan_report(waiting)["shots"] if r["shot_id"] == "S2")
    assert row["decision"] == "CHAIN" and row["frame_source"] is None


def test_check_uses_the_same_end_frame_time(tmp_path):
    write_film(tmp_path, two_shots())
    accept_with_window(tmp_path, "S1", trim_in_s=0.0, trim_out_s=4.75)
    accept(tmp_path, "S2")
    seen = []
    shades = {"S1.mp4": (100, 90, 80), "S2.mp4": (100, 90, 80)}
    inner = png_extractor(shades)

    def spy(clip, out, t):
        seen.append((Path(clip).name, t))
        return inner(clip, out, t)

    tc.check(tmp_path, extractor=spy)
    assert seen == [("S1.mp4", 4.7), ("S2.mp4", 0.0)]


def test_option_b_is_an_unverified_stub_never_chosen():
    out = tc.option_b("S1", "S2")
    assert out["status"] == "UNVERIFIED" and out["chosen"] is False
    assert tc.OPTION_B.startswith("UNVERIFIED")


# ------------------------------------------------------------------------------------------- Codex diff review fixes
def test_an_in_flight_shot_with_a_compiler_design_change_is_not_half_frozen(tmp_path):
    raw = [shot(1), shot(2)]
    write_film(tmp_path, raw, annotate=False)
    job = tmp_path / "jobs" / "J1"
    job.mkdir(parents=True)
    (job / "batch_request.json").write_text(json.dumps({"slots": [{"shot_id": "S2"}]}), encoding="utf-8")
    changed = copy.deepcopy(raw)
    changed[1]["duration_s"] = 6  # compiler-side design change: same path as flag OFF, no partial restore
    manifest = {"shots": changed}
    tc.annotate(tmp_path, BIBLE, beats_for(raw), manifest)
    s2 = by_id(manifest, "S2")
    assert "frozen" not in s2["chain"] and s2["duration_s"] == 6


def test_refresh_keeps_a_successor_accepted_while_frames_were_extracted(tmp_path):
    write_film(tmp_path, two_shots())
    accept(tmp_path, "S1")
    text = (tmp_path / "shots_manifest.json").read_bytes()

    def accepting_extractor(clip, out, t):
        accept(tmp_path, "S2")  # QC accepts S2 mid-refresh (manifest bytes unchanged)
        Path(out).write_bytes(b"PNG")
        return True

    summary = tc.refresh(tmp_path, extractor=accepting_extractor)
    assert summary["kept_passed"] == ["S2"] and summary["applied"] == [] and not summary["written"]
    assert (tmp_path / "shots_manifest.json").read_bytes() == text


def test_a_frozen_chain_never_lets_a_run_exceed_the_depth_cap(tmp_path):
    raw = [shot(1), shot(2), shot(3)]
    write_film(tmp_path, raw)
    accept(tmp_path, "S1")
    assert tc.refresh(tmp_path, extractor=Extractor())["applied"] == ["S2"]
    accept(tmp_path, "S2")  # S2 accepted WITH its chain ref from S1
    moved = copy.deepcopy(raw)
    moved[0]["location"] = "FIELD"  # fresh plan: S2 NONE (scene break), S3 CHAIN -> S2 at depth 2
    assert tc.chain_plan(moved)["S3"]["decision"] == "CHAIN"
    manifest = {"shots": moved}
    tc.annotate(tmp_path, BIBLE, beats_for(moved), manifest)
    s2, s3 = by_id(manifest, "S2"), by_id(manifest, "S3")
    assert s2["chain"]["frozen"] == "accepted take" and s2["chain"]["decision"] == "CHAIN"
    assert s3["chain"]["decision"] == "NONE" and s3["chain"]["reason"].startswith("depth cap")
    deps = tc.chain_dependencies(manifest["shots"])
    assert not any(deps.get(p) for s, p in deps.items() if p)  # no CHAIN shot depends on a CHAIN shot


def _sent_job(tmp_path, sid, job="J9", result=True):
    fp = render_fingerprint(resolve_paths(tmp_path, by_id(read_manifest(tmp_path), sid)), False)
    jd = tmp_path / "jobs" / job
    jd.mkdir(parents=True)
    (jd / "batch_request.json").write_text(json.dumps({"slots": [{"shot_id": sid, "input_digest": fp}]}),
                                           encoding="utf-8")
    if result:
        (jd / "lane_result.json").write_text("{}", encoding="utf-8")


def test_refresh_never_changes_a_shot_whose_current_design_has_a_take(tmp_path):
    write_film(tmp_path, two_shots())
    accept(tmp_path, "S1")
    _sent_job(tmp_path, "S2")  # S2 was sent unchained, take finished, QC not run yet
    text = (tmp_path / "shots_manifest.json").read_bytes()
    summary = tc.refresh(tmp_path, extractor=Extractor())
    assert summary["skipped_take_sent"] == ["S2"] and not summary["written"]
    assert (tmp_path / "shots_manifest.json").read_bytes() == text


def _finished_job(tmp_path, sid, job, custody, clip=False):
    _sent_job(tmp_path, sid, job=job, result=False)
    jd = tmp_path / "jobs" / job
    (jd / "lane_result.json").write_text(json.dumps({"children": [
        {"slot_id": sid, "custody": custody, "reason": "SUBMITTED_NO_RESULT"}]}), encoding="utf-8")
    if clip:
        (jd / "BATCHES_V2" / job / "verified_clips").mkdir(parents=True)
        (jd / "BATCHES_V2" / job / "verified_clips" / f"{sid}.mp4").write_bytes(b"x")


def test_a_finished_job_that_never_held_a_take_does_not_freeze_the_design(tmp_path):
    # ship1 D58: S009 / S026 stayed CHAIN_REF_NOT_APPLIED because never-delivered batches counted as "take sent".
    write_film(tmp_path, two_shots())
    accept(tmp_path, "S1")
    _finished_job(tmp_path, "S2", "J1", "AMBIGUOUS")
    _finished_job(tmp_path, "S2", "J2", "FAILED_TERMINAL")
    assert tc._sent_designs(tmp_path, read_manifest(tmp_path)["shots"]) == set()
    summary = tc.refresh(tmp_path, extractor=Extractor())
    assert summary["applied"] == ["S2"] and summary["skipped_take_sent"] == []


def test_a_finished_job_with_a_clip_or_a_result_still_freezes_the_design(tmp_path):
    write_film(tmp_path, two_shots())
    accept(tmp_path, "S1")
    _finished_job(tmp_path, "S2", "J1", "AMBIGUOUS", clip=True)  # f142 shape: held, clip on disk
    assert tc._sent_designs(tmp_path, read_manifest(tmp_path)["shots"]) == {"S2"}
    _finished_job(tmp_path, "S2", "J2", "RESULT")
    (tmp_path / "jobs" / "J1" / "BATCHES_V2" / "J1" / "verified_clips" / "S2.mp4").unlink()
    assert tc._sent_designs(tmp_path, read_manifest(tmp_path)["shots"]) == {"S2"}
    (tmp_path / "jobs" / "J2" / "lane_result.json").write_text("not json", encoding="utf-8")
    assert tc._sent_designs(tmp_path, read_manifest(tmp_path)["shots"]) == {"S2"}  # unreadable = still sent


def test_annotate_freezes_a_shot_whose_current_design_has_a_take(tmp_path):
    raw = [shot(1), shot(2)]
    write_film(tmp_path, raw, annotate=False)  # flag OFF era
    _sent_job(tmp_path, "S2")
    manifest = {"shots": copy.deepcopy(raw)}
    tc.annotate(tmp_path, BIBLE, beats_for(raw), manifest)
    s2 = by_id(manifest, "S2")
    assert s2["compiled_prompt"] == PROMPT and s2["chain"]["frozen"] == "take sent"


def test_a_new_predecessor_link_is_cut_before_a_frozen_successor(tmp_path):
    raw = [shot(1), shot(2), shot(3)]
    write_film(tmp_path, raw)
    accept(tmp_path, "S1")
    assert tc.refresh(tmp_path, extractor=Extractor())["applied"] == ["S2"]
    accept(tmp_path, "S2")  # S2 accepted with CHAIN -> S1
    grown = [shot(0)] + copy.deepcopy(raw)  # new S0 before S1: fresh plan S1 CHAIN -> S0, S2 depth cap
    grown[1]["compiled_prompt"] = PROMPT + " Redesigned."  # S1 no longer accepted, so it is not frozen
    manifest = {"shots": grown}
    tc.annotate(tmp_path, BIBLE, beats_for(grown), manifest)
    s1, s2 = by_id(manifest, "S1"), by_id(manifest, "S2")
    assert s2["chain"]["frozen"] == "accepted take" and s2["chain"]["prev_shot_id"] == "S1"
    assert s1["chain"]["decision"] == "NONE" and s1["chain"]["reason"].startswith("depth cap")
    deps = tc.chain_dependencies(manifest["shots"])
    assert not any(deps.get(p) for p in deps.values() if p)


def test_refresh_skips_an_outstanding_shot_that_is_not_the_last_one(tmp_path):
    write_film(tmp_path, [shot(1), shot(2), shot(3, chars=("BRYCE",))])
    accept(tmp_path, "S1")
    _outstanding_entry(tmp_path, "S2")
    text = (tmp_path / "shots_manifest.json").read_bytes()
    summary = tc.refresh(tmp_path, extractor=Extractor())
    assert summary["skipped_outstanding"] == ["S2"] and summary["applied"] == [] and not summary["written"]
    assert (tmp_path / "shots_manifest.json").read_bytes() == text


def test_depth_follows_the_real_links_when_a_frozen_shot_moves_first(tmp_path):
    raw = [shot(1), shot(2), shot(3)]
    write_film(tmp_path, raw)
    accept(tmp_path, "S1")
    assert tc.refresh(tmp_path, extractor=Extractor())["applied"] == ["S2"]
    accept(tmp_path, "S2")  # S2 accepted with CHAIN -> S1
    moved = copy.deepcopy(raw)
    moved[1]["order"], moved[2]["order"], moved[0]["order"] = 1, 2, 3  # new order S2, S3, S1
    moved[0]["compiled_prompt"] = PROMPT + " Redesigned."
    manifest = {"shots": moved}
    tc.annotate(tmp_path, BIBLE, beats_for(moved), manifest)
    deps = tc.chain_dependencies(manifest["shots"])
    assert deps["S2"] == "S1"  # frozen link kept
    assert not any(deps.get(p) for p in deps.values() if p)  # no CHAIN shot depends on a CHAIN shot


def test_annotate_freezes_a_legacy_take_qc_has_seen_without_a_job_dir(tmp_path):
    raw = [shot(1), shot(2)]
    write_film(tmp_path, raw, annotate=False)
    fp = render_fingerprint(resolve_paths(tmp_path, by_id(read_manifest(tmp_path), "S2")), False)
    (tmp_path / "qc_audit_report.json").write_text(json.dumps({"passed_clips": {}, "per_shot_qc": {
        "S2": {"fingerprint": None, "candidates": [{"fingerprint": fp, "verdict": "FAIL"}]}}}), encoding="utf-8")
    manifest = {"shots": copy.deepcopy(raw)}
    tc.annotate(tmp_path, BIBLE, beats_for(raw), manifest)
    assert by_id(manifest, "S2")["chain"]["frozen"] == "take sent" and by_id(manifest, "S2")["compiled_prompt"] == PROMPT


# ------------------------------------------------------------------------------------- AP1 continuity leak (B513)
def test_tears_and_speech_never_become_a_wet_fact_and_the_subject_owns_the_clause():
    shots = [shot(1, chars=("ANDRE", "MIA"), wardrobe_resolved="x",
                  action_summary="Mia looks up at Andre with wet eyes and asks it quietly."),
             shot(2, chars=("ANDRE", "MIA"), wardrobe_resolved="x", opening_state="Mia's eyes red and wet, Andre still."),
             shot(3, chars=("ANDRE",), opening_state="Andre, eyes slightly swollen from crying, sits down."),
             shot(4, chars=("ANDRE",), action_summary="Andre, soaked to the skin, says it.")]
    st = tc.continuity_states(BIBLE, beats_for(shots), shots)
    for sid in ("S1", "S2", "S3", "S4"):
        for cid, facts in st[sid]["characters"].items():
            assert not any("eyes" in str(facts[k]) or "asks" in str(facts[k]) for k in ("wet", "injury")), (sid, cid)
    assert st["S1"]["characters"]["ANDRE"]["wet"] is None and st["S1"]["characters"]["MIA"]["wet"] is None
    assert st["S3"]["characters"]["ANDRE"]["injury"] is None
    assert st["S4"]["characters"]["ANDRE"]["wet"] == "soaked to the skin"  # the speech clause is dropped, not the fact
    # fixes-6 M3: after the speech verb the rest of the sentence goes (fail-safe), so this fact is not derived
    alone = _each_alone([shot(5, chars=("ANDRE",), action_summary="Andre says it, soaked to the skin.")])
    assert alone["S5"]["characters"]["ANDRE"]["wet"] is None
    assert "asks" not in tc.continuity_sentence(st["S1"]) and "eyes" not in tc.continuity_sentence(st["S2"])


def test_a_fact_belongs_to_the_first_named_character_in_the_clause():
    shots = [shot(1, chars=("ANDRE", "MIA"), wardrobe_resolved="x", action_summary="Mia, soaked, stares at Andre.")]
    st = tc.continuity_states(BIBLE, beats_for(shots), shots)
    assert st["S1"]["characters"]["ANDRE"]["wet"] is None  # Andre is first in the bible but not the clause subject


def _old_derivation_film(tmp_path):
    """A manifest annotated by derivation 1: the tear/speech clause was a 'wet' fact on S1 and S2."""
    leak = "Mia looks up at Andre with wet eyes and asks it quietly."
    raw = [shot(1, chars=("ANDRE", "MIA"), action_summary=leak), shot(2, chars=("ANDRE", "MIA"))]
    m = write_film(tmp_path, raw)
    for s in m["shots"]:
        bad = "Continuity (visible facts, keep exactly): Mia Tran: " + leak.rstrip(".") + "."
        s["compiled_prompt"] = tc._insert_sentence(PROMPT, bad)
        s["continuity"] = {"version": tc.VERSION, "sentence": bad, "characters": {}}
    (tmp_path / "shots_manifest.json").write_text(json.dumps(m), encoding="utf-8")
    return raw


def test_an_older_derivation_is_re_derived_for_an_accepted_take_but_not_in_flight(tmp_path):
    raw = _old_derivation_film(tmp_path)
    accept(tmp_path, "S1")
    job = tmp_path / "jobs" / "J1"
    job.mkdir(parents=True)
    (job / "batch_request.json").write_text(json.dumps({"slots": [{"shot_id": "S2"}]}), encoding="utf-8")
    manifest = {"shots": copy.deepcopy(raw)}
    tc.annotate(tmp_path, BIBLE, beats_for(raw), manifest)
    s1, s2 = by_id(manifest, "S1"), by_id(manifest, "S2")
    assert "frozen" not in s1["chain"] and "asks it quietly" not in s1["compiled_prompt"]
    assert s1["continuity"]["derivation"] == tc.DERIVATION
    assert s2["chain"]["frozen"] == "in flight" and "asks it quietly" in s2["compiled_prompt"]


def test_a_current_derivation_keeps_an_accepted_take_frozen(tmp_path):
    raw = [shot(1), shot(2)]
    write_film(tmp_path, raw)
    accept(tmp_path, "S2")
    manifest = {"shots": copy.deepcopy(raw)}
    tc.annotate(tmp_path, BIBLE, beats_for(raw), manifest)
    assert by_id(manifest, "S2")["chain"]["frozen"] == "accepted take"


def test_an_accepted_take_in_flight_with_an_older_derivation_stays_frozen_in_flight(tmp_path):
    # H1: in flight wins over the accepted-take re-derivation; the slot's prompt must not change under it.
    raw = _old_derivation_film(tmp_path)
    accept(tmp_path, "S2")
    job = tmp_path / "jobs" / "J1"
    job.mkdir(parents=True)
    (job / "batch_request.json").write_text(json.dumps({"slots": [{"shot_id": "S2"}]}), encoding="utf-8")
    before = by_id(json.loads((tmp_path / "shots_manifest.json").read_text(encoding="utf-8")), "S2")
    manifest = {"shots": copy.deepcopy(raw)}
    tc.annotate(tmp_path, BIBLE, beats_for(raw), manifest)
    s2 = by_id(manifest, "S2")
    assert s2["chain"]["frozen"] == "in flight"
    assert s2["compiled_prompt"] == before["compiled_prompt"]
    assert s2["continuity"] == before["continuity"]


def test_quoted_speech_is_not_a_visible_fact():
    # M3: a fact word inside quoted dialogue is speech, not a state.
    shots = [shot(1, chars=("ANDRE",), action_summary='Andre whispers, "I am soaked."')]
    st = tc.continuity_states(BIBLE, beats_for(shots), shots)
    assert st["S1"]["characters"]["ANDRE"]["wet"] is None


def test_a_fact_belongs_to_the_nearest_name_before_the_fact_word():
    # M4: "Mia watches Andre limp" -> the limp is Andre's.
    shots = [shot(1, chars=("ANDRE", "MIA"), action_summary="Mia watches Andre limp.")]
    st = tc.continuity_states(BIBLE, beats_for(shots), shots)
    assert st["S1"]["characters"]["ANDRE"]["injury"]
    assert st["S1"]["characters"]["MIA"]["injury"] is None


def test_the_tear_guard_only_drops_a_fact_word_next_to_the_eyes():
    # M5: "eyes" far from the fact word does not cancel it.
    shots = [shot(1, chars=("ANDRE",), action_summary="Andre is soaked and his eyes scan the barn.")]
    st = tc.continuity_states(BIBLE, beats_for(shots), shots)
    assert st["S1"]["characters"]["ANDRE"]["wet"]
    shots = [shot(1, chars=("ANDRE",), action_summary="Andre has a bleeding nose and swollen eyes.")]
    st = tc.continuity_states(BIBLE, beats_for(shots), shots)
    assert st["S1"]["characters"]["ANDRE"]["injury"]


# ------------------------------------------------------------------------------------- Codex AP1 fixes-6 M3-M6
def _each_alone(shots):
    """Each shot in its own scene: facts are never inherited from the shot before."""
    return {s["shot_id"]: tc.continuity_states(BIBLE, beats_for([s]), [s])[s["shot_id"]] for s in shots}


def test_single_quoted_speech_is_not_a_fact_and_not_time_or_weather():
    # M3: 'It will rain at night' is a line, not night and not rain; an apostrophe ("Andre's") is not a quote.
    shots = [shot(1, chars=("ANDRE",), action_summary="Andre whispers, 'It will rain at night, I am soaked.'"),
             shot(2, chars=("ANDRE",), action_summary="Andre says it will rain at night."),
             shot(3, chars=("ANDRE",), action_summary="Andre's shirt is soaked.")]
    st = _each_alone(shots)
    assert st["S1"]["characters"]["ANDRE"]["wet"] is None
    assert st["S1"]["time_of_day"] != "night" and st["S1"]["weather"] == "indoors, dry"
    assert st["S2"]["time_of_day"] != "night" and st["S2"]["weather"] == "indoors, dry"   # speech clause
    assert st["S3"]["characters"]["ANDRE"]["wet"]


def test_acted_time_and_weather_still_count_outside_speech():
    shots = [shot(1, chars=("ANDRE",), action_summary="Andre walks out into the rain at night.")]
    st = _each_alone(shots)
    assert st["S1"]["time_of_day"] == "night" and st["S1"]["weather"] not in (None, "indoors, dry")


def test_a_possessive_pronoun_after_an_object_belongs_to_the_clause_subject():
    # M4: "Andre lifts Mia with his bruised wrist" -> Andre's injury; a verb before the pronoun keeps the nearest name.
    shots = [shot(1, chars=("ANDRE", "MIA"), action_summary="Andre lifts Mia with his bruised wrist."),
             shot(2, chars=("ANDRE", "MIA"), action_summary="Mia watches Andre rub his bruised wrist."),
             shot(3, chars=("ANDRE", "MIA"), action_summary="Andre holds Mia's bruised wrist.")]
    st = _each_alone(shots)
    assert st["S1"]["characters"]["ANDRE"]["injury"] and st["S1"]["characters"]["MIA"]["injury"] is None
    assert st["S2"]["characters"]["ANDRE"]["injury"] and st["S2"]["characters"]["MIA"]["injury"] is None
    assert st["S3"]["characters"]["MIA"]["injury"] and st["S3"]["characters"]["ANDRE"]["injury"] is None


def test_eyes_as_a_verb_is_not_a_tear_marker():
    # M5: "soaked and eyes the barn" keeps wet; "wet eyes" / "eyes red and wet" stay tears.
    shots = [shot(1, chars=("ANDRE",), action_summary="Andre stands soaked and eyes the barn."),
             shot(2, chars=("ANDRE",), action_summary="Andre looks down with wet eyes."),
             shot(3, chars=("ANDRE",), opening_state="Andre, eyes red and wet, stands still.")]
    st = _each_alone(shots)
    assert st["S1"]["characters"]["ANDRE"]["wet"]
    assert st["S2"]["characters"]["ANDRE"]["wet"] is None and st["S3"]["characters"]["ANDRE"]["wet"] is None


def test_a_speech_verb_drops_the_rest_of_its_sentence_and_single_quotes_are_never_paired():
    # fixes-6 M3 (re-review 2): an apostrophe inside a single-quoted line ("Don't") must not end the line early, and a
    # plural possessive ("farmers'") must not open one that swallows an acted fact.
    shots = [shot(1, chars=("ANDRE",), action_summary="Andre whispers, 'Don't move, it rains at night and I am soaked.'"),
             shot(2, chars=("ANDRE",), action_summary="Andre whispers, 'Stop. It rains at night.' He stands soaked."),
             shot(3, chars=("ANDRE",), action_summary='Andre says, "Stop. It rains." He walks into the rain at night.'),
             shot(4, chars=("ANDRE",), action_summary="The farmers' coats are soaked.")]
    st = _each_alone(shots)
    assert st["S1"]["characters"]["ANDRE"]["wet"] is None
    assert st["S1"]["time_of_day"] != "night" and st["S1"]["weather"] == "indoors, dry"
    assert st["S2"]["characters"]["ANDRE"]["wet"] and st["S2"]["time_of_day"] != "night"
    assert st["S3"]["time_of_day"] == "night" and st["S3"]["weather"] not in (None, "indoors, dry")
    assert st["S4"]["characters"]["ANDRE"]["wet"]


def test_a_sentence_that_is_a_single_quoted_line_is_speech_even_without_a_verb():
    # Codex AP1 fix6c Medium: the exact input, outer quotes kept; an inner plural possessive does not close the line
    shots = [shot(1, chars=("ANDRE",), action_summary="'The farmers' coats are soaked.'"),
             shot(2, chars=("ANDRE",), opening_state="Andre stands still.",
                  action_summary="'The farmers' coats are soaked at night.' Andre waits."),
             shot(3, chars=("ANDRE",), action_summary="'Run!' Andre is soaked.")]
    st = _each_alone(shots)
    assert st["S1"]["characters"]["ANDRE"]["wet"] is None
    assert st["S2"]["characters"]["ANDRE"]["wet"] is None and st["S2"]["time_of_day"] != "night"
    assert st["S3"]["characters"]["ANDRE"]["wet"]


def test_a_speaking_clause_drops_its_own_time_and_weather():
    # fixes-6 finding 6, accepted fail-safe: the whole clause with the speech verb goes, acted night/rain included.
    st = _each_alone([shot(1, chars=("ANDRE",), action_summary="At night Andre whispers under the falling rain.")])
    assert st["S1"]["time_of_day"] != "night" and st["S1"]["weather"] == "indoors, dry"


def test_and_never_moves_the_fact_to_the_clause_subject():
    # fixes-6 M4: "Andre lifts Mia and her soaked coat" -> Mia's coat (or nobody's), never Andre's.
    st = _each_alone([shot(1, chars=("ANDRE", "MIA"), action_summary="Andre lifts Mia and her soaked coat.")])
    assert st["S1"]["characters"]["ANDRE"]["wet"] is None


def test_eyes_followed_by_that_is_a_tear_not_the_verb():
    # fixes-6 M5: "wet eyes that glisten" is a tear; only a determiner after "eyes" makes it the verb.
    shots = [shot(1, chars=("ANDRE",), action_summary="Andre has wet eyes that glisten in the lamplight."),
             shot(2, chars=("ANDRE",), action_summary="Andre stands soaked and eyes the barn.")]
    st = _each_alone(shots)
    assert st["S1"]["characters"]["ANDRE"]["wet"] is None
    assert st["S2"]["characters"]["ANDRE"]["wet"]


def test_derivation_2_facts_on_an_accepted_take_are_re_derived(tmp_path):
    # M6: a sentence compiled by derivation 2 (before the fixes-6 rules) must not stay frozen as current.
    assert tc.DERIVATION >= 3
    raw = _old_derivation_film(tmp_path)
    m = json.loads((tmp_path / "shots_manifest.json").read_text(encoding="utf-8"))
    for s in m["shots"]:
        s["continuity"]["derivation"] = 2
    (tmp_path / "shots_manifest.json").write_text(json.dumps(m), encoding="utf-8")
    accept(tmp_path, "S1")
    manifest = {"shots": copy.deepcopy(raw)}
    tc.annotate(tmp_path, BIBLE, beats_for(raw), manifest)
    s1 = by_id(manifest, "S1")
    assert "frozen" not in s1["chain"] and "asks it quietly" not in s1["compiled_prompt"]
    assert s1["continuity"]["derivation"] == tc.DERIVATION
