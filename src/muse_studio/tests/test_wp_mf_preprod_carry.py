"""WP-MF item 2 (FINAL_CRAFT_PLAN 2026-11-27): preprod answers reach the compiled shot, and story facts said only in
the narration of a silent shot become a HARD preprod finding the model fixes with an on-picture caption; the master
runs the story-fact audit as a fail gate. Offline: tmp_path only, fake model callables, no provider."""

import json
import re
from pathlib import Path

from muse_studio import cli
from muse_studio.core import preprod as pp
from muse_studio.core import preprod_carry as carry
from muse_studio.core import preprod_director as pd
from muse_studio.core import preprod_review as rv
from muse_studio.core import story_fact_audit as sfa
from muse_studio.tests.test_preprod_fast import SRT, _bible, _good_beats, _write

FACT_LINE = "The bank gave Andre 30 days to pay $24,800, or the farm would go to public auction."
FACT_SRT = SRT + f"""
6
00:00:14,000 --> 00:00:19,000
{FACT_LINE}
"""
CAPTION = "$24,800 IN 30 DAYS - OR PUBLIC AUCTION"
CARRIED = ("must_show", "enters", "exits", "prop_holder", "addressee", "listener_anchor")


def _load(P, name):
    return json.loads((P / name).read_text(encoding="utf-8"))


def _build(tmp_path, srt=SRT, flag=True):
    P = tmp_path / "proj"
    pp.prepare(P, _write(tmp_path, srt))
    segs = _load(P, "preprod/segments.json")
    man = _load(P, "preprod/manifest.json")
    chunks = {c["chunk_id"]: c for c in man["chunks"]}
    build = _good_beats(segs)

    def call(prompt):
        if "story bible for" in prompt:
            return json.dumps(_bible())
        m = re.search(r"beats for (chunk_\d+)", prompt)
        assert m, prompt[:200]
        return json.dumps({"chunk_id": m.group(1), "beats": build(chunks[m.group(1)])})

    assert not pp.run_with_callable(P, call, max_workers=2)["errors"]
    code, rep = pp.finish(P, flag_overrides={pd.FLAG: True} if flag else None)
    assert code == 0, rep.get("error") or rep.get("validation")
    return P


def _patch(P, rnd, ops):
    pd.director_answer(P, rnd).write_text(json.dumps({"round": rnd, "ops": ops}), encoding="utf-8")
    code, rep = pp.finish(P)
    assert code == 0, rep.get("error")
    return rep


def _shots_of(P, beat_id):
    """The beat's own compiled shots (director_pass inserts like ``B001__dp_establish1`` are not compiled shots)."""
    return [s for s in _load(P, "shots_manifest.json")["shots"] if s.get("beat_id") == beat_id]


# ------------------------------------------------------------------------------------------------ carry
def test_director_answer_reaches_the_compiled_shot(tmp_path):
    P = _build(tmp_path)
    beats = _load(P, "beats.json")
    first, last = beats[0]["beat_id"], beats[-1]["beat_id"]
    dlg = next(b for b in beats if b.get("dialogue") and b.get("speaker") == "Andre Quinn")
    pid = _load(P, "story_bible.json")["props_ledger"][0]["id"]
    _patch(P, 1, [
        {"op": "must_show", "index": 0, "plant_beat": first, "payoff_beat": last},
        {"op": "set", "beat_id": last, "fields": {"blocking": {"exits": ["CHAR_BRYCE"]}}},
        {"op": "prop", "prop_id": pid, "holder_tracking": {first: "CHAR_ANDRE"}},
    ])
    bible = _load(P, "story_bible.json")
    assert bible["must_show"][0]["plant_beat"] == first
    assert next(p for p in bible["props_ledger"] if p["id"] == pid)["holder_tracking"] == {first: "CHAR_ANDRE"}

    s_first, s_last = _shots_of(P, first)[0], _shots_of(P, last)[-1]
    assert {"index": 0, "what": bible["must_show"][0]["what"], "roles": ["plant"]} in s_first["must_show"]
    assert any(m["index"] == 0 and m["roles"] == ["payoff"] for m in s_last["must_show"])
    assert s_last["exits"] == ["CHAR_BRYCE"]
    assert s_first["prop_holder"][pid] == {"in": "CHAR_ANDRE", "out": "CHAR_ANDRE"}
    s_dlg = _shots_of(P, dlg["beat_id"])[0]
    assert s_dlg["addressee"] == "CHAR_BRYCE"
    assert s_dlg["listener_anchor"]["mode"] == "VISIBLE"

    # carrier_shot: the row names one shot id, that shot gets the carrier role
    _patch(P, 2, [{"op": "must_show", "index": 0, "carrier_shot": s_last["shot_id"]}])
    s_last = next(s for s in _load(P, "shots_manifest.json")["shots"] if s["shot_id"] == s_last["shot_id"])
    assert any("carrier" in m["roles"] for m in s_last["must_show"])


