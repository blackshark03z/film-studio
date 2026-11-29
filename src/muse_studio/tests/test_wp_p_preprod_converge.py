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


def test_auto_default_cap_is_one_director_round(tmp_path, no_fact_audit):
    """farmer25_s4 ran 3 director rounds (52 wall min) and still had 13 S1 open: the shipped default is 1."""
    assert pd.MAX_ROUNDS == 1
    P, segs, man = _prepared(tmp_path)
    code, info = pd.auto_run(P, _fake_model(P, segs, man, director=_lazy))
    rep = _load(P, "preprod/director/MODEL_FIRST_REPORT.json")
    assert code == pd.EXIT_BLOCKED and rep["rounds"] == 1 and "1 director rounds done" in rep["reason"]
    assert "round 1 of 1" in pd.director_task(P, 1).read_text(encoding="utf-8")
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
    """Codex r1 M9: `--max-rounds 2` then a plain `preprod auto` resume keeps the cap of 2."""
    P, segs, man = _prepared(tmp_path)
    code, _ = pd.auto_step(P, max_rounds=2)
    assert code == pd.EXIT_WAIT
    pd.auto_run(P, _fake_model(P, segs, man, director=_lazy))
    rep = _load(P, "preprod/director/MODEL_FIRST_REPORT.json")
    # the lazy director stops on "no progress" after r01, not on a cap of 1
    assert "round 1 of 2" in pd.director_task(P, 1).read_text(encoding="utf-8")
    assert "director rounds done" not in rep["reason"] and "no progress" in rep["reason"]
    assert _load(P, "preprod/director/auto_state.json")["max_rounds"] == 2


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
