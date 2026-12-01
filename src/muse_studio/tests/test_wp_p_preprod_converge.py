"""WP P (preprod converges): restage never rewrites a model-patched beat, the director round cap, `--fresh`."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from muse_studio.core import preprod as pp
from muse_studio.core import preprod_director as pd
from muse_studio.tests.test_wp_mf_preprod_director import (  # noqa: F401 (no_fact_audit is a fixture)
    _fake_model, _finished, _load, _prepared, no_fact_audit)

RED_TEXT = "Andre picks up the keys from the table."


def _final_beats(P):
    """The beats the compiler used: the directed list when the director pass is on, else beats.json."""
    if (P / "beats.directed.json").is_file():
        return _load(P, "beats.directed.json")["beats"]
    return _load(P, "beats.json")


def _red_patch(P, rnd=1, source="director"):
    beats = _load(P, "beats.json")
    bid = next(b["beat_id"] for b in beats if not b.get("dialogue"))
    path = pd.director_answer(P, rnd) if source == "director" else pd.lens_patch_path(P, rnd)
    path.write_text(json.dumps({"round": rnd, "ops": [
        {"op": "set", "beat_id": bid, "fields": {"action_summary": RED_TEXT}}]}), encoding="utf-8")
    return bid


@pytest.mark.parametrize("source", ["director", "lens"])
def test_finish_keeps_a_patched_red_beat_as_the_model_wrote_it(tmp_path, source):
    """B012 (farmer25_s4): the director's text was replaced by the frame-out template after replay."""
    P, _, _ = _finished(tmp_path)
    bid = _red_patch(P, source=source)
    code, rep = pp.finish(P)
    assert code == 0, rep.get("error")
    beat = next(b for b in _final_beats(P) if b["beat_id"] == bid)
    assert beat["action_summary"] == RED_TEXT
    assert "restage_note" not in beat and "restage_from" not in beat
    assert bid not in {r["beat_id"] for r in rep["restaged"]}
    assert bid in rep["restage_skipped_patched"]
    # still RED: the review raises it for the next model round (never a silent template)
    levels = {s["generability"]["level"] for s in _load(P, "shots_manifest.json")["shots"]
              if pp._source_beat_id(s) == bid}
    assert "RED" in levels


def test_restage_red_skips_only_patched_ids():
    from muse_studio.tests.test_preprod_fast import _bible
    bible = pp.build_story_bible(_bible(), "x.srt")
    beats = [{"beat_id": bid, "shot_id": sid, "characters_present": ["CHAR_ANDRE"], "speaker": None,
              "location": "LOC_RING", "framing": "Insert", "action_summary": RED_TEXT,
              "opening_state": "Andre's hand rests on the towel."} for bid, sid in (("B001", "S001"), ("B002", "S002"))]
    manifest = {"shots": [{**b} for b in beats]}
    ratings = pp.rate_manifest(manifest, bible)
    assert ratings["S001"]["level"] == ratings["S002"]["level"] == "RED"
    skipped = []
    log = pp.restage_red(beats, manifest, ratings, bible, cinematic_cutaways=False, patched={"B002"}, skipped=skipped)
    assert [r["beat_id"] for r in log] == ["B001"] and skipped == ["B002"]
    assert beats[1]["action_summary"] == RED_TEXT and "restage_from" not in beats[1]
    assert beats[0]["restage_from"][0]["action_summary"] == RED_TEXT


@pytest.mark.parametrize("case", ["set", "scene_wide"])
def test_finish_records_the_beats_a_patch_really_wrote(tmp_path, case):
    """Codex r1 H2: the protected set is the beats whose restage fields (preprod.RESTAGE_FIELDS) apply_ops really
    changed, not the op's beat_id. A metadata field (time of day, a scene-wide story day), a no-op set, a waive and a
    director answer not accepted yet protect none (s4: scene-wide ops marked 66/66 beats and switched the restage off)."""
    P, _, _ = _finished(tmp_path)
    beats = _load(P, "beats.json")
    ids = [b["beat_id"] for b in beats]
    if case == "set":
        ops = [{"op": "set", "beat_id": ids[2], "fields": {"framing": "Wide Shot"}},
               {"op": "set", "beat_id": ids[4], "fields": {"time_of_day": "night"}},
               {"op": "set", "beat_id": ids[1], "fields": {"action_summary": beats[1]["action_summary"]}},
               {"op": "waive", "finding": "x|y|B9|-", "reason": "r"}]
        want = {ids[2]}
    else:
        ops = [{"op": pd._a1.OP, "beat_id": ids[0], "story_day": 2}]
        want = set()
    pd.director_answer(P, 1).write_text(json.dumps({"round": 1, "ops": ops}), encoding="utf-8")
    pd.director_answer(P, 2).write_text(json.dumps({"round": 2, "ops": [
        {"op": "set", "beat_id": ids[3], "fields": {"framing": "Wide Shot"}}]}), encoding="utf-8")
    pd.director_dir(P).mkdir(parents=True, exist_ok=True)
    (pd.director_dir(P) / "auto_state.json").write_text('{"round": 1}', encoding="utf-8")
    if case == "scene_wide":   # a1_fields_v1 on (a replayed story_fields op does nothing with it off); the hook
        bible = _load(P, "story_bible.json")   # alone: this tiny fixture does not carry the a1 fields finish validates
        bible["world_rules"][pd._a1.FLAG] = True
        _, out, info = pd.finish_hook(P, bible, beats, pd._segments(P))
        assert not info.get("error") and set(info["patched_beat_ids"]) == want
        assert any(b.get("story_day") == 2 for b in out if b["beat_id"] != ids[0])   # the op did write the scene
        return
    code, rep = pp.finish(P)
    assert code == 0, rep.get("error")
    assert set(rep["model_first"]["patched_beat_ids"]) == want
    assert _load(P, "preprod_report.json")["model_first"]["patched_beat_ids"] == sorted(want)


def test_changed_beat_ids_ignores_new_beats():
    """A split / bridge output is a new beat: the MF2 restage may still reframe it as itself."""
    before = [{"beat_id": "B1", "framing": "MCU"}, {"beat_id": "B2", "framing": "MCU", "blocking": "a"}]
    after = [{"beat_id": "B1", "framing": "WS"}, {"beat_id": "B2", "framing": "MCU", "blocking": "b"},
             {"beat_id": "B2__mf_bridge1", "framing": "MCU"}]
    assert pd.changed_beat_ids(before, after) == {"B1"}   # a blocking-only change protects nothing


@pytest.mark.parametrize("flag", [True, None])
def test_review_gate_restage_gets_the_patched_ids(tmp_path, monkeypatch, flag):
    """The review's fix-round restage (preprod_review.review_gate) protects the same beats, with or without
    stale_lock_v1; with the model-first flag off nothing is protected (no patch is replayed then)."""
    from muse_studio.core import preprod_review as rv
    from muse_studio.tests import test_review_s1_v1 as s1
    P = s1._project(tmp_path)
    if flag:
        s1._rules(P, **{pd.FLAG: True})
    beats = s1._load(P, "beats.json")
    bid, lens_bid = beats[1]["beat_id"], beats[0]["beat_id"]
    rp = P / "preprod_report.json"   # what finish recorded for the replayed patches
    rep = json.loads(rp.read_text(encoding="utf-8"))
    rep.setdefault("model_first", {})["patched_beat_ids"] = [bid]
    rp.write_text(json.dumps(rep), encoding="utf-8")
    # Codex r1 H1: this round's lens fix (its lens_patch file is written only after the review) is protected too
    s1._answer(P, s1._row(P, patch={"action_summary": "Andre stands in noon light."}))
    rate = rv.P.rate_manifest
    seen = []

    def red(manifest, bible):
        ratings = rate(manifest, bible)
        next(iter(ratings.values()))["level"] = "RED"
        return ratings

    def restage(beats, *_a, **kw):
        seen.append(set(kw.get("patched") or ()))
        return []

    monkeypatch.setattr(rv.P, "rate_manifest", red)
    monkeypatch.setattr(rv.P, "restage_red", restage)
    rv.review_gate(P)
    assert seen and seen[0] == ({bid, lens_bid} if flag else set())


def _lazy(P, rnd, prompt):
    """A director that patches one beat and leaves every finding open."""
    b = _load(P, "beats.json")[0]
    return {"round": rnd, "ops": [{"op": "set", "beat_id": b["beat_id"], "fields": {"subtext": f"r{rnd}"}}]}


def _shifting_lens(P):
    """A continuity lens that reports one new beat per call: every re-review differs, so the run never stops on
    "no progress" and only the round cap ends it."""
    calls = []

    def lens(P_, kind, chapter):
        if kind != "continuity":
            return []
        calls.append(chapter)
        b = _load(P, "beats.json")[len(calls) % len(_load(P, "beats.json"))]
        return [{"beat_id": b["beat_id"], "severity": "HARD", "class": "PRESENCE_POP_IN",
                 "finding": f"pop-in {len(calls)}"}]
    return lens


def test_auto_default_cap_is_two_director_rounds(tmp_path, no_fact_audit):
    """farmer25_s4 ran 3 director rounds (52 wall min) and still had 13 S1 open; R5 (2026-12-01): the shipped
    default is 2 rounds, no third."""
    assert pd.MAX_ROUNDS == 2
    P, segs, man = _prepared(tmp_path)
    code, info = pd.auto_run(P, _fake_model(P, segs, man, director=_lazy, lens=_shifting_lens(P)))
    rep = _load(P, "preprod/director/MODEL_FIRST_REPORT.json")
    assert code == pd.EXIT_BLOCKED and rep["rounds"] == 2 and "2 director rounds done" in rep["reason"]
    assert "round 1 of 2" in pd.director_task(P, 1).read_text(encoding="utf-8")
    assert "round 2 of 2" in pd.director_task(P, 2).read_text(encoding="utf-8")
    assert not pd.director_answer(P, 3).is_file() and not pd.director_task(P, 3).is_file()