def test_flag_off_compiles_no_carried_keys(tmp_path):
    P = _build(tmp_path, flag=False)
    for s in _load(P, "shots_manifest.json")["shots"]:
        assert not set(CARRIED) & set(s), s["shot_id"]


def test_shot_fields_is_pure_data():
    bible = {"world_rules": {pd.FLAG: True}, "must_show": [{"what": "x", "plant_beat": "B1", "carrier_shot": "S9"}]}
    beat = {"blocking": {"enters": ["CHAR_A"], "exits": []}, "dialogue": ""}
    assert carry.shot_fields(bible, beat, "B1", "S9") == {
        "must_show": [{"index": 0, "what": "x", "roles": ["plant", "carrier"]}], "enters": ["CHAR_A"]}
    assert carry.shot_fields(bible, {}, "B2", "S2") == {}
    assert carry.enabled(bible) and not carry.enabled({"world_rules": {pd.FLAG: "true"}})


# ------------------------------------------------------------------------------------------------ story facts
def test_silent_narration_fact_is_hard_and_a_caption_fixes_it(tmp_path):
    P = _build(tmp_path, FACT_SRT)
    beat = next(b for b in _load(P, "beats.json") if "30 days" in json.dumps(b) or
                any(s["text"] == FACT_LINE for s in _load(P, "preprod/segments.json")
                    if s["id"] in (b.get("narration") or [])))
    shot = _shots_of(P, beat["beat_id"])[0]
    assert shot["audio_mode"] == "SILENT_ACTION" and not shot.get("voiceover_text")

    rows = rv.story_fact_findings(P, blocking=True)
    hard = [r for r in rows if r["severity"] == "HARD"]
    assert hard and {r["class"] for r in hard} == {"MISSING_CARRIER"}
    assert {r["beat_id"] for r in hard} == {beat["beat_id"]}
    assert all(r["severity"] == "WARN" for r in rv.story_fact_findings(P))   # flag off: advisory, unchanged

    _patch(P, 1, [{"op": "set", "beat_id": beat["beat_id"], "fields": {"scene_card_overlay": CAPTION}}])
    shot = _shots_of(P, beat["beat_id"])[0]
    assert shot["scene_card_overlay"] == CAPTION
    assert not [r for r in rv.story_fact_findings(P, blocking=True) if r["severity"] == "HARD"]


def test_review_gate_opens_the_fact_only_with_the_flag(tmp_path):
    P = _build(tmp_path, FACT_SRT)
    _, rep = rv.review_gate(P, code_only=True)
    opened = [f for f in rep["findings"] if f["class"] == "MISSING_CARRIER" and f.get("status") == "open"]
    assert opened and all(f["severity"] == "HARD" for f in opened)

    (tmp_path / "off").mkdir()
    P2 = _build(tmp_path / "off", FACT_SRT, flag=False)
    _, rep2 = rv.review_gate(P2, code_only=True)
    rows2 = [f for f in rep2["findings"] if f["class"] == "MISSING_CARRIER"]
    assert rows2 and all(f.get("status") == "noted" and f["severity"] == "WARN" for f in rows2)


def test_caption_guard_rejects_invented_facts_and_long_lines(tmp_path):
    P = _build(tmp_path, FACT_SRT)
    beats, bible, segs = (_load(P, "beats.json"), _load(P, "story_bible.json"),
                          _load(P, "preprod/segments.json"))
    bid = beats[-1]["beat_id"]
    _, _, _, errs = pd.apply_ops(bible, beats, [
        {"op": "set", "beat_id": bid, "fields": {"scene_card_overlay": "$99,000 DUE IN 7 DAYS"}}], segs)
    assert errs and "not in the source text" in errs[0]
    nb, nbeats, _, errs = pd.apply_ops(bible, beats, [
        {"op": "set", "beat_id": bid, "fields": {"scene_card_overlay": "$24,800\n  in 30 days"}}], segs)
    assert errs == [] and next(b for b in nbeats if b["beat_id"] == bid)["scene_card_overlay"] == "$24,800 in 30 days"
    _, _, _, errs = pd.apply_ops(bible, beats, [
        {"op": "set", "beat_id": bid, "fields": {"scene_card_overlay": "x" * (pd.CAPTION_MAX + 1)}}], segs)
    assert errs


def test_prop_holder_tracking_op_validates(tmp_path):
    P = _build(tmp_path)
    beats, bible, segs = (_load(P, "beats.json"), _load(P, "story_bible.json"),
                          _load(P, "preprod/segments.json"))
    pid = bible["props_ledger"][0]["id"]
    for bad in ({"B999": "CHAR_ANDRE"}, {beats[0]["beat_id"]: "CHAR_NOPE"}, {}, ["CHAR_ANDRE"]):
        _, _, _, errs = pd.apply_ops(bible, beats, [{"op": "prop", "prop_id": pid, "holder_tracking": bad}], segs)
        assert errs, bad
    _, _, _, errs = pd.apply_ops(bible, beats, [{"op": "prop", "prop_id": pid}], segs)
    assert errs
    nb, _, _, errs = pd.apply_ops(bible, beats, [
        {"op": "prop", "prop_id": pid, "holder_tracking": {beats[0]["beat_id"]: "Nobody"}}], segs)
    assert errs == [] and next(p for p in nb["props_ledger"] if p["id"] == pid)["holder_tracking"] == {
        beats[0]["beat_id"]: "none"}


# ------------------------------------------------------------------------------------------------ master gate
def test_master_gate_fails_on_missing_high_and_unverified_lock(tmp_path, monkeypatch):
    out = tmp_path / "MASTER_OUTPUT" / "final_master_1080p.mp4"
    on = {"world_rules": {pd.FLAG: True}}
    assert cli._master_story_fact_gate(tmp_path, {"world_rules": {}}, out) is None
    assert cli._master_story_fact_gate(tmp_path, None, out) is None

    seen = {}

    def fake(project, srt_path=None, master_path=None):
        seen["master"] = master_path
        return rep
    monkeypatch.setattr(sfa, "audit_project", fake)
    rep = {"missing_high": 1, "facts": [{"shot_id": "S002", "kind": "MONEY", "text": "$24,800", "severity": "HIGH",
                                         "status": "MISSING_CARRIER"}]}
    gate = cli._master_story_fact_gate(tmp_path, on, out)
    assert gate["ok"] is False and gate["missing"] == [{"kind": "MONEY", "text": "$24,800", "shot_id": "S002"}]
    assert seen["master"] == out
    assert json.loads((out.parent / "story_fact_audit.json").read_text(encoding="utf-8"))["missing_high"] == 1
    rep = {"missing_high": 0, "facts": [], "lock_error": "FileNotFoundError: no master_lock.json"}
    assert cli._master_story_fact_gate(tmp_path, on, out)["ok"] is False
    rep = {"missing_high": 0, "facts": []}
    assert cli._master_story_fact_gate(tmp_path, on, out) == {
        "ok": True, "missing_high": 0, "missing": [], "report": str(out.parent / "story_fact_audit.json")}


def test_master_gate_on_a_real_project_without_master_fails_closed(tmp_path):
    P = _build(tmp_path, FACT_SRT)
    gate = cli._master_story_fact_gate(P, _load(P, "story_bible.json"), P / "MASTER_OUTPUT" / "missing.mp4")
    assert gate["ok"] is False and "lock_error" in gate