def test_auto_default_cap_still_stops_on_no_progress(tmp_path, no_fact_audit):
    """The no-progress stop still ends a run before the cap: the same open findings after r01 -> verdict, no r02."""
    P, segs, man = _prepared(tmp_path)
    code, info = pd.auto_run(P, _fake_model(P, segs, man, director=_lazy))
    rep = _load(P, "preprod/director/MODEL_FIRST_REPORT.json")
    assert rep["rounds"] == 1 and "no progress" in rep["reason"]
    assert "round 1 of 2" in pd.director_task(P, 1).read_text(encoding="utf-8")
    assert not pd.director_answer(P, 2).is_file()


def test_rerun_without_state_refuses_and_fresh_starts_at_round_one(tmp_path, no_fact_audit):
    """A rerun that dropped auto_state.json would replay every old patch as accepted; one that kept it resumes at the
    old round count. `fresh` archives the old run (moved, never deleted) and the new run starts at round 1."""
    P, segs, man = _prepared(tmp_path)
    model = _fake_model(P, segs, man, director=_lazy)
    pd.auto_run(P, model)
    old_patch = pd.director_answer(P, 1).read_bytes()
    state = pd.director_dir(P) / "auto_state.json"
    assert _load(P, "preprod/director/auto_state.json")["round"] == 1
    state.unlink()
    code, info = pd.auto_step(P)
    assert code == pd.EXIT_ERROR and "--fresh" in info["summary"]
    code, info = pd.auto_step(P, fresh=True)
    arch = Path(info["archived"])
    assert (arch / "preprod" / "answers" / "director_patch_r01.json").read_bytes() == old_patch
    assert (arch / "preprod" / "director" / "director_task_r01.md").is_file()
    assert not list(pd.answers_dir(P).glob("*_patch_r*.json"))
    assert code == pd.EXIT_WAIT and _load(P, "preprod/director/auto_state.json")["round"] == 0
    code, info = pd.auto_run(P, model)
    rep = _load(P, "preprod/director/MODEL_FIRST_REPORT.json")
    assert rep["rounds"] == 1 and pd.director_answer(P, 1).is_file()
    # a kept state with the old round count: fresh starts over too (no instant "rounds done" verdict)
    code, info = pd.auto_step(P, fresh=True)
    assert code == pd.EXIT_WAIT and _load(P, "preprod/director/auto_state.json")["round"] == 0
    assert len(list((P / "preprod" / "director_runs").iterdir())) == 2


def test_cli_auto_passes_max_rounds_and_fresh(tmp_path, monkeypatch):
    from muse_studio import cli
    seen = {}

    def step(project_dir, **kw):
        seen.update(kw)
        return pd.EXIT_PASS, {"summary": "ok"}

    monkeypatch.setattr(pd, "auto_step", step)
    assert cli.main(["preprod", "auto", str(tmp_path)]) == 0
    assert seen["max_rounds"] is None and seen["fresh"] is False   # None: the state's cap, else MAX_ROUNDS
    assert cli.main(["preprod", "auto", str(tmp_path), "--max-rounds", "3", "--fresh"]) == 0
    assert seen["max_rounds"] == 3 and seen["fresh"] is True


def test_explicit_cap_survives_a_plain_resume(tmp_path, no_fact_audit):
    """Codex r1 M9: `--max-rounds 3` then a plain `preprod auto` resume keeps the cap of 3 (not the default 2)."""
    P, segs, man = _prepared(tmp_path)
    code, _ = pd.auto_step(P, max_rounds=3)
    assert code == pd.EXIT_WAIT
    pd.auto_run(P, _fake_model(P, segs, man, director=_lazy))
    rep = _load(P, "preprod/director/MODEL_FIRST_REPORT.json")
    # the lazy director stops on "no progress" after r01, not on a cap of 1
    assert "round 1 of 3" in pd.director_task(P, 1).read_text(encoding="utf-8")
    assert "director rounds done" not in rep["reason"] and "no progress" in rep["reason"]
    assert _load(P, "preprod/director/auto_state.json")["max_rounds"] == 3


def test_fresh_archives_before_a_chunk_wait_and_auto_run_archives_once(tmp_path, no_fact_audit):
    """Codex r1 M7: a `--fresh` call that stops at the chunk wave has archived already; auto_run(fresh=True) archives
    once, not again after every WAIT (that would move this run's own answers away)."""
    P, segs, man = _prepared(tmp_path)
    pd.answers_dir(P).mkdir(parents=True, exist_ok=True)
    pd.director_answer(P, 1).write_text('{"round": 1, "ops": []}', encoding="utf-8")
    code, info = pd.auto_step(P, fresh=True)
    assert code == pd.EXIT_WAIT and str(info["stage"]).startswith("chunks") and info.get("archived")
    assert not pd.director_answer(P, 1).is_file()
    code, _ = pd.auto_run(P, _fake_model(P, segs, man, director=_lazy), fresh=True)
    assert _load(P, "preprod/director/MODEL_FIRST_REPORT.json")["rounds"] == 1
    assert len(list((P / "preprod" / "director_runs").iterdir())) == 1   # the auto_run's fresh found nothing to move


def test_rejected_answer_alone_does_not_block_a_run(tmp_path, no_fact_audit):
    """Codex r1 M8: `.rejectedN.json` is never replayed, so it does not trip the missing-state guard."""
    P, segs, man = _prepared(tmp_path)
    pd.answers_dir(P).mkdir(parents=True, exist_ok=True)
    (pd.answers_dir(P) / "director_patch_r01.rejected1.json").write_text("{}", encoding="utf-8")
    code, info = pd.auto_step(P)
    assert code == pd.EXIT_WAIT, info.get("summary")


def _junction(link, target):
    try:
        os.symlink(target, link, target_is_directory=True)
    except OSError:
        import subprocess
        if subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True).returncode:
            pytest.skip("cannot create a symlink or junction here")


@pytest.mark.parametrize("where", ["director_runs", "director"])
def test_fresh_never_moves_through_a_link(tmp_path, no_fact_audit, where):
    """Codex r1 H3: a junction at director_runs (archive outside the project) or at a run folder (files from outside
    moved in) stops `--fresh` with an error; nothing moves."""
    (tmp_path / "p").mkdir()
    P, segs, man = _prepared(tmp_path / "p")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("x", encoding="utf-8")
    pd.answers_dir(P).mkdir(parents=True, exist_ok=True)
    pd.director_answer(P, 1).write_text('{"round": 1, "ops": []}', encoding="utf-8")
    link = (P / "preprod" / "director_runs") if where == "director_runs" else pd.director_dir(P)
    link.parent.mkdir(parents=True, exist_ok=True)
    _junction(link, outside)
    try:
        code, info = pd.auto_step(P, fresh=True)
        assert code == pd.EXIT_ERROR and "link" in info["summary"]
        assert pd.director_answer(P, 1).is_file() and sorted(x.name for x in outside.iterdir()) == ["keep.txt"]
    finally:
        os.rmdir(link)   # the link itself, never its target


# ---- Codex r2 ---------------------------------------------------------------------------------------------------------
def test_resume_never_keeps_an_older_template_on_a_patched_beat(tmp_path):
    """Codex r2 H2: an unchanged source resumes beats.directed.json verbatim; a model-patched beat that an older
    finish (before WP P) templated there is rebuilt from the patch instead."""
    P, _, _ = _finished(tmp_path)
    bid = _red_patch(P)
    code, rep = pp.finish(P)
    assert code == 0, rep.get("error")
    dpath = P / "beats.directed.json"
    if not dpath.is_file():
        pytest.skip("director pass off in this fixture: nothing is resumed")
    doc = json.loads(dpath.read_text(encoding="utf-8"))
    beat = next(b for b in doc["beats"] if b["beat_id"] == bid)
    beat.update(action_summary="OLD TEMPLATE", restage_note="frame-out", restage_from=[{"level": "RED"}])
    dpath.write_text(json.dumps(doc), encoding="utf-8")
    code, rep = pp.finish(P)
    assert code == 0, rep.get("error")
    beat = next(b for b in _final_beats(P) if b["beat_id"] == bid)
    assert beat["action_summary"] == RED_TEXT and "restage_note" not in beat


def test_merged_resume_keeps_the_patched_ids(tmp_path, monkeypatch):
    """Codex r2 H2: a merged project with approved stills resumes its beats.json, which already holds the patch, so the
    replay changes nothing; the ids the previous finish recorded stay protected."""
    from muse_studio.core import beat_merge, director_wiring
    P, _, _ = _finished(tmp_path)
    bid = _red_patch(P)
    code, rep = pp.finish(P)
    assert code == 0 and bid in rep["model_first"]["patched_beat_ids"]
    other = next(b["beat_id"] for b in _load(P, "beats.json") if b["beat_id"] != bid)
    monkeypatch.setattr(beat_merge, "enabled", lambda bible: True)
    monkeypatch.setattr(director_wiring, "frozen_beat_ids", lambda p, beats: {other: "still"})
    monkeypatch.setattr(pp, "_previously_merged", lambda p: True)
    monkeypatch.setattr(beat_merge, "reconcile_report", lambda beats, old: {
        "beats_before": len(beats), "beats_after": len(beats), "merges_by_type": {}, "refusals": []})
    monkeypatch.setattr(beat_merge, "write_report", lambda p, r: None)
    code, rep = pp.finish(P)
    assert code == 0, rep.get("error")
    assert rep.get("beat_merge", {}).get("state") == "resumed" or rep["beat_merge"]
    assert bid in rep["model_first"]["patched_beat_ids"]
    beat = next(b for b in _final_beats(P) if b["beat_id"] == bid)
    assert beat["action_summary"] == RED_TEXT and "restage_note" not in beat


def test_review_rerun_protects_a_lens_patch_of_an_earlier_review(tmp_path, monkeypatch):
    """Codex r2 H1: lens patch A is harvested (no finish since), the review runs again with a new patch on beat B:
    A is a no-change row now but still the model's text, so the restage gets it too."""
    from muse_studio.core import preprod_review as rv
    from muse_studio.tests import test_review_s1_v1 as s1
    P = s1._project(tmp_path)
    s1._rules(P, **{pd.FLAG: True})
    beats = s1._load(P, "beats.json")
    a, b = beats[0]["beat_id"], beats[1]["beat_id"]
    row_a = s1._row(P, patch={"action_summary": "Andre stands in noon light."}, beat=0)
    s1._answer(P, row_a)
    rv.review_gate(P)
    s1._answer(P, row_a, s1._row(P, patch={"action_summary": "Andre sits in noon light."}, beat=1,
                                 text="noon follows night"))
    rate = rv.P.rate_manifest
    seen = []

    def red(manifest, bible):
        ratings = rate(manifest, bible)
        next(iter(ratings.values()))["level"] = "RED"
        return ratings

    def restage(beats, *_a, **kw):
        seen.append(set(kw.get("patched") or ()))
        return []

    monkeypatch.setattr(rv.P, "rate_manifest", red)
    monkeypatch.setattr(rv.P, "restage_red", restage)
    rv.review_gate(P)
    assert seen and {a, b} <= seen[0]