def test_fact_without_a_compiled_shot_stays_warn(tmp_path, monkeypatch):
    """A HIGH fact only in a source cue the condense step dropped has no patchable beat: WARN, never a dead S1."""
    (tmp_path / "shots_manifest.json").write_text(json.dumps({"shots": [{"shot_id": "S002", "beat_id": "B002"}]}),
                                                  encoding="utf-8")
    (tmp_path / "beats.json").write_text(json.dumps([{"beat_id": "B002"}]), encoding="utf-8")
    monkeypatch.setattr(sfa, "audit_project", lambda project_dir, *a, **kw: {"facts": [
        {"shot_id": None, "srt_cue": 3, "kind": "DEADLINE", "text": "2 weeks", "severity": "HIGH",
         "status": "MISSING_CARRIER"},
        {"shot_id": "S002", "kind": "MONEY", "text": "$24,800", "severity": "HIGH", "status": "MISSING_CARRIER"}]})
    rows = rv.story_fact_findings(tmp_path, blocking=True)
    assert [(r["severity"], r["beat_id"]) for r in rows] == [("WARN", None), ("HARD", "B002")]
    monkeypatch.setattr(sfa, "audit_project", lambda project_dir, *a, **kw: {"facts": [
        {"shot_id": "S002", "kind": k, "text": t, "severity": "HIGH", "status": "MISSING_CARRIER"}
        for k, t in (("MONEY", "$24,800"), ("DEADLINE", "30 days"), ("STAKE", "auction"))]})
    rows = rv.story_fact_findings(tmp_path, blocking=True)
    assert len(rows) == 1 and all(t in rows[0]["finding"] for t in ("$24,800", "30 days", "auction"))


# ------------------------------------------------------------------------------------------------ Codex review fixes
def test_hard_fact_names_the_beat_beats_json_has(tmp_path, monkeypatch):
    """A model split keeps its own beat id; a director_pass insert maps to its source beat; an unknown beat is WARN."""
    shots = [{"shot_id": "S1", "beat_id": "B1__mf_split1"}, {"shot_id": "S2", "beat_id": "B2__dp_establish1"},
             {"shot_id": "S3", "beat_id": "B9"}]
    (tmp_path / "shots_manifest.json").write_text(json.dumps({"shots": shots}), encoding="utf-8")
    (tmp_path / "beats.json").write_text(json.dumps([{"beat_id": "B1__mf_split1"}, {"beat_id": "B2"}]),
                                         encoding="utf-8")
    monkeypatch.setattr(sfa, "audit_project", lambda project_dir, *a, **kw: {"facts": [
        {"shot_id": sid, "kind": "MONEY", "text": "$500", "severity": "HIGH", "status": "MISSING_CARRIER"}
        for sid in ("S1", "S2", "S3")]})
    rows = rv.story_fact_findings(tmp_path, blocking=True)
    assert sorted((r["severity"], r["beat_id"], r["shot_id"]) for r in rows) == [
        ("HARD", "B1__mf_split1", "S1"), ("HARD", "B2", "S2"), ("WARN", None, "S3")]


def test_card_too_long_for_its_shot_is_hard(tmp_path, monkeypatch):
    card = "FINAL NOTICE: 30 DAYS. PAY $24,800 OR PUBLIC AUCTION."
    shots = [{"shot_id": "S1", "beat_id": "B1", "scene_card_overlay": card, "target_trim_duration_s": 1.5},
             {"shot_id": "S2", "beat_id": "B2", "scene_card_overlay": card, "target_trim_duration_s": 3.5},
             {"shot_id": "S3", "beat_id": "B3", "scene_card_overlay": "PORCH", "target_trim_duration_s": 1.0}]
    (tmp_path / "shots_manifest.json").write_text(json.dumps({"shots": shots}), encoding="utf-8")
    (tmp_path / "beats.json").write_text(json.dumps([{"beat_id": "B1", "scene_card_overlay": card},
                                                     {"beat_id": "B2", "scene_card_overlay": card},
                                                     {"beat_id": "B3"}]), encoding="utf-8")
    monkeypatch.setattr(sfa, "audit_project", lambda project_dir, *a, **kw: {"facts": []})
    rows = rv.story_fact_findings(tmp_path, blocking=True)
    assert [(r["class"], r["severity"], r["beat_id"]) for r in rows] == [("CAPTION_UNREADABLE", "HARD", "B1")]
    assert rv.story_fact_findings(tmp_path, blocking=False) == []
    assert sfa.card_window_s(3.5) >= sfa.card_read_s(card) > sfa.card_window_s(1.5)
    assert sfa.card_read_s("x" * pd.CAPTION_MAX) <= sfa.card_window_s(3.0)


def test_partial_fix_of_a_grouped_finding_is_progress():
    a = [{"key": "code|MISSING_CARRIER|B2|S2", "finding": "HIGH MONEY '$24,800', DEADLINE '30 days' (shot S2)"}]
    b = [{"key": "code|MISSING_CARRIER|B2|S2", "finding": "HIGH MONEY '$24,800' (shot S2)"}]
    assert sorted(f["key"] for f in a) == sorted(f["key"] for f in b) and pd._sigs(a) != pd._sigs(b)


def test_caption_guard_accepts_a_fact_split_by_a_sound_tag():
    segs = [{"id": "L1", "kind": "text", "text": "She owed $24", "chapter_id": "CH01"},
            {"id": "L2", "kind": "sound", "text": "[sighs]", "chapter_id": "CH01"},
            {"id": "L3", "kind": "text", "text": "thousand.", "chapter_id": "CH01"}]
    before = [{"beat_id": "B1"}]
    assert pd._caption_guard(before, [{"beat_id": "B1", "scene_card_overlay": "$24 thousand owed"}], segs) == []
    assert pd._caption_guard(before, [{"beat_id": "B1", "scene_card_overlay": "$25 thousand owed"}], segs)


def test_audit_credits_only_shots_in_the_master():
    shots = [{"shot_id": "S1", "narration": "She owed $500.", "audio_mode": "SILENT_ACTION"},
             {"shot_id": "S2", "dialogue": "She owed $500.", "audio_mode": "NATIVE_DIALOGUE"}]
    assert sfa.audit(shots)["missing_high"] == 0
    res = sfa.audit(shots, rendered_shot_ids={"S1"})
    assert res["missing_high"] >= 1 and any(f["kind"] == "MONEY" and f["status"] == "MISSING_CARRIER"
                                            for f in res["facts"])


def _gate_with(tmp_path, monkeypatch, facts, super_log=()):
    out = tmp_path / "MASTER_OUTPUT" / "final_master_1080p.mp4"
    out.parent.mkdir(parents=True, exist_ok=True)
    (out.parent / "master_lock.json").write_text(json.dumps({"super_log": list(super_log)}), encoding="utf-8")
    monkeypatch.setattr(sfa, "audit_project", lambda project, srt_path=None, master_path=None: {
        "missing_high": sum(f["status"] == "MISSING_CARRIER" for f in facts), "facts": facts})
    return cli._master_story_fact_gate(tmp_path, {"world_rules": {pd.FLAG: True}}, out)


def test_master_gate_fails_a_condensed_out_fact_only(tmp_path, monkeypatch):
    """A cue fact of a line condense dropped fails the master (preprod raised it HARD, the model can restore it); a
    cue-only fact of a kept line (a number split by a cue break: "$24" / "thousand") is listed, never failed."""
    _dropped_project(tmp_path)
    weeks = dict(sfa.extract_facts("2 weeks")[0], shot_id=None, srt_cue=3, severity="HIGH", status="MISSING_CARRIER")
    split = dict(sfa.extract_facts("$24")[0], shot_id=None, srt_cue=4, severity="HIGH", status="MISSING_CARRIER")
    gate = _gate_with(tmp_path, monkeypatch, [weeks, split])
    assert gate["ok"] is False and gate["missing_high"] == 1
    assert [m["text"] for m in gate["missing"]] == ["2 weeks"]
    assert [m["srt_cue"] for m in gate["source_only"]] == [4]
    assert _gate_with(tmp_path, monkeypatch, [split])["ok"] is True