def test_zero_round_cap_opens_no_director_round(tmp_path, no_fact_audit):
    """Codex r2 M9: `--max-rounds 0` is kept as 0 (review only), never read back as the default 1."""
    P, segs, man = _prepared(tmp_path)
    pd.auto_step(P, max_rounds=0)
    pd.auto_run(P, _fake_model(P, segs, man, director=_lazy))
    assert _load(P, "preprod/director/auto_state.json")["max_rounds"] == 0
    assert not pd.director_task(P, 1).is_file()


def test_archive_creates_nothing_through_a_linked_preprod(tmp_path):
    """Codex r2 M-H3: with preprod/ a junction, archive_run refuses before any mkdir (nothing created outside)."""
    from muse_studio.core import preprod_review as rv
    P = tmp_path / "p"
    P.mkdir()
    (P / rv.REPORT_FILE).write_text("{}", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    link = P / "preprod"
    _junction(link, outside)
    try:
        with pytest.raises(ValueError):
            pd.archive_run(P)
        assert list(outside.iterdir()) == [] and (P / rv.REPORT_FILE).is_file()
    finally:
        os.rmdir(link)


# ------------------------------------------------------------------------- WP P round 2: answer-time gates
NOTICE = "The county sent a final notice: pay $24,800 in 30 days or the farm goes to public auction."
FULL_CAP = "COUNTY FINAL NOTICE: $24,800 IN 30 DAYS OR PUBLIC AUCTION"


def _fact_beats(*caps):
    out = []
    for i, cap in enumerate(caps, 1):
        b = {"beat_id": f"B00{i}", "narration": NOTICE if i == 1 else "", "characters_present": []}
        if cap:
            b["scene_card_overlay"] = cap
        out.append(b)
    return out


def test_carrier_gate_rejects_a_dropped_caption_fact():
    """Arm a (s4 r01): the director cut NOTICE out of the B002 caption to pass the caption guard."""
    before = _fact_beats(FULL_CAP)
    after = _fact_beats("30 DAYS, PAY $24,800 OR THE FARM GOES TO PUBLIC AUCTION")
    errs = pd.carrier_gate(before, after, {"characters": []})
    assert len(errs) == 1 and "drops a story fact" in errs[0] and "'notice'" in errs[0]


def test_carrier_gate_keeps_missing_carrier_open_until_every_high_fact_is_on_screen():
    errs = pd.carrier_gate(_fact_beats(None), _fact_beats("$24,800 IN 30 DAYS"), {"characters": []},
                           missing_beats=["B001"])
    assert len(errs) == 1 and "MISSING_CARRIER stays open" in errs[0]
    assert "'notice'" in errs[0] and "'auction'" in errs[0] and "'$24,800'" not in errs[0]


def test_carrier_gate_follows_a_merged_missing_carrier_beat():
    after = [dict(b, beat_id="B001__mf_merge") for b in _fact_beats(None)]
    errs = pd.carrier_gate(_fact_beats(None), after, {"characters": []}, missing_beats=["B001"])
    assert len(errs) == 1 and errs[0].startswith("B001: MISSING_CARRIER stays open")


def test_carrier_gate_accepts_facts_split_across_two_captions():
    """A fact counts wherever it is carried: a list too long for one caption is split, never dropped."""
    after = _fact_beats("$24,800 IN 30 DAYS", "FINAL NOTICE: PUBLIC AUCTION")
    assert pd.carrier_gate(_fact_beats(None), after, {"characters": []}, missing_beats=["B001"]) == []
    # and the split captions pass the caption guard (every caption fact is in the source)
    assert pd._caption_guard(_fact_beats(None), after, [{"text": NOTICE, "kind": "text"}]) == []


def test_caption_guard_reads_an_all_caps_possessive_name():
    """Arm a: "BRYCE'S" got the key "bryce's" and the guard rejected a caption the source states."""
    from muse_studio.core import story_fact_audit as sfa
    names = [f for f in sfa.extract_facts("BRYCE'S STUDENT WRIST BRUISED FOR 2 WEEKS") if f["kind"] == "NAME"]
    assert names and all("'" not in str(f.get("text", "")).lower().replace("bryce's", "bryce") for f in names)
    seg = [{"text": "Bryce's student had a bruised wrist for 2 weeks.", "kind": "text"}]
    after = [{"beat_id": "B001", "scene_card_overlay": "BRYCE'S STUDENT WRIST BRUISED FOR 2 WEEKS"}]
    assert pd._caption_guard([{"beat_id": "B001"}], after, seg) == []


def _plain_beat(P):
    beats = _load(P, "beats.json")
    return beats, _load(P, "story_bible.json"), next(b for b in beats if not b.get("dialogue"))


def test_red_gate_rejects_a_written_beat_left_red_with_family_and_evidence(tmp_path):
    P, _, _ = _finished(tmp_path)
    beats, bible, b = _plain_beat(P)
    after = [dict(x, action_summary=RED_TEXT) if x["beat_id"] == b["beat_id"] else x for x in beats]
    errs = pd.red_gate(beats, after, bible)
    assert len(errs) == 1 and errs[0].startswith(f"{b['beat_id']}: still RED after this patch: ")
    assert "keys" in errs[0]   # the evidence quotes the beat text
    # an untouched RED beat is not this answer's problem ... unless it has an open RED_SHOT_OPEN
    assert pd.red_gate(after, after, bible) == []
    assert len(pd.red_gate(after, after, bible, red_open=[b["beat_id"]])) == 1


def test_hard_gate_rejects_a_new_unlisted_character_but_not_an_inherited_one(tmp_path):
    P, _, _ = _finished(tmp_path)
    beats0, bible, b = _plain_beat(P)
    keep, other = b["characters_present"][0], next(c for c in bible["characters"]
                                                   if c["id"] != b["characters_present"][0])
    # the beat shows one character; the patch names another in its opening_state
    beats = [dict(x, characters_present=[keep], opening_state="The room is quiet.")
             if x["beat_id"] == b["beat_id"] else x for x in beats0]
    first = str(other.get("name") or other["id"]).split()[0]
    after = [dict(x, opening_state=f"{first} waits by the door.") if x["beat_id"] == b["beat_id"] else x
             for x in beats]
    errs = pd.hard_gate(bible, beats, bible, after)
    assert any(e.startswith(f"{b['beat_id']}: this patch adds HARD OPENING_STATE_UNLISTED_CHAR") for e in errs)
    # the beat already had it: a further edit of the beat adds nothing new
    again = [dict(x, framing="Wide") if x["beat_id"] == b["beat_id"] else x for x in after]
    assert not [e for e in pd.hard_gate(bible, after, bible, again) if "OPENING_STATE_UNLISTED_CHAR" in e]
    # a merge-created beat (arm b s4: B027__mf_merge) is judged against the beats it replaced
    mid = f"{b['beat_id']}__mf_merge"
    merged = [dict(x, beat_id=mid, opening_state=f"{first} waits by the door.") if x["beat_id"] == b["beat_id"]
              else x for x in beats]
    assert any(e.startswith(f"{mid}: this patch adds HARD OPENING_STATE_UNLISTED_CHAR")
               for e in pd.hard_gate(bible, beats, bible, merged))


def test_director_answer_rejection_lists_op_errors_and_gates_in_one_pass(tmp_path):
    P, _, _ = _finished(tmp_path)
    beats, _, b = _plain_beat(P)
    pd.director_answer(P, 1).write_text(json.dumps({"round": 1, "ops": [
        {"op": "set", "beat_id": "B999", "fields": {"framing": "Wide"}},
        {"op": "set", "beat_id": b["beat_id"], "fields": {"action_summary": RED_TEXT}}]}), encoding="utf-8")
    errs = pd.validate_director_answer(P, 1, [])
    assert any("B999" in e for e in errs)
    red = [e for e in errs if "still RED" in e]
    assert red and red[0].endswith("(judged on the ops that applied)")


def test_lens_patch_left_red_is_rejected_only_with_the_model_first_flag():
    from muse_studio.core import preprod_review as rv
    from muse_studio.tests.test_preprod_fast import _bible
    bible = pp.build_story_bible(_bible(), "x.srt")
    beat = {"beat_id": "B001", "shot_id": "S001", "characters_present": ["CHAR_ANDRE"], "speaker": None,
            "location": "LOC_RING", "framing": "Insert", "action_summary": RED_TEXT,
            "opening_state": "Andre stands in the ring."}
    on = dict(bible, world_rules={**(bible.get("world_rules") or {}), rv.MODEL_FIRST_FLAG: True})
    assert rv._patch_red(beat, {"action_summary": RED_TEXT}, on)
    assert rv._patch_red(beat, {"dialogue": "x"}, on) == []          # no restage field written
    off = dict(bible, world_rules={**(bible.get("world_rules") or {}), rv.MODEL_FIRST_FLAG: False})
    assert rv._patch_red(beat, {"action_summary": RED_TEXT}, off) == []


def test_log_answer_records_attempt_verdict_and_wall(tmp_path):
    task, ans = tmp_path / "task.md", tmp_path / "director_patch_r01.json"
    task.write_text("t", encoding="utf-8")
    ans.write_text("{}", encoding="utf-8")
    os.utime(task, (1000.0, 1000.0))
    os.utime(ans, (1754.5, 1754.5))
    st = {"round": 0}
    pd._log_answer(st, "director", task, ans, ["e1", "e2"])
    os.utime(ans, (1900.0, 1900.0))                        # the next answer file
    pd._log_answer(st, "director", task, ans, [])
    r1, r2 = st["answers"]
    assert (r1["round"], r1["attempt"], r1["verdict"], r1["errors"], r1["wall_s"]) == (1, 1, "rejected", 2, 754.5)
    assert (r2["attempt"], r2["verdict"], r2["wall_s"]) == (2, "accepted", 900.0)


def test_log_answer_lens_uses_times_taken_before_the_gate_and_skips_rejudged(tmp_path):
    """The review gate appends its feedback to a rejected lens task (new mtime): the wall comes from the times taken
    before the gate ran, and a kept answer judged again on the next pass is not logged twice."""
    task, ans = tmp_path / "review_continuity_CH01.md", tmp_path / "review_continuity_CH01.json"
    task.write_text("t", encoding="utf-8")
    ans.write_text("{}", encoding="utf-8")
    os.utime(task, (1000.0, 1000.0))
    os.utime(ans, (1060.0, 1060.0))
    times = pd._mtimes(task, ans)
    os.utime(task, (1100.0, 1100.0))                       # the gate rewrote the task after the answer
    st = {"round": 0}
    pd._log_answer(st, "lens", task, ans, ["patch rejected"], times)
    pd._log_answer(st, "lens", task, ans, ["patch rejected"], times)   # same file judged again
    assert [(r["round"], r["attempt"], r["verdict"], r["wall_s"]) for r in st["answers"]] == [(0, 1, "rejected", 60.0)]


def test_director_task_lists_s1_findings_and_counts_s2(tmp_path, monkeypatch):
    """WP P round 2 (speed, opt-in): S2 advisories leave the director task as a per-class count."""
    P, _, _ = _finished(tmp_path)
    monkeypatch.setattr(pd, "TASK_S2_DETAIL", False)   # opt-in: S2 carries director continuity work
    fs = [{"key": "code|RED_SHOT_OPEN|B001|-", "s": "S1", "severity": "HARD", "class": "RED_SHOT_OPEN",
           "beat_id": "B001", "finding": "s1 finding text"},
          {"key": "code|AXIS_TEXT_CONFLICT|B002|-", "s": "S2", "severity": "WARN", "class": "AXIS_TEXT_CONFLICT",
           "beat_id": "B002", "finding": "s2 finding text"},
          {"key": "code|AXIS_TEXT_CONFLICT|B003|-", "s": "S2", "severity": "WARN", "class": "AXIS_TEXT_CONFLICT",
           "beat_id": "B003", "finding": "s2 finding text"}]
    t = pd.write_director_task(P, 1, fs).read_text(encoding="utf-8")
    assert "## Open findings (1)" in t and "s1 finding text" in t and "s2 finding text" not in t
    assert "Advisory S2 findings not listed (2; they do not block): AXIS_TEXT_CONFLICT x2" in t
    monkeypatch.setattr(pd, "TASK_S2_DETAIL", True)
    t = pd.write_director_task(P, 1, fs).read_text(encoding="utf-8")
    assert "## Open findings (3)" in t and "Advisory S2" not in t


def test_lens_reject_cap_counts_per_round():
    """Lens answer names repeat every review round: two rejections in r00 and two in r01 are 2 + 2, not 4 (the
    film-wide count reached MAX_REJECTS in arm b2 after one director round)."""
    assert pd._lens_reject_key({"round": 0}, "review_continuity_CH01.json") == "r00/review_continuity_CH01.json"
    assert pd._lens_reject_key({"round": 1}, "review_continuity_CH01.json") != \
        pd._lens_reject_key({"round": 0}, "review_continuity_CH01.json")


# ------------------------------------------------------------------ round 3: presence / must_show gates, no dry runs
_HIDDEN = {"source": "code", "class": "PRESENCE_CUT_HIDDEN", "s": "S1", "beat_id": "B2", "key": "code|PCH|B2|S2",
           "finding": "CHAR_B is off-frame here but stands in frame with CHAR_A in a shot within 2 cuts: restage"}


@pytest.mark.parametrize("fields,ok", [
    ({"framing": "Medium Shot"}, False),                                          # b2 B032: framing-only answer
    ({"framing": "Medium Two-Shot", "characters_present": ["CHAR_A", "CHAR_B"]}, True),
    ({"framing": "Wide Shot"}, True)])
def test_presence_gate_rejects_a_single_that_still_hides_the_partner(fields, ok):
    after = [{"beat_id": "B2", "framing": "Close-up", "characters_present": ["CHAR_A"], **fields}]
    errs = pd.presence_gate(after, [_HIDDEN])
    assert (errs == []) is ok
    if not ok:
        assert "CHAR_B" in errs[0] and "two-shot" in errs[0]
    assert pd.presence_gate(after, [{**_HIDDEN, "s": "S2"}]) == []


def _ms_case():
    bible = {"must_show": [{"what": "scarred hand tightening on the mug"}]}
    before = [{"beat_id": "B1", "action_summary": "Andre's scarred hand tightens on the mug, knuckles pale."},
              {"beat_id": "B2", "action_summary": "Deborah looks away."}]
    f = {"source": "generability", "class": "SMALL_PROP_HANDS", "s": "S1", "beat_id": "B1", "patch": None,
         "key": "generability|SMALL_PROP_HANDS|B1|-", "finding": "fine hand motion on a small prop"}
    return bible, before, f


def test_must_show_gate_makes_the_director_rewrite_a_lens_owned_beat():
    bible, before, f = _ms_case()
    camera_only = [{**before[0], "framing": "Close-up"}, before[1]]
    errs = pd.must_show_gate(before, camera_only, bible, [f])
    assert len(errs) == 1 and f["key"] in errs[0]
    rewritten = [{**before[0], "action_summary": "Andre sits still, the scarred hand already tight on the mug."},
                 before[1]]
    assert pd.must_show_gate(before, rewritten, bible, [f]) == []
    # a lens patch, an S2, or a beat without a must_show item is not the director's
    assert pd.must_show_gate(before, camera_only, bible, [{**f, "patch": {"framing": "Wide Shot"}}]) == []
    assert pd.must_show_gate(before, camera_only, bible, [{**f, "s": "S2"}]) == []
    assert pd.must_show_gate(before, camera_only, bible, [{**f, "beat_id": "B2"}]) == []


def test_director_task_routes_lens_owned_findings_and_forbids_dry_runs(tmp_path, monkeypatch):
    P, _, _ = _finished(tmp_path)
    beats = _load(P, "beats.json")
    bid = beats[0]["beat_id"]
    f = {"source": "generability", "class": "SMALL_PROP_HANDS", "s": "S1", "severity": "WARN", "beat_id": bid,
         "patch": None, "key": f"generability|SMALL_PROP_HANDS|{bid}|-", "finding": "fine hand motion"}
    monkeypatch.setattr(pd, "_lens_owned", lambda findings, b, bible: [f])
    text = pd.write_director_task(P, 1, [f], max_rounds=1).read_text(encoding="utf-8")
    assert "## Lens left these to you (1)" in text and f["key"] in text
    assert "Do not run, copy or dry-run the pipeline" in text
    lines = pd.wait_lines({"stage": "director r01", "tasks": [{"task": "t.md", "answer": "a.json"}]})
    assert any(pd.ANSWER_AGENT in x and "Read + Write only" in x for x in lines)
    assert any("do not run, copy or dry-run the pipeline" in x for x in lines)
    agent = Path(__file__).resolve().parents[3] / ".claude" / "agents" / f"{pd.ANSWER_AGENT}.md"
    assert "tools: Read, Write" in agent.read_text(encoding="utf-8")


# ------------------------------------------------------------------ round 3: Codex astra review fixes
def test_presence_and_must_show_gates_follow_split_and_merge_beats():
    """Codex r3 H1: a split or merge renamed the beat and both gates skipped it (the S1 came back next review)."""
    split = [{"beat_id": "B2__mf_split1", "mf_split_from": "B2", "framing": "Close-up", "characters_present": ["CHAR_A"]},
             {"beat_id": "B2__mf_split2", "mf_split_from": "B2", "framing": "Wide Shot", "characters_present": ["CHAR_A"]}]
    before = [{"beat_id": "B2", "framing": "Close-up", "characters_present": ["CHAR_A"]}]
    errs = pd.presence_gate(split, [_HIDDEN], before)
    assert len(errs) == 1 and errs[0].startswith("B2__mf_split1: PRESENCE_CUT_HIDDEN stays open")
    bible, before, f = _ms_case()
    merged = [{"beat_id": "B1__mf_merge", "mf_merged_from": ["B1", "B2"], "framing": "Close-up",
               "action_summary": before[0]["action_summary"]}]
    errs = pd.must_show_gate(before, merged, bible, [f])
    assert len(errs) == 1 and errs[0].startswith("B1__mf_merge:")
    rewritten = [{**merged[0], "action_summary": "Andre sits still, the scarred hand already tight on the mug."}]
    assert pd.must_show_gate(before, rewritten, bible, [f]) == []


def _fake_checks(monkeypatch, rule):
    monkeypatch.setattr(pd.R, "code_checks", lambda beats, bible, _x: [
        {"severity": "HARD", "class": c, "beat_id": b, "finding": t} for c, b, t in rule(beats)])


def test_hard_gate_sees_a_neighbour_and_a_film_wide_hard(monkeypatch):
    """Codex r3 H2: LOCATION_JUMP lands on the beat after the edited one and MUST_SHOW_UNSHOWN has no beat."""
    def rule(beats):
        out = [("LOCATION_JUMP", "B2", "jump") for b in beats if b["beat_id"] == "B1" and b.get("location") == "LOC_X"]
        if not any("mug" in str(b.get("action_summary")) for b in beats):
            out.append(("MUST_SHOW_UNSHOWN", None, "must_show 'mug' 0% covered"))
        return out
    _fake_checks(monkeypatch, rule)
    before = [{"beat_id": "B1", "action_summary": "hand on the mug"}, {"beat_id": "B2"}]
    after = [{"beat_id": "B1", "location": "LOC_X", "action_summary": "hand"}, {"beat_id": "B2"}]
    errs = pd.hard_gate({}, before, {}, after)
    assert any(e.startswith("B2: this patch adds HARD LOCATION_JUMP") for e in errs)
    assert any("film-wide HARD MUST_SHOW_UNSHOWN" in e for e in errs)
    # a film-wide HARD the film already had (numbers differ) is not this patch's
    assert pd.hard_gate({}, after, {}, [dict(after[0], framing="Wide"), after[1]]) == []


def test_hard_gate_one_merge_does_not_mask_another(monkeypatch):
    """Codex r3 H3: `gone` was the union over every removed beat, so B1's HARD excused a new one on B3's merge."""
    _fake_checks(monkeypatch, lambda beats: [("UNLISTED", b["beat_id"], "x") for b in beats if b.get("bad")])
    before = [{"beat_id": "B1", "bad": 1}, {"beat_id": "B2"}, {"beat_id": "B3"}, {"beat_id": "B4"}]
    after = [{"beat_id": "B1__mf_merge", "mf_merged_from": ["B1", "B2"], "bad": 1},
             {"beat_id": "B3__mf_merge", "mf_merged_from": ["B3", "B4"], "bad": 1}]
    errs = pd.hard_gate({}, before, {}, after)
    assert [e.split(":")[0] for e in errs] == ["B3__mf_merge"]


def test_carrier_gate_keeps_a_caption_only_fact():
    """Codex r3 H4: a caption put a condensed source fact on screen that no narration holds; dropping it passed."""
    before = [{"beat_id": "B001", "narration": "", "characters_present": [], "scene_card_overlay": FULL_CAP}]
    after = [{"beat_id": "B001", "narration": "", "characters_present": []}]
    errs = pd.carrier_gate(before, after, {"characters": []})
    assert len(errs) == 1 and "its caption carried before" in errs[0] and "'$24,800'" in errs[0]
    moved = [dict(after[0]), {"beat_id": "B002", "narration": "", "characters_present": [],
                              "scene_card_overlay": FULL_CAP}]
    assert pd.carrier_gate(before, moved, {"characters": []}) == []


def test_failed_set_leaves_no_half_applied_fields(tmp_path):
    """Codex r3 M8: a set whose second field failed kept the first, and the gates judged a beat the answer never
    produced (must_show_gate passed on a rewritten action_summary from a rejected op)."""
    P, segs, _ = _finished(tmp_path)
    beats, bible, b = _plain_beat(P)
    part: dict = {}
    _, _, _, errs = pd.apply_ops(bible, beats, [{"op": "set", "beat_id": b["beat_id"], "fields": {
        "action_summary": "Something new happens.", "framing": "Bogus Shot"}}], segs, partial=part)
    assert any("Bogus Shot" in e for e in errs)
    got = next(x for x in part["beats"] if x["beat_id"] == b["beat_id"])
    assert got["action_summary"] == b["action_summary"]


def test_log_answer_updates_the_verdict_of_a_rejudged_answer(tmp_path):
    """Codex r3 M7: a kept lens answer judged again after a sibling's patch kept its stale 'accepted'."""
    task, ans = tmp_path / "review_continuity_CH01.md", tmp_path / "review_continuity_CH01.json"
    task.write_text("t", encoding="utf-8")
    ans.write_text("{}", encoding="utf-8")
    times = pd._mtimes(task, ans)
    st = {"round": 0}
    pd._log_answer(st, "lens", task, ans, [], times)
    pd._log_answer(st, "lens", task, ans, ["patch rejected"], times)
    assert [(r["attempt"], r["verdict"], r["errors"]) for r in st["answers"]] == [(1, "rejected", 1)]


def test_a_noop_lens_patch_of_this_review_protects_nothing(tmp_path, monkeypatch):
    """Codex r3 M5: a lens patch equal to the beat wrote nothing, yet it locked the beat against the RED restage."""
    from muse_studio.core import preprod_review as rv
    from muse_studio.tests import test_review_s1_v1 as s1
    P = s1._project(tmp_path)
    s1._rules(P, **{pd.FLAG: True})
    beats = s1._load(P, "beats.json")
    a, b = beats[0]["beat_id"], beats[1]["beat_id"]
    s1._answer(P, s1._row(P, patch={"action_summary": beats[0]["action_summary"]}, beat=0),
               s1._row(P, patch={"action_summary": "Andre sits in noon light."}, beat=1, text="noon follows night"))
    rate, seen = rv.P.rate_manifest, []

    def red(manifest, bible):
        ratings = rate(manifest, bible)
        next(iter(ratings.values()))["level"] = "RED"
        return ratings

    monkeypatch.setattr(rv.P, "rate_manifest", red)
    monkeypatch.setattr(rv.P, "restage_red", lambda beats, *_a, **kw: seen.append(set(kw.get("patched") or ())) or [])
    rv.review_gate(P)
    assert seen and b in seen[0] and a not in seen[0]


def test_rejected_lens_copy_never_overwrites_an_earlier_round(tmp_path):
    """Codex r3 M6: the per-round reject count restarts at 1, so r01's first reject replaced r00's .rejected1.json."""
    ans = tmp_path / "review_continuity_CH01.json"
    assert pd._rejected_path(ans, 1).name == "review_continuity_CH01.rejected1.json"
    (tmp_path / "review_continuity_CH01.rejected1.json").write_text("r00", encoding="utf-8")
    assert pd._rejected_path(ans, 1).name == "review_continuity_CH01.rejected2.json"


def test_lens_reject_count_stops_at_the_cap_on_resume():
    """Codex r3 M6: over the cap the answer stays in place, so each resume re-judged it and grew the count."""
    st = {"rejects": {}}
    counts = [pd._bump_reject(st, "r01/review_continuity_CH01.json") for _ in range(pd.MAX_REJECTS + 4)]
    assert counts[:pd.MAX_REJECTS + 1] == list(range(1, pd.MAX_REJECTS + 2))
    assert counts[pd.MAX_REJECTS + 1:] == [pd.MAX_REJECTS + 1] * 3
    assert st["rejects"]["r01/review_continuity_CH01.json"] == pd.MAX_REJECTS + 1


# ------------------------------------------------------------------ round 4: no new S1, every error back, enum spec
def _presence_case(tmp_path):
    """Round 3 B014/S014: the director turned the NEXT beat (B015) into a two-shot, so the unchanged single B014 kept
    its partner off-frame next to a shot showing both - a new PRESENCE_CUT_HIDDEN only the compiled shots show.
    Here: every beat a one-person Medium Close-up (no presence finding), then B004 becomes a two-shot."""
    P, _, _ = _finished(tmp_path)
    beats, bible = _load(P, "beats.json"), _load(P, "story_bible.json")
    names = {c["id"]: c["name"] for c in bible["characters"]}

    def single(i, b):
        who = "CHAR_ANDRE" if i % 2 else "CHAR_BRYCE"
        first = names[who].split()[0]
        return dict(b, framing="Medium Close-up", characters_present=[who], addressee=None, blocking=None,
                    speaker=names[who] if b.get("speaker") else None,
                    opening_state=f"{first} stands still, eyes steady.", action_summary=f"{first} breathes slowly.")
    before = [single(i, b) for i, b in enumerate(beats)]
    after = [dict(b) for b in before]
    after[3] = dict(after[3], framing="Medium Two-Shot", characters_present=["CHAR_ANDRE", "CHAR_BRYCE"],
                    opening_state="Andre and Bryce stand side by side.")
    return P, bible, before, after


def test_hard_gate_rejects_a_new_presence_finding_on_an_unchanged_neighbour(tmp_path):
    P, bible, before, after = _presence_case(tmp_path)
    assert pd.R.shot_code_findings(bible, before) == ([], None)
    errs = pd.hard_gate(bible, before, bible, after)
    hit = sorted(e.split(":")[0] for e in errs if "PRESENCE_CUT_HIDDEN" in e)
    assert hit == ["B005", "B006"]   # neither beat was edited: the two-shot on B004 made them pop
    assert all("Restage as a two-shot" in e for e in errs if "PRESENCE_CUT_HIDDEN" in e)
    assert pd.hard_gate(bible, before, bible, before) == []   # a clean answer passes
    # a finding the film already had on that beat is not this patch's
    assert not [e for e in pd.hard_gate(bible, after, bible, after) if "PRESENCE" in e]


def test_hard_gate_without_shot_checks_misses_it(tmp_path, monkeypatch):
    """The round-3 gate (beat checks only) accepted this answer: the test above fails without shot_code_findings."""
    P, bible, before, after = _presence_case(tmp_path)
    monkeypatch.setattr(pd.R, "shot_code_findings", lambda *a, **k: ([], None))
    assert not [e for e in pd.hard_gate(bible, before, bible, after) if "PRESENCE" in e]


def test_hard_gate_rejects_a_patch_whose_beats_no_longer_compile(monkeypatch):
    calls = iter([([], None), ([], "ValueError: no shots")])
    monkeypatch.setattr(pd.R, "shot_code_findings", lambda *a, **k: next(calls))
    monkeypatch.setattr(pd.R, "code_checks", lambda *a, **k: [])
    errs = pd.hard_gate({}, [{"beat_id": "B1"}], {}, [{"beat_id": "B1"}])
    assert errs and "no longer compile" in errs[0]


def test_lens_patch_gate_rejects_a_new_presence_finding(tmp_path):
    P, bible, before, after = _presence_case(tmp_path)
    idx = {b["beat_id"]: i for i, b in enumerate(before)}
    patch = {"framing": "Medium Two-Shot", "characters_present": ["CHAR_ANDRE", "CHAR_BRYCE"],
             "opening_state": "Andre and Bryce stand side by side."}
    data = {"findings": [{"beat_id": "B004", "class": "X", "severity": "WARN", "finding": "x", "patch": patch}]}
    work: dict = {}
    errs = pd.R._patch_rejections(data, "continuity", before, idx, work, bible, set(), pd.R.LENSES, None)
    assert len(errs) == 1 and "PRESENCE_CUT_HIDDEN on B005" in errs[0] and "PRESENCE_CUT_HIDDEN on B006" in errs[0]
    assert work == {}   # the rejected patch is not part of the film the next patch is judged on
    clean = {"findings": [{"beat_id": "B004", "class": "X", "severity": "WARN", "finding": "x",
                           "patch": {"camera_angle": "eye level"}}]}
    assert pd.R._patch_rejections(clean, "continuity", before, idx, work, bible, set(), pd.R.LENSES, None) == []
    assert "B004" in work


def test_director_rejection_lists_every_error_in_the_task_and_on_the_wait_line(tmp_path):
    P, _, _ = _finished(tmp_path)
    errs = [f"ops[{i}] (scene_blocking): marks must map character ids to {{side: left|right}}" for i in range(55)]
    kept = pd.director_answer(P, 1).with_suffix(".rejected1.json")
    text = pd.write_director_task(P, 1, [], rejected=errs, max_rounds=1, prev_answer=kept).read_text(encoding="utf-8")
    assert "REJECTED (55 errors, all listed)" in text and all(f"- {e}" in text for e in errs)   # no cap at 40
    assert str(kept) in text
    lines = pd.wait_lines({"stage": "director r01 (rejected: 55 errors)", "tasks": [
        {"task": "t.md", "answer": "a.json", "rejected": errs, "previous": str(kept)}]})
    assert sum(1 for x in lines if x.strip().startswith("rejected: ")) == 55
    assert any(str(kept) in x for x in lines)


def test_director_task_spells_out_the_enums_and_patch_only(tmp_path):
    P, _, _ = _finished(tmp_path)
    bible = _load(P, "story_bible.json")
    bible["world_rules"]["craft_s2_v1"] = True
    (P / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    text = pd.write_director_task(P, 1, [], max_rounds=1).read_text(encoding="utf-8")
    assert '"side": "left" | "right"' in text and '"depth": "front" | "mid" | "back"' in text
    assert '"mode": "walk" | "vehicle"' in text and "physical size" in text
    assert "## Patch only" in text and "lists only the fields it changes" in text
    # the spec is the validators' own: a mark it lists passes, a centre mark (round 3 b3 ops[101]) fails
    assert pd._blocking._norm_mark({"side": "right", "depth": "mid"}) and not pd._blocking._norm_mark({"side": "center"})


def test_lens_rejection_goes_back_whole(tmp_path):
    """Round 3 kept six errors of a lens answer and wrote only the patch rejections into the task."""
    task = tmp_path / "task.md"
    task.write_text("# lens task\n", encoding="utf-8")
    errs = [f"findings[{i}]: severity must be HARD or WARN" for i in range(9)]
    pd.R._task_feedback(str(task), errs)
    text = task.read_text(encoding="utf-8")
    assert all(f"- {e}" in text for e in errs) and pd.R._FEEDBACK_MARK in text


# ------------------------------------------------------------------ round 4 Codex (astra) findings
def _lens(beat, patch, cls="X"):
    return {"beat_id": beat, "class": cls, "severity": "WARN", "finding": "x", "patch": patch}


def _run_lens(beats, bible, findings, work=None):
    idx = {b["beat_id"]: i for i, b in enumerate(beats)}
    return pd.R._patch_rejections({"findings": findings}, "continuity", beats, idx, {} if work is None else work,
                                  bible, set(), pd.R.LENSES, None)


def test_c1_lens_gate_rejects_a_patch_whose_beats_no_longer_compile(tmp_path, monkeypatch):
    P, bible, before, _ = _presence_case(tmp_path)
    monkeypatch.setattr(pd.R, "shot_code_findings", lambda bible, beats, *a: (
        ([], "ReferenceFileNameError: anchor") if any(b.get("camera_angle") == "low" for b in beats) else ([], None)))
    errs = _run_lens(before, bible, [_lens("B004", {"camera_angle": "low"})])
    assert len(errs) == 1 and "no longer compile" in errs[0] and "ReferenceFileNameError" in errs[0]


def test_c2_staging_shot_ids_map_to_their_beat(tmp_path):
    assert pd.R._source_id("B002__st_2f9661cebafb") == "B002" and pd.R._source_id("B1__dp_arrival1") == "B1"
    P, bible, before, after = _presence_case(tmp_path)
    for beats in (before, after):   # an unchanged film never adds anything, reaction cutaways on or off
        assert pd.hard_gate(bible, beats, bible, beats, cinematic_cutaways=True) == []
        assert not [k for k in pd.R.shot_keys(pd.R.shot_code_findings(bible, beats, "native_drama", True)[0])
                    if "__" in k[0]]


def test_c3_lens_gate_sees_a_finding_far_from_the_patched_beat(tmp_path, monkeypatch):
    """A prop dropped at B001 makes a mention at B007 HARD: the gate checks the whole film, not B(j-1)..B(j+1)."""
    P, bible, before, _ = _presence_case(tmp_path)
    monkeypatch.setattr(pd.R, "shot_code_findings", lambda *a, **k: ([], None))
    real = pd.R.code_checks

    def checks(beats, bible, m, *a):
        out = real(beats, bible, m, *a)
        if any(b["beat_id"] == "B001" and b.get("action_summary") == "Bryce drops the towel." for b in beats):
            out.append({"class": "PROP_AFTER_REMOVAL", "severity": "HARD", "beat_id": "B007", "finding": "towel"})
        return out
    monkeypatch.setattr(pd.R, "code_checks", checks)
    errs = _run_lens(before, bible, [_lens("B001", {"action_summary": "Bryce drops the towel."})])
    assert len(errs) == 1 and "PROP_AFTER_REMOVAL on B007" in errs[0]


def _hidden(bid, who):
    return {"class": "PRESENCE_CUT_HIDDEN", "severity": "HARD", "beat_id": bid,
            "finding": f"{', '.join(who)} is off-frame here but stands in frame with X in a shot within 2 cuts"}


def test_c4_a_new_person_hidden_on_a_beat_that_already_hid_one_is_new(tmp_path, monkeypatch):
    P, bible, before, _ = _presence_case(tmp_path)
    monkeypatch.setattr(pd.R, "shot_code_findings", lambda bible, beats, *a: (
        [_hidden("B004", ["CHAR_BRYCE", "CHAR_ROSA"] if any(b.get("camera_angle") == "wide" for b in beats)
                 else ["CHAR_BRYCE"])], None))
    after = [dict(b, camera_angle="wide") if b["beat_id"] == "B003" else b for b in before]
    errs = pd.hard_gate(bible, before, bible, after)
    assert len(errs) == 1 and errs[0].startswith("B004: this patch adds HARD PRESENCE_CUT_HIDDEN")
    assert pd.hard_gate(bible, before, bible, before) == []   # the same person hidden as before is not new
    errs = _run_lens(before, bible, [_lens("B003", {"camera_angle": "wide"})])
    assert len(errs) == 1 and "PRESENCE_CUT_HIDDEN on B004" in errs[0]


def test_c5_a_rejected_answer_leaves_no_patch_for_the_next_answer(tmp_path, monkeypatch):
    P, bible, before, _ = _presence_case(tmp_path)
    (P / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    monkeypatch.setattr(pd.R, "shot_code_findings", lambda *a, **k: ([], None))
    real = pd.R.code_checks

    def checks(beats, bible, m, *a):
        by = {b["beat_id"]: b for b in beats}
        out = real(beats, bible, m, *a)
        if by["B003"].get("camera_angle") == "bad":
            out.append({"class": "BAD", "severity": "HARD", "beat_id": "B003", "finding": "bad"})
        if by["B002"].get("camera_angle") == "high" and by["B006"].get("camera_angle") == "low":
            out.append({"class": "DEP", "severity": "HARD", "beat_id": "B006", "finding": "needs B002"})
        return out
    monkeypatch.setattr(pd.R, "code_checks", checks)
    ch = before[0]["chapter_id"]
    rd = pd.R.review_dir(P)
    rd.mkdir(parents=True, exist_ok=True)
    tasks = []
    for name, findings in (("a", [_lens("B002", {"camera_angle": "high"}), _lens("B003", {"camera_angle": "bad"})]),
                           ("b", [_lens("B006", {"camera_angle": "low"})])):
        ans = rd / f"review_{name}.json"
        ans.write_text(json.dumps({"lens": "continuity", "chapter_id": ch, "findings": findings}), encoding="utf-8")
        tasks.append({"lens": "continuity", "chapter_id": ch, "answer": str(ans)})
    (rd / "review_state.json").write_text(json.dumps({"lens_tasks": tasks}), encoding="utf-8")
    val = pd.R.validate_review_answers(P, before, bible)
    assert sorted(val["rejected"]) == ["review_a.json"] and len(val["ok"]) == 1   # B is judged without A's B002


def test_c6_one_patch_lists_its_beat_and_shot_findings_whole(tmp_path, monkeypatch):
    P, bible, before, after = _presence_case(tmp_path)
    real = pd.R.code_checks

    def checks(beats, bible, m, *a):
        out = real(beats, bible, m, *a)
        if any(b["beat_id"] == "B004" and b.get("framing") == "Medium Two-Shot" for b in beats):
            out.append({"class": "OPENING_STATE_UNLISTED_CHAR", "severity": "HARD", "beat_id": "B004",
                        "finding": "Rosa"})
        return out
    monkeypatch.setattr(pd.R, "code_checks", checks)
    patch = {"framing": "Medium Two-Shot", "characters_present": ["CHAR_ANDRE", "CHAR_BRYCE"],
             "opening_state": "Andre and Bryce stand side by side."}
    errs = _run_lens(before, bible, [_lens("B004", patch)])
    assert len(errs) == 1
    for part in ("OPENING_STATE_UNLISTED_CHAR on B004", "PRESENCE_CUT_HIDDEN on B005", "PRESENCE_CUT_HIDDEN on B006",
                 "(mark the neighbour on the subject's depth band)"):   # the finding is never cut mid-sentence
        assert part in errs[0]


def test_c7_code_only_judges_lens_answers_with_the_run_options(tmp_path, monkeypatch):
    seen = {}

    def val(project_dir, beats, bible, audio_mode="native_drama", cinematic_cutaways=False):
        seen.update(audio_mode=audio_mode, cinematic_cutaways=cinematic_cutaways)
        return {"ok": [], "missing": [], "rejected": {}}
    monkeypatch.setattr(pd.R, "validate_review_answers", val)
    rd = pd.R.review_dir(tmp_path)
    rd.mkdir(parents=True)
    (rd / "review_state.json").write_text("{}", encoding="utf-8")
    pd.R._s1_rows_on_disk(tmp_path, [], {}, {}, "silent", True)
    assert seen == {"audio_mode": "silent", "cinematic_cutaways": True}


def test_c8_every_listed_size_example_passes_the_validator():
    line = [x for x in pd.enum_lines({"world_rules": {"craft_s2_v1": True}}) if "physical size" in x][0]
    examples = [x.strip(" .") for x in line.split("e.g.", 1)[1].split(",")]
    assert len(examples) >= 4 and all(pd.R._SIZE_WORDS.search(x) for x in examples)



# ------------------------------------------------------------------ round 4b: lens-only verify pass after the cap
def _verify_case(tmp_path, monkeypatch, other_hard=True):
    """B001 got a lens patch in review r01 and B003 was restaged; B001 carries an S1 story_flow row and a
    generability WARN, B006 (not re-reviewed) an optional continuity HARD."""
    from muse_studio.core import preprod_review as rv
    monkeypatch.setattr(rv, "s1_enabled", lambda bible: True)
    P, _, _ = _finished(tmp_path)
    pd.lens_patch_path(P, 1).write_text(json.dumps({"round": 1, "ops": [
        {"op": "set", "beat_id": "B001", "fields": {"opening_state": "The yard is empty."}, "why": "frame out"}]}),
        encoding="utf-8")
    s1 = {**rv._lens_row("story_flow", {"beat_id": "B001", "severity": "HARD", "class": "OPENING_STATE_MISMATCH",
                                        "finding": "opening state contradicts the action"}), "lens_severity": "WARN"}
    gen = {**rv._lens_row("generability", {"beat_id": "B001", "severity": "WARN", "class": "FAST_MOTION",
                                           "finding": "two actions in one shot"}), "status": "noted"}
    rows = [s1, gen]
    if other_hard:
        rows.append(rv._lens_row("continuity", {"beat_id": "B006", "severity": "HARD", "class": "TIME_OF_DAY_JUMP",
                                                "finding": "night inside a day scene"}))
    report = {"findings": rows, "restaged": [{"beat_id": "B003", "shot_id": "S003"}], "keyframes_blocked": True}
    (P / rv.REPORT_FILE).write_text(json.dumps(report), encoding="utf-8")
    rv.verify_prepare(P, 1)   # the tasks exist before any answer (an answer older than its task is set aside)
    return P, rv, report


def _answer(P, rv, lens, closed=(), findings=(), rnd=1, path=None):
    """Write the answer to the path the current verify task names (it carries the view digest)."""
    if path is None:
        path = next(t["answer"] for t in rv.verify_prepare(P, 1)["tasks"] if t["lens"] == lens)
    Path(path).write_text(json.dumps(
        {"lens": lens, "round": rnd, "closed": list(closed), "findings": list(findings)}), encoding="utf-8")
    return path


def _row(P, rv, cls):
    return next(f for f in _load(P, rv.REPORT_FILE)["findings"] if f["class"] == cls)


S1_KEY = "story_flow|OPENING_STATE_MISMATCH|B001|-"


def test_verify_lists_open_rows_of_patched_beats_one_task_per_lens(tmp_path, monkeypatch):
    P, rv, _ = _verify_case(tmp_path, monkeypatch)
    st = rv.verify_prepare(P, 1)
    assert st["beats"] == ["B001", "B003"]
    assert [t["lens"] for t in st["tasks"]] == list(rv.LENSES)
    keys = {t["lens"]: t["keys"] for t in st["tasks"]}
    assert keys == {"story_flow": [S1_KEY], "generability": ["generability|FAST_MOTION|B001|-"],
                    "continuity": []}   # B006 was not re-reviewed: its row is not listed
    view = rv._verify_paths(P, 1)["view"].read_text(encoding="utf-8")
    assert "B001 VERIFY" in view and "B002 (context)" in view and "B004 (context)" in view
    assert "applied after the lenses saw it (frame out)" in view and "B006 (context)" not in view
    task = Path(st["tasks"][1]["task"]).read_text(encoding="utf-8")
    assert S1_KEY in task and "\"patch\"" not in task
    assert "review_story_flow_" not in task and "Answer file (write only this)" in task
    assert rv.verify_prepare(P, 1) == st   # nothing changed: same tasks, nothing rewritten


def test_verify_close_fixes_the_row_and_unblocks_keyframes(tmp_path, monkeypatch):
    P, rv, report = _verify_case(tmp_path, monkeypatch, other_hard=False)
    assert rv.verify_gate(P, 1)[0] == rv.EXIT_REVIEW_WAITING
    _answer(P, rv, "story_flow", closed=[{"key": S1_KEY, "reason": "the opening state now shows the empty yard"}])
    _answer(P, rv, "continuity")
    _answer(P, rv, "generability")
    code, info = rv.verify_gate(P, 1)
    assert code == 0 and info["verify"]["closed"] == 1 and info["verify"]["kept_open"] == 1
    row = _row(P, rv, "OPENING_STATE_MISMATCH")
    assert row["status"] == "fixed" and row["note"].startswith("closed by the verify pass r01")
    assert _row(P, rv, "FAST_MOTION")["status"] == "noted"   # not closed: stays as it was
    assert rv.keyframes_block(P) == ""
    n = len(_load(P, rv.REPORT_FILE)["findings"])
    assert rv.verify_gate(P, 1)[1]["verify"]["closed"] == 1 and len(_load(P, rv.REPORT_FILE)["findings"]) == n
    # the review report rebuilt without the closure: the same answers close it again, no new task
    (P / rv.REPORT_FILE).write_text(json.dumps(report), encoding="utf-8")
    assert rv.verify_gate(P, 1)[0] == 0 and _row(P, rv, "OPENING_STATE_MISMATCH")["status"] == "fixed"


def test_verify_keeps_another_hard_blocking(tmp_path, monkeypatch):
    P, rv, _ = _verify_case(tmp_path, monkeypatch)
    _answer(P, rv, "story_flow", closed=[{"key": S1_KEY, "reason": "fixed"}])
    _answer(P, rv, "continuity")
    _answer(P, rv, "generability")
    assert rv.verify_gate(P, 1)[0] == 0
    assert _row(P, rv, "TIME_OF_DAY_JUMP")["status"] == "open" and rv.keyframes_block(P)


def test_verify_rejects_every_error_then_skips_the_lens(tmp_path, monkeypatch):
    P, rv, _ = _verify_case(tmp_path, monkeypatch)
    bad = dict(closed=[{"key": "story_flow|NOPE|B001|-", "reason": "x"}],
               findings=[{"beat_id": "B006", "severity": "WARN", "class": "X_Y", "finding": "outside"},
                         {"beat_id": "B001", "severity": "WARN", "class": "X_Z", "finding": "f", "patch": {"gaze": "x"}}])
    _answer(P, rv, "story_flow", **bad)
    _answer(P, rv, "continuity")
    _answer(P, rv, "generability")
    code, info = rv.verify_gate(P, 1)
    assert code == rv.EXIT_REVIEW_REJECTED and len(info["tasks"]) == 1
    errs = info["tasks"][0]["rejected"]
    assert len(errs) == 3 and any("NOPE" in e for e in errs) and any("B006" in e for e in errs)
    assert any("no patch" in e for e in errs)
    assert Path(info["tasks"][0]["previous"]).is_file()
    assert "Previous answer REJECTED" in Path(info["tasks"][0]["task"]).read_text(encoding="utf-8")
    _answer(P, rv, "story_flow", **bad)
    code, info = rv.verify_gate(P, 1)
    assert code == 0 and info["verify"]["skipped"] == ["story_flow"]
    assert _row(P, rv, "OPENING_STATE_MISMATCH")["status"] == "open"   # a skipped lens closes nothing


def test_verify_new_s1_warn_on_a_patched_beat_blocks(tmp_path, monkeypatch):
    P, rv, _ = _verify_case(tmp_path, monkeypatch, other_hard=False)
    _answer(P, rv, "story_flow", closed=[{"key": S1_KEY, "reason": "fixed"}])
    _answer(P, rv, "continuity", findings=[{"beat_id": "B003", "severity": "WARN", "class": "PROP_STATE_JUMP",
                                            "finding": "the bag is open, then shut"}])
    _answer(P, rv, "generability")
    code, info = rv.verify_gate(P, 1)
    assert code == 0 and info["verify"]["new"] == 1
    row = _row(P, rv, "PROP_STATE_JUMP")
    assert (row["severity"], row["lens_severity"], row["status"]) == ("HARD", "WARN", "open")
    assert rv.keyframes_block(P)
    rv.verify_gate(P, 1)
    assert sum(f["class"] == "PROP_STATE_JUMP" for f in _load(P, rv.REPORT_FILE)["findings"]) == 1


def _auto_verify_run(tmp_path, monkeypatch, flag):
    """WP P round 4b: arm b4 left 5 S1 rows on beats the r01 review patched; nobody looked at them again.
    `flag` is the world_rules.preprod_verify_v1 value written into the bible (None = key absent)."""
    import re as _re
    from muse_studio.core import preprod_review as rv
    monkeypatch.setattr(rv, "s1_enabled", lambda bible: True)
    P, segs, man = _prepared(tmp_path)
    n = {"lens": 0}

    def lens(P_, name, ch):
        if name == "story_flow":
            return [{"beat_id": "B002", "severity": "WARN", "class": "OPENING_STATE_MISMATCH",
                     "finding": "opening state contradicts the action", "patch": None}]
        if name == "continuity":
            n["lens"] += 1
            return [{"beat_id": "B002", "severity": "WARN", "class": "GAZE_DRIFT", "finding": "eyeline drifts",
                     "patch": {"gaze": f"at the gate {n['lens']}"}}]
        return []

    base = _fake_model(P, segs, man, director=_lazy, lens=lens)
    asked = []

    def call(prompt):
        if "story bible for" in prompt:   # the bible answer carries the flag, as a real story bible would
            bible = json.loads(base(prompt))
            rules = bible.setdefault("world_rules", {})
            rules.pop(rv.VERIFY_FLAG, None)
            if flag is not None:
                rules[rv.VERIFY_FLAG] = flag
            return json.dumps(bible)
        m = _re.search(r"verify pass r(\d+): (\w+) lens", prompt)
        if not m:
            return base(prompt)
        asked.append(m.group(2))
        keys = _re.findall(r"key `([^`]+)`", prompt)
        return json.dumps({"lens": m.group(2), "round": int(m.group(1)), "findings": [],
                           "closed": [{"key": k, "reason": "the patched beat no longer has it"} for k in keys
                                      if "OPENING_STATE_MISMATCH" in k]})

    code, info = pd.auto_run(P, call, max_rounds=1)
    assert _load(P, "story_bible.json")["world_rules"].get(rv.VERIFY_FLAG) == flag
    return P, rv, code, info, asked


def test_auto_runs_the_verify_pass_at_the_cap_and_never_a_second_director_round(tmp_path, no_fact_audit, monkeypatch):
    """preprod_verify_v1 ON: one lens-only verify pass at the cap closes the patched row; no second director round."""
    P, rv, code, info, asked = _auto_verify_run(tmp_path, monkeypatch, True)
    st = _load(P, "preprod/director/auto_state.json")
    assert sorted(asked) == sorted(rv.LENSES) and st["verified"] == 1, info.get("summary")
    assert not pd.director_task(P, 2).is_file() and not pd.director_answer(P, 2).is_file()
    assert _row(P, rv, "OPENING_STATE_MISMATCH")["status"] == "fixed"
    assert any(a["kind"] == "verify" for a in st["answers"])
    rep = _load(P, "preprod/director/MODEL_FIRST_REPORT.json")
    assert "OPENING_STATE_MISMATCH" not in {f["class"] for f in rep["open"]} and "verify pass" in rep["reason"]
    assert any(p.name.startswith("verify_r01_") for p in pd.leftover_run_files(P))


@pytest.mark.parametrize("flag", [None, False, "true", 1])
def test_auto_verify_pass_off_gives_the_pre_4b_verdict(tmp_path, no_fact_audit, monkeypatch, flag):
    """preprod_verify_v1 OFF (absent, false, or anything but JSON true): no verify task, the row stays open, and the
    verdict is the pre-round-4b one ("N director rounds done", BLOCKED)."""
    P, rv, code, info, asked = _auto_verify_run(tmp_path, monkeypatch, flag)
    st = _load(P, "preprod/director/auto_state.json")
    assert asked == [] and "verified" not in st, info.get("summary")
    assert not any(a["kind"] == "verify" for a in st["answers"])
    assert not pd.director_task(P, 2).is_file()
    assert _row(P, rv, "OPENING_STATE_MISMATCH")["status"] == "open"
    rep = _load(P, "preprod/director/MODEL_FIRST_REPORT.json")
    assert rep["reason"] == "1 director rounds done" and "OPENING_STATE_MISMATCH" in {f["class"] for f in rep["open"]}
    assert not any(p.name.startswith("verify_r01_") for p in pd.leftover_run_files(P))
    assert not rv.verify_enabled({"world_rules": {rv.VERIFY_FLAG: flag}})
    assert rv.verify_enabled({"world_rules": {rv.VERIFY_FLAG: True}})


# ------------------------------------------------------------------ round 4b Codex r4b: stale views, reopen, dup keys
def _edit_beat(P, bid, **fields):
    beats = _load(P, "beats.json")
    for b in beats:
        if b["beat_id"] == bid:
            b.update(fields)
    (P / "beats.json").write_text(json.dumps(beats), encoding="utf-8")


def _all_answers(P, rv, **by_lens):
    for lens in rv.LENSES:
        _answer(P, rv, lens, **by_lens.get(lens, {}))


def test_verify_answer_of_an_earlier_view_never_applies(tmp_path, monkeypatch):
    """Codex r4b High: a late answer for the old view (or the wrong round) closed an S1 on a changed beat."""
    P, rv, _ = _verify_case(tmp_path, monkeypatch, other_hard=False)
    old_path = _answer(P, rv, "story_flow", closed=[{"key": S1_KEY, "reason": "fixed"}])
    _edit_beat(P, "B001", opening_state="The gate is shut.")
    new = {t["lens"]: t["answer"] for t in rv.verify_prepare(P, 1)["tasks"]}
    assert new["story_flow"] != old_path and not Path(old_path).is_file()   # set aside to stale/
    _answer(P, rv, "story_flow", closed=[{"key": S1_KEY, "reason": "fixed"}], path=old_path)   # the late agent
    assert rv.verify_gate(P, 1)[0] == rv.EXIT_REVIEW_WAITING
    assert _row(P, rv, "OPENING_STATE_MISMATCH")["status"] == "open"
    _answer(P, rv, "story_flow", closed=[{"key": S1_KEY, "reason": "fixed"}], rnd=37)
    _answer(P, rv, "continuity")
    _answer(P, rv, "generability")
    code, info = rv.verify_gate(P, 1)
    assert code == rv.EXIT_REVIEW_REJECTED and any("round must be 1" in e for e in info["tasks"][0]["rejected"])
    assert _row(P, rv, "OPENING_STATE_MISMATCH")["status"] == "open" and rv.keyframes_block(P)


def test_verify_closure_of_an_earlier_view_reopens_when_the_new_answer_keeps_it(tmp_path, monkeypatch):
    """Codex r4b High: the beat changed after a closure and the new answers close nothing: the row stays fixed."""
    P, rv, _ = _verify_case(tmp_path, monkeypatch, other_hard=False)
    _all_answers(P, rv, story_flow={"closed": [{"key": S1_KEY, "reason": "fixed"}]})
    assert rv.verify_gate(P, 1)[0] == 0 and rv.keyframes_block(P) == ""
    _edit_beat(P, "B001", opening_state="The gate is shut.")
    assert rv.verify_gate(P, 1)[0] == rv.EXIT_REVIEW_WAITING   # the new view asks about the closed row again
    assert S1_KEY in {k for t in rv.verify_prepare(P, 1)["tasks"] for k in t["keys"]}
    _all_answers(P, rv)
    code, info = rv.verify_gate(P, 1)
    assert code == 0 and info["verify"]["closed"] == 0
    row = _row(P, rv, "OPENING_STATE_MISMATCH")
    assert row["status"] == "open" and "verify_closed" not in row and "note" not in row
    assert rv.keyframes_block(P)


def test_verify_two_reports_of_one_key_keep_the_hard_one(tmp_path, monkeypatch):
    """Codex r4b High: WARN then HARD of one key in one answer dropped the HARD and unblocked keyframes."""
    P, rv, _ = _verify_case(tmp_path, monkeypatch, other_hard=False)
    _all_answers(P, rv, story_flow={"closed": [{"key": S1_KEY, "reason": "fixed"}]}, generability={"findings": [
        {"beat_id": "B003", "severity": "WARN", "class": "FAST_MOTION", "finding": "a quick turn"},
        {"beat_id": "B003", "severity": "HARD", "class": "FAST_MOTION", "finding": "three actions in 4 s"}]})
    code, info = rv.verify_gate(P, 1)
    rows = [f for f in _load(P, rv.REPORT_FILE)["findings"] if f["class"] == "FAST_MOTION" and f["beat_id"] == "B003"]
    assert code == 0 and info["verify"]["new"] == 1 and len(rows) == 1
    assert (rows[0]["severity"], rows[0]["status"]) == ("HARD", "open") and "a quick turn" in rows[0]["finding"]
    assert rv.keyframes_block(P)
    # a HARD report of a key open only as a WARN advisory is added (it blocks); a WARN of it is not
    _all_answers(P, rv, story_flow={"closed": [{"key": S1_KEY, "reason": "fixed"}]}, generability={"findings": [
        {"beat_id": "B001", "severity": "HARD", "class": "FAST_MOTION", "finding": "now it breaks"}]})
    assert rv.verify_gate(P, 1)[0] == 0
    b1 = [f for f in _load(P, rv.REPORT_FILE)["findings"] if f["class"] == "FAST_MOTION" and f["beat_id"] == "B001"]
    assert sorted(f["status"] for f in b1) == ["noted", "open"] and rv.keyframes_block(P)
    assert not [f for f in _load(P, rv.REPORT_FILE)["findings"] if f["beat_id"] == "B003"]   # old view's own rows go


def test_verify_one_closure_closes_one_row_of_a_shared_key(tmp_path, monkeypatch):
    """Codex r4b High: two rows with one key were both closed by one closure."""
    P, rv, report = _verify_case(tmp_path, monkeypatch, other_hard=False)
    twin = {**report["findings"][0], "finding": "the door is still locked"}
    report["findings"].append(twin)
    (P / rv.REPORT_FILE).write_text(json.dumps(report), encoding="utf-8")
    keys = next(t["keys"] for t in rv.verify_prepare(P, 1)["tasks"] if t["lens"] == "story_flow")
    assert keys == [S1_KEY, S1_KEY + "#2"]
    _all_answers(P, rv, story_flow={"closed": [{"key": S1_KEY, "reason": "the yard is empty now"}]})
    code, info = rv.verify_gate(P, 1)
    st = [f["status"] for f in _load(P, rv.REPORT_FILE)["findings"] if f["class"] == "OPENING_STATE_MISMATCH"]
    assert code == 0 and info["verify"]["closed"] == 1 and st == ["fixed", "open"] and rv.keyframes_block(P)


def test_verify_view_change_or_loss_makes_new_tasks(tmp_path, monkeypatch):
    """Codex r4b Medium: the digest missed the bible/shots the view shows; a lost view was not rewritten."""
    P, rv, _ = _verify_case(tmp_path, monkeypatch)
    st = rv.verify_prepare(P, 1)
    view = rv._verify_paths(P, 1)["view"]
    view.unlink()
    assert rv.verify_prepare(P, 1)["digest"] == st["digest"] and view.is_file()
    bible = _load(P, "story_bible.json")
    bible.setdefault("props_ledger", []).append({"id": "PR_NEW", "name": "blue bag"})
    (P / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    st2 = rv.verify_prepare(P, 1)
    assert st2["digest"] != st["digest"] and "blue bag" in view.read_text(encoding="utf-8")


def test_verify_replay_keeps_the_new_count(tmp_path, monkeypatch):
    """Codex r4b Low: a replay wrote new=0 over the pass's own count."""
    P, rv, _ = _verify_case(tmp_path, monkeypatch, other_hard=False)
    _all_answers(P, rv, continuity={"findings": [{"beat_id": "B003", "severity": "WARN", "class": "PROP_STATE_JUMP",
                                                  "finding": "the bag is open, then shut"}]})
    assert rv.verify_gate(P, 1)[1]["verify"]["new"] == 1
    assert rv.verify_gate(P, 1)[1]["verify"]["new"] == 1
    assert sum(f["class"] == "PROP_STATE_JUMP" for f in _load(P, rv.REPORT_FILE)["findings"]) == 1