def test_plan_audit_ignores_an_old_master_lock_and_sees_lines_outside_the_kept_shots(tmp_path):
    """Preprod audits the plan (a stale master_lock.json must not decide carriers), and the SRT span covers every
    source line of segments_full.json, so a line condense dropped before the first kept shot is still audited."""
    pdir = tmp_path / "preprod"
    pdir.mkdir()
    (pdir / "segments_full.json").write_text(json.dumps([
        {"id": "L1", "kind": "text", "text": "The debt was $500.", "cues": [1], "start_s": 0.0, "end_s": 2.0},
        {"id": "L2", "kind": "text", "text": "He walked home.", "cues": [2], "start_s": 5.0, "end_s": 7.0}]),
        encoding="utf-8")
    srt = tmp_path / "source.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:02,000\nThe debt was $500.\n\n"
                   "2\n00:00:05,000 --> 00:00:07,000\nHe walked home.\n", encoding="utf-8")
    (tmp_path / "story_bible.json").write_text(json.dumps({"source_srt_path": str(srt), "characters": []}),
                                               encoding="utf-8")
    shot = {"shot_id": "S1", "beat_id": "B1", "source_start_s": 5.0, "source_end_s": 7.0,
            "scene_card_overlay": "The debt was $500", "duration_s": 4.0}
    (tmp_path / "shots_manifest.json").write_text(json.dumps({"shots": [shot]}), encoding="utf-8")
    (tmp_path / "MASTER_OUTPUT").mkdir()
    (tmp_path / "MASTER_OUTPUT" / "master_lock.json").write_text(json.dumps({"super_log": []}), encoding="utf-8")
    plan = sfa.audit_project(tmp_path, plan_only=True)
    money = [f for f in plan["facts"] if f["kind"] == "MONEY"]
    assert money and all(f["status"] == "CARRIED" for f in money) and "lock_error" not in plan
    # the same project read for a master: the old lock's empty super_log decides, so the card is not credited
    assert any(f["status"] == "MISSING_CARRIER" for f in sfa.audit_project(tmp_path)["facts"] if f["kind"] == "MONEY")


def _dropped_project(tmp_path):
    pdir = tmp_path / "preprod"
    pdir.mkdir()
    full = [{"id": "L1", "kind": "text", "text": "His wrist was bruised for 2 weeks.", "cues": [3], "start_s": 5.0,
             "chapter_id": "CH01"},
            {"id": "L2", "kind": "text", "text": "The county sent its final notice.", "cues": [4], "start_s": 10.0,
             "chapter_id": "CH01"}]
    (pdir / "segments_full.json").write_text(json.dumps(full), encoding="utf-8")
    (pdir / "segments.json").write_text(json.dumps(full[1:]), encoding="utf-8")
    shots = [{"shot_id": "S1", "beat_id": "B1", "source_start_s": 10.0}]
    (tmp_path / "shots_manifest.json").write_text(json.dumps({"shots": shots}), encoding="utf-8")
    (tmp_path / "beats.json").write_text(json.dumps([{"beat_id": "B1"}]), encoding="utf-8")
    return full


def test_condense_dropped_high_fact_is_hard_on_the_next_kept_beat(tmp_path, monkeypatch):
    full = _dropped_project(tmp_path)
    fact = dict(sfa.extract_facts("2 weeks")[0], shot_id=None, srt_cue=3, severity="HIGH", status="MISSING_CARRIER")
    monkeypatch.setattr(sfa, "audit_project", lambda project_dir, *a, **kw: {"facts": [fact]})
    rows = rv.story_fact_findings(tmp_path, blocking=True)
    assert [(r["class"], r["severity"], r["beat_id"], r["shot_id"]) for r in rows] == [
        ("CONDENSE_DROPPED_FACT", "HARD", "B1", "S1")]
    assert "L1" in rows[0]["finding"] and "2 weeks" in rows[0]["finding"]
    assert [r["severity"] for r in rv.story_fact_findings(tmp_path, blocking=False)] == ["WARN"]
    # the caption guard accepts the dropped line's words, still rejects an invented one
    before = [{"beat_id": "B1"}]
    assert pd._caption_guard(before, [{"beat_id": "B1", "scene_card_overlay": "Bruised for 2 weeks"}], full) == []
    assert pd._caption_guard(before, [{"beat_id": "B1", "scene_card_overlay": "Bruised for 3 weeks"}], full)
    assert pd._fact_source(tmp_path) == full


def test_master_gate_fails_a_card_too_short_to_read(tmp_path, monkeypatch):
    card = "FINAL NOTICE: 30 DAYS. PAY $24,800 OR PUBLIC AUCTION."
    fact = {"shot_id": "S2", "kind": "MONEY", "text": "$24,800", "severity": "HIGH", "status": "CARRIED",
            "carriers": [{"shot_id": "S2", "field": "scene_card_overlay"}]}
    short = [{"shot_id": "S2", "kind": "card", "t0_s": 0.09, "t1_s": 0.45, "text": card}]
    gate = _gate_with(tmp_path, monkeypatch, [fact], short)
    assert gate["ok"] is False and gate["unreadable"][0]["shot_id"] == "S2"
    long = [{"shot_id": "S2", "kind": "card", "t0_s": 0.25, "t1_s": 2.85, "text": card}]
    assert _gate_with(tmp_path, monkeypatch, [fact], long)["ok"] is True
    spoken = dict(fact, carriers=[{"shot_id": "S2", "field": "scene_card_overlay"}, {"shot_id": "S5", "field": "dialogue"}])
    assert _gate_with(tmp_path, monkeypatch, [spoken], short)["ok"] is True


def test_model_added_bridge_beat_with_its_shot_is_not_beat_without_shot():
    """A director bridge B5__mf_bridge1 compiles to S5__mf_bridge1 with its own beat id: not a dead S1."""
    beats = [{"beat_id": "B5", "segment_ids": []}, {"beat_id": "B5__mf_bridge1", "segment_ids": []},
             {"beat_id": "B6", "segment_ids": []}]
    man = {"shots": [{"shot_id": "S5", "beat_id": "B5"}, {"shot_id": "S5__mf_bridge1", "beat_id": "B5__mf_bridge1"}]}
    rows = [f for f in rv.code_checks(beats, {"characters": [], "locations": []}, man)
            if f["class"] == "BEAT_WITHOUT_SHOT"]
    assert [f["beat_id"] for f in rows] == ["B6"]


def test_review_and_director_views_label_beat_fields_by_their_patch_names():
    # A view that prints "opening:" makes lens models patch a field named "opening", which the gate rejects.
    beat = {"beat_id": "B001", "shot_id": "S001", "chapter_id": "CH01", "location": "LOC_A",
            "characters_present": ["CHAR_A"], "framing": "Medium Shot",
            "action_summary": "He sits.", "opening_state": "He sits on the bench."}
    view = rv._chapter_view("CH01", [beat], {"characters": [{"id": "CHAR_A", "name": "A"}]}, {"shots": []}, [])
    line = pd._beat_line(beat, {})
    for text in (view, line):
        labels = set(re.findall(r"^\s+([a-z_]+): ", text, re.M)) - {"shots", "props", "sound", "VO", "silent"}
        assert {"action_summary", "opening_state"} <= labels
        assert labels <= set(rv.PATCH_FIELDS) | set(pd.BEAT_FIELDS), labels


def test_a_number_split_by_a_cue_break_reads_whole_and_a_dropped_line_still_fails(tmp_path):
    """Codex r3: cues "The price is $24" / "thousand." gave the fact $24, so the dropped line "$24 thousand" did not
    match it and the master passed with the price gone. The cue reader now carries the scale word back."""
    srt = tmp_path / "source.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:02,000\nThe price is $24\n\n"
                   "2\n00:00:02,000 --> 00:00:04,000\nthousand.\n\n"
                   "3\n00:00:05,000 --> 00:00:07,000\nHe walked home.\n", encoding="utf-8")
    cues = sfa._srt_cues(srt)
    assert cues[0] == (1, "The price is $24 thousand")
    money = [f for f in sfa.extract_facts(cues[0][1]) if f["kind"] == "MONEY"]
    assert [f["value"] for f in money] == [24000]
    pdir = tmp_path / "preprod"
    pdir.mkdir()
    full = [{"id": "L1", "kind": "text", "text": "The price is $24 thousand.", "cues": [1, 2], "start_s": 0.0},
            {"id": "L2", "kind": "text", "text": "He walked home.", "cues": [3], "start_s": 5.0}]
    (pdir / "segments_full.json").write_text(json.dumps(full), encoding="utf-8")
    (pdir / "segments.json").write_text(json.dumps(full[1:]), encoding="utf-8")
    fact = dict(money[0], shot_id=None, srt_cue=1, severity="HIGH", status="MISSING_CARRIER")
    assert rv.dropped_segment(tmp_path, fact)["id"] == "L1"
    # a cue that does not end on a number keeps its text
    assert sfa._srt_cues(srt, span_s=(5.0, 7.0)) == [(3, "He walked home.")]
