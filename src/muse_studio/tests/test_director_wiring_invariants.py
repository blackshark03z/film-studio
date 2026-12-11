"""3B invariants 1-7 for the director pass / beat merge wiring. Offline: tmp_path only, never a real project."""

import json
from pathlib import Path

import pytest

from muse_studio.core import beat_merge, director_wiring as dw, framing_gate
from muse_studio.core import preprod as pp
from muse_studio.core.director_pass import size_class
from muse_studio.core.screenplay_compiler import ScreenplayCompiler as SC
from muse_studio.tests.test_director_pass_wiring import _beat, _bible


def _project(tmp_path, beats, **world):
    P = tmp_path / "film"
    P.mkdir(parents=True)
    (P / "story_bible.json").write_text(json.dumps(_bible(**world)), encoding="utf-8")
    (P / "beats.json").write_text(json.dumps(beats), encoding="utf-8")
    return P


def _movie():
    return [
        _beat(1, "Anna files a report.", framing="Close-up"),
        _beat(2, "Anna rinses a cup.", loc="LOC_KITCHEN", scene="chunk_001::S1"),
        _beat(3, "Three hours later, Anna is back at her desk.", framing="Close-up", chars=("CHAR_ANNA", "CHAR_IVAN"),
              speaker="Anna Reyes", line="Sit down."),
    ]


def _compile(P, **kw):
    _, _, m = SC.compile_project_dir(P, strict_bible=False, **kw)
    return m


def _snapshot(P):
    return {p.name: p.read_bytes() for p in sorted(P.iterdir()) if p.is_file()}


# ------------------------------------------------------------------------------------------------ 2 + 3: baseline


@pytest.mark.parametrize("world", [{}, {"director_pass": False}, {"muse_request_10s": True},
                                   {"muse_request_10s": True, "director_pass": False, "beat_merge_v2": False}])
def test_flag_off_or_missing_compiles_like_compile_shots_and_writes_nothing_new(tmp_path, world):
    P = _project(tmp_path, _movie(), **world)
    beats = json.loads((P / "beats.json").read_text(encoding="utf-8"))
    direct = SC.compile_shots(json.loads((P / "story_bible.json").read_text(encoding="utf-8")), beats, strict_bible=False)
    m = _compile(P)
    assert m == json.loads(json.dumps(direct)) or m["shots"] == direct["shots"]
    assert [s["shot_id"] for s in m["shots"]] == [s["shot_id"] for s in direct["shots"]]
    assert [s["compiled_prompt"] for s in m["shots"]] == [s["compiled_prompt"] for s in direct["shots"]]
    assert not (P / dw.DIRECTED_NAME).exists() and not (P / dw.REPORT_NAME).exists()
    assert not any("lead_face_required" in s or "framing_gate" in s for s in m["shots"])
    assert not (P / beat_merge.REPORT_NAME).exists()


def test_flag_off_project_files_are_untouched_and_recompile_is_stable(tmp_path):
    P = _project(tmp_path, _movie())
    first = _compile(P)
    snap = _snapshot(P)
    second = _compile(P)
    assert first["shots"] == second["shots"]
    assert {k for k in _snapshot(P)} == {k for k in snap}
    assert snap["beats.json"] == (P / "beats.json").read_bytes()


def test_director_pass_override_off_wins_over_the_bible(tmp_path):
    P = _project(tmp_path, _movie(), muse_request_10s=True, director_pass=True)
    m = _compile(P, director_pass=False)
    assert len(m["shots"]) == 3 and not (P / dw.DIRECTED_NAME).exists()


def test_director_pass_override_on_without_the_key(tmp_path):
    P = _project(tmp_path, _movie(), muse_request_10s=True)
    m = _compile(P, director_pass=True)
    assert len(m["shots"]) > 3 and (P / dw.DIRECTED_NAME).is_file()


def test_cli_compile_flag_parses_to_none_true_false():
    from muse_studio import cli
    parser = cli.build_parser()
    assert parser.parse_args(["compile", "p"]).director_pass is None
    assert parser.parse_args(["compile", "p", "--director-pass"]).director_pass is True
    assert parser.parse_args(["compile", "p", "--no-director-pass"]).director_pass is False


# ------------------------------------------------------------------------------------------------ 1: resume


def test_directed_file_is_written_once_and_a_fresh_one_wins_on_recompile(tmp_path):
    P = _project(tmp_path, _movie(), muse_request_10s=True, director_pass=True)
    m1 = _compile(P)
    doc = json.loads((P / dw.DIRECTED_NAME).read_text(encoding="utf-8"))
    assert doc["source_sha256"] == dw.beats_sha256(json.loads((P / "beats.json").read_text(encoding="utf-8")))
    assert any((b.get("director_pass") or {}).get("inserted") for b in doc["beats"])
    # the Owner hand-edits a directed beat: a resume keeps it (no re-direct)
    edited = next(b for b in doc["beats"] if (b.get("director_pass") or {}).get("inserted"))
    edited["action_summary"] = "A hand edited fill."
    (P / dw.DIRECTED_NAME).write_text(json.dumps(doc), encoding="utf-8")
    before = (P / dw.DIRECTED_NAME).read_bytes()
    m2 = _compile(P)
    assert (P / dw.DIRECTED_NAME).read_bytes() == before
    assert [s["shot_id"] for s in m2["shots"]] == [s["shot_id"] for s in m1["shots"]]
    assert any("A hand edited fill." in s["compiled_prompt"] for s in m2["shots"])


def test_stale_directed_file_is_rebuilt_never_read(tmp_path):
    P = _project(tmp_path, _movie(), muse_request_10s=True, director_pass=True)
    _compile(P)
    old = json.loads((P / dw.DIRECTED_NAME).read_text(encoding="utf-8"))
    beats = json.loads((P / "beats.json").read_text(encoding="utf-8"))
    beats[0]["action_summary"] = "Anna reads a different report."
    (P / "beats.json").write_text(json.dumps(beats), encoding="utf-8")
    m = _compile(P)
    new = json.loads((P / dw.DIRECTED_NAME).read_text(encoding="utf-8"))
    assert new["source_sha256"] != old["source_sha256"]
    assert any("different report" in s["compiled_prompt"] for s in m["shots"])


def test_existing_stills_freeze_beats_and_resume_never_renumbers(tmp_path):
    P = _project(tmp_path, _movie(), muse_request_10s=True, director_pass=True)
    m1 = _compile(P)
    kf = P / "assets" / "keyframes"
    kf.mkdir(parents=True)
    first = m1["shots"][0]["shot_id"]
    (kf / "keyframes_index.json").write_text(json.dumps({first: "still.png"}), encoding="utf-8")
    (kf / "still.png").write_bytes(b"x")
    ids = [s["shot_id"] for s in m1["shots"]]
    framing = {b["beat_id"]: b["framing"] for b in json.loads((P / dw.DIRECTED_NAME).read_text(encoding="utf-8"))["beats"]}
    # the source changes elsewhere: the pass rebuilds, but the frozen beat keeps its framing and every id survives
    beats = json.loads((P / "beats.json").read_text(encoding="utf-8"))
    beats[1]["action_summary"] = "Anna rinses a blue cup."
    (P / "beats.json").write_text(json.dumps(beats), encoding="utf-8")
    m2 = _compile(P)
    assert [s["shot_id"] for s in m2["shots"]] == ids
    frozen_beat = m1["shots"][0]["beat_id"]
    new = {b["beat_id"]: b["framing"] for b in json.loads((P / dw.DIRECTED_NAME).read_text(encoding="utf-8"))["beats"]}
    assert new[frozen_beat] == framing[frozen_beat]


def test_stale_rebuild_that_would_drop_an_approved_fill_refuses(tmp_path):
    P = _project(tmp_path, _movie(), muse_request_10s=True, director_pass=True)
    m1 = _compile(P)
    fill = next(s for s in m1["shots"] if s["beat_id"].startswith("B") and (s.get("staging") or True) and
                s["shot_id"] not in {"S001", "S002", "S003"})
    kf = P / "assets" / "keyframes"
    kf.mkdir(parents=True)
    (kf / "keyframes_index.json").write_text(json.dumps({fill["shot_id"]: "still.png"}), encoding="utf-8")
    (kf / "still.png").write_bytes(b"x")
    beats = json.loads((P / "beats.json").read_text(encoding="utf-8"))
    for b in beats:                      # now the cast is the same everywhere in one place: no gap fill is due
        b["location"] = "LOC_OFFICE"
        b["framing"] = "Medium Shot"
        b["action_summary"] = "Anna works."
    (P / "beats.json").write_text(json.dumps(beats), encoding="utf-8")
    with pytest.raises(dw.DirectorPassError, match="drops fill"):
        _compile(P)
    assert "drops fill" in json.loads((P / dw.REPORT_NAME).read_text(encoding="utf-8"))["error"]


def _arrival_project(tmp_path):
    """Ten beats of Anna alone (scene S1), then Ivan joins in authored scene S2 at the same place: without
    scene_boundary_v1 one run, so the pass adds `B011__dp_arrival1`; with it B011 opens its own scene (no arrival due).
    The arrival fill gets a still (farmer25_s3 B011__dp_arrival1)."""
    beats = [_beat(i, f"Anna sorts folder {i}.") for i in range(1, 11)] + [
        _beat(11, "Anna looks up.", scene="chunk_001::S2", chars=("CHAR_ANNA", "CHAR_IVAN"), speaker="Anna Reyes",
              line="Sit down.")]
    P = _project(tmp_path, beats, muse_request_10s=True, director_pass=True)
    m = _compile(P)
    fill = next(s for s in m["shots"] if s["beat_id"] == "B011__dp_arrival1")
    kf = P / "assets" / "keyframes"
    kf.mkdir(parents=True)
    (kf / "keyframes_index.json").write_text(json.dumps({fill["shot_id"]: "still.png"}), encoding="utf-8")
    (kf / "still.png").write_bytes(b"x")
    old = next(b for b in json.loads((P / dw.DIRECTED_NAME).read_text(encoding="utf-8"))["beats"]
               if b["beat_id"] == "B011__dp_arrival1")
    return P, m, old


def _flags_on(P, *flags):
    bible = json.loads((P / "story_bible.json").read_text(encoding="utf-8"))
    bible["world_rules"].update({f: True for f in flags})
    (P / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")


@pytest.mark.parametrize("partner", ["a1_fields_v1", "craft_s2_v1", "line_split_v1"])
def test_scene_boundary_plus_a_rebuild_flag_keeps_a_bound_fill_on_a_frozen_project(tmp_path, partner):
    P, m1, old = _arrival_project(tmp_path)
    _flags_on(P, "scene_boundary_v1", partner)
    # the bare pass on these flags no longer plans the arrival: this is what used to drop the bound fill
    bible = json.loads((P / "story_bible.json").read_text(encoding="utf-8"))
    beats = json.loads((P / "beats.json").read_text(encoding="utf-8"))
    assert "B011__dp_arrival1" not in [b["beat_id"] for b in dw.direct(bible, beats, {})["beats"]]
    m2 = _compile(P)                                    # DirectorPassError "drops fill(s) ... B011__dp_arrival1" before
    ids = [s["beat_id"] for s in m2["shots"]]
    assert ids.index("B011__dp_arrival1") == ids.index("B011") - 1
    directed = json.loads((P / dw.DIRECTED_NAME).read_text(encoding="utf-8"))["beats"]
    kept = next(b for b in directed if b["beat_id"] == "B011__dp_arrival1")
    assert {k: v for k, v in kept.items() if k != "order"} == {k: v for k, v in old.items() if k != "order"}
    assert [b["order"] for b in directed] == list(range(1, len(directed) + 1))
    rep = json.loads((P / dw.REPORT_NAME).read_text(encoding="utf-8"))
    assert not rep.get("error") and rep["kept_fills"][0]["beat_id"] == "B011__dp_arrival1"
    errors, warnings = dw.preflight_items(P, json.loads((P / "story_bible.json").read_text(encoding="utf-8")))
    assert not errors and any(w.startswith(dw.FILL_KEPT) and "B011__dp_arrival1" in w for w in warnings)


def test_scene_boundary_rebuild_with_changed_beats_refuses_naming_what_to_re_author(tmp_path):
    P, _, _ = _arrival_project(tmp_path)
    _flags_on(P, "scene_boundary_v1", "a1_fields_v1")
    beats = json.loads((P / "beats.json").read_text(encoding="utf-8"))
    beats[1]["action_summary"] = "Anna sorts a blue folder."
    (P / "beats.json").write_text(json.dumps(beats), encoding="utf-8")
    with pytest.raises(dw.DirectorPassError, match="drops fill") as exc:
        _compile(P)
    msg = str(exc.value)
    assert "B011__dp_arrival1 (arrival before B011; still bound to S011__dp_arrival1" in msg
    assert "beats.json changed" in msg and "remove the still / take" in msg
    assert msg in json.loads((P / dw.REPORT_NAME).read_text(encoding="utf-8"))["error"]


# ------------------------------------------------------------------------------------------------ 5: failure is an error


def test_a_failing_pass_is_an_error_in_the_report_and_in_preflight(tmp_path, monkeypatch):
    P = _project(tmp_path, _movie(), muse_request_10s=True, director_pass=True)

    def boom(*a, **k):
        raise RuntimeError("kaput")
    monkeypatch.setattr(dw, "run_director_pass", boom)
    with pytest.raises(dw.DirectorPassError, match="kaput"):
        _compile(P)
    assert "kaput" in json.loads((P / dw.REPORT_NAME).read_text(encoding="utf-8"))["error"]
    bible = json.loads((P / "story_bible.json").read_text(encoding="utf-8"))
    errors, _ = dw.preflight_items(P, bible)
    assert [e["shot_id"] for e in errors] == ["DIRECTOR_PASS_FAILED"]


def test_preflight_pending_is_an_error_and_findings_are_warnings(tmp_path):
    P = _project(tmp_path, _movie(), muse_request_10s=True, director_pass=True)
    bible = json.loads((P / "story_bible.json").read_text(encoding="utf-8"))
    errors, warns = dw.preflight_items(P, bible)
    assert [e["shot_id"] for e in errors] == ["DIRECTOR_PASS_PENDING"] and not warns
    _compile(P)
    rep = json.loads((P / dw.REPORT_NAME).read_text(encoding="utf-8"))
    rep["findings_after"] = [{"code": "CHAIN_BROKEN", "severity": "WARN", "beat_id": "B002", "detail": "x"}]
    (P / dw.REPORT_NAME).write_text(json.dumps(rep), encoding="utf-8")
    errors, warns = dw.preflight_items(P, bible)
    assert errors == [] and warns == ["CHAIN_BROKEN: x [B002]"]
    (P / "beats.json").write_text(json.dumps([]), encoding="utf-8")            # source moved on: directed is stale
    assert [e["shot_id"] for e in dw.preflight_items(P, bible)[0]] == ["DIRECTOR_PASS_PENDING"]


def test_preflight_has_nothing_to_say_about_a_project_without_the_keys(tmp_path):
    P = _project(tmp_path, _movie())
    assert dw.preflight_items(P, json.loads((P / "story_bible.json").read_text(encoding="utf-8"))) == ([], [])


def test_preflight_merge_report_missing_or_failed_is_an_error(tmp_path):
    P = _project(tmp_path, _movie(), muse_request_10s=True, beat_merge_v2=True)
    bible = json.loads((P / "story_bible.json").read_text(encoding="utf-8"))
    assert [e["shot_id"] for e in dw.preflight_items(P, bible)[0]] == ["BEAT_MERGE_PENDING"]
    (P / beat_merge.REPORT_NAME).write_text(json.dumps({"error": "merge broke"}), encoding="utf-8")
    assert [e["shot_id"] for e in dw.preflight_items(P, bible)[0]] == ["BEAT_MERGE_FAILED"]


# ------------------------------------------------------------------------------------------------ frozen sources


def test_frozen_ids_from_stills_takes_and_the_conservative_fallback(tmp_path):
    P = tmp_path / "p"
    (P / "assets" / "keyframes").mkdir(parents=True)
    beats = [{"beat_id": "B001", "shot_id": "S001"}, {"beat_id": "B002", "shot_id": "S002"}]
    assert dw.frozen_beat_ids(P, beats) == {}
    (P / "shots_manifest.json").write_text(json.dumps({"shots": [
        {"shot_id": "S001", "beat_id": "B001"}, {"shot_id": "S002", "beat_id": "B002"}]}), encoding="utf-8")
    (P / "qc_audit_report.json").write_text(json.dumps({"passed_clips": {"S002": "c.mp4"}}), encoding="utf-8")
    assert set(dw.frozen_beat_ids(P, beats)) == {"B002"}                       # a take, no stills
    (P / "assets" / "keyframes" / "keyframes_index.json").write_text(json.dumps({"S001": "a.png"}), encoding="utf-8")
    assert set(dw.frozen_beat_ids(P, beats)) == {"B001", "B002"}
    (P / "shots_manifest.json").unlink()
    (P / "qc_audit_report.json").unlink()
    assert set(dw.frozen_beat_ids(P, beats)) == {"B001", "B002"}               # stills but no manifest: freeze everything
    (P / "assets" / "keyframes" / "keyframes_index.json").unlink()
    (P / "assets" / "keyframes" / "a.png").write_bytes(b"x")
    assert set(dw.frozen_beat_ids(P, beats)) == {"B001", "B002"}
    (P / "qc_audit_report.json").write_text(json.dumps({"per_shot_qc": {"S9": {}}}), encoding="utf-8")
    assert set(dw.frozen_beat_ids(P, beats)) == {"B001", "B002"}


def test_a_take_that_maps_to_no_beat_freezes_every_beat(tmp_path):
    P = tmp_path / "p"
    P.mkdir()
    (P / "qc_audit_report.json").write_text(json.dumps({"passed_clips": {"S404": "c.mp4"}}), encoding="utf-8")
    beats = [{"beat_id": "B001", "shot_id": "S001"}, {"beat_id": "B002", "shot_id": "S002"}]
    assert set(dw.frozen_beat_ids(P, beats)) == {"B001", "B002"}


# ------------------------------------------------------------------------------------------------ lead face provenance


def test_compile_copies_lead_face_with_its_provenance_only_when_the_pass_is_on(tmp_path):
    mark = {"action": "NOT_REQUIRED", "version": "x"}
    beats = _movie()
    beats[0].update(lead_face_required=False, framing_gate=mark, framing="Wide Shot")
    P = _project(tmp_path, beats, muse_request_10s=True, director_pass=True)
    m = _compile(P)
    shot = next(s for s in m["shots"] if s["beat_id"] == "B001")
    assert shot["lead_face_required"] is False and shot["framing_gate"] == mark
    P2 = _project(tmp_path / "off", beats, muse_request_10s=True)
    assert not any("lead_face_required" in s for s in _compile(P2)["shots"])


def test_with_beat_flags_restores_the_provenance_a_shot_lost():
    mark = {"action": "NOT_REQUIRED"}
    beat = {"beat_id": "B1", "lead_face_required": False, "framing_gate": mark}
    out = framing_gate.with_beat_flags([{"beat_id": "B1", "lead_face_required": False}], {"B1": beat})[0]
    assert out["framing_gate"] == mark and framing_gate.machine_marked(out)
    own = framing_gate.with_beat_flags([{"beat_id": "B1", "lead_face_required": True}], {"B1": beat})[0]
    assert "framing_gate" not in own                      # an explicit different value is the shot's own


def test_a_machine_mark_that_goes_stale_is_reassessed_not_read_as_authored(tmp_path):
    """Compile copies the mark with its provenance; the beat text then changes so the lead's face is needed again: the
    gate assesses it again (STALE_MARK) instead of treating the machine-written false as an author's decision."""
    chars = [{"id": "CHAR_ANNA", "name": "Anna Reyes"}]
    bible = {"characters": chars, "world_rules": {}}
    shot = {"shot_id": "S1", "beat_id": "B1", "characters_present": ["CHAR_ANNA"], "framing": "Medium Shot",
            "camera_angle": "", "opening_state": "Anna faces the camera, eyes up.",
            "action_summary": "Anna listens, then answers the question with a long look.",
            "lead_face_required": False, "framing_gate": {"action": "NOT_REQUIRED", "version": "old"}}
    a = framing_gate.assess(shot, "CHAR_ANNA", chars)
    assert a["verdict"] != framing_gate.NOT_LEAD
    assert framing_gate.machine_marked(shot)
    bare = {k: v for k, v in shot.items() if k != "framing_gate"}
    assert not framing_gate.machine_marked(bare)             # without provenance the same false reads as authored
    assert framing_gate.assess(bare, "CHAR_ANNA", chars)["classes"] == [framing_gate.C_DECLARED]


# ------------------------------------------------------------------------------------------------ restage never tightens


def _red(framing):
    bible = pp.build_story_bible(__import__("muse_studio.tests.test_preprod_fast", fromlist=["_bible"])._bible(), "x.srt")
    beat = {"beat_id": "B001", "shot_id": "S001", "characters_present": ["CHAR_ANDRE"], "speaker": None,
            "location": "LOC_RING", "framing": framing, "action_summary": "Andre picks up the keys from the table.",
            "opening_state": "Andre stands, hands empty, mouth closed."}
    manifest = {"shots": [{"shot_id": "S001", "beat_id": "B001", **beat}]}
    return bible, beat, manifest, pp.rate_manifest(manifest, bible)


@pytest.mark.parametrize("framing", ["Wide Shot", "Medium Wide Shot", "Medium Shot", "Medium Two-Shot"])
def test_restage_red_keeps_a_looser_framing_when_tightening_is_not_allowed(framing):
    bible, beat, manifest, ratings = _red(framing)
    assert ratings["S001"]["level"] == "RED"
    log = pp.restage_red([beat], manifest, ratings, bible, False, allow_tighten=False)
    assert log and beat["framing"] == framing and "out of view" in beat["action_summary"]
    assert beat["restage_from"][0]["framing"] == framing


def test_restage_red_flag_off_keeps_todays_behaviour():
    bible, beat, manifest, ratings = _red("Medium Shot")
    pp.restage_red([beat], manifest, ratings, bible, False)
    assert beat["framing"] == "Medium Close-up"


def test_restage_red_may_still_loosen_a_close_up_when_tightening_is_not_allowed():
    bible, beat, manifest, ratings = _red("Close-up")
    pp.restage_red([beat], manifest, ratings, bible, False, allow_tighten=False)
    assert beat["framing"] == "Medium Close-up"                  # MCU is looser than CU


# ------------------------------------------------------------------------------------------------ creation points


def test_new_project_bible_gets_director_pass_true_but_not_the_merge_key(tmp_path):
    from muse_studio.tests.test_preprod_fast import _prepared, _fake_answers, _good_beats
    P, man, segs = _prepared(tmp_path)
    _fake_answers(P, segs, man, _good_beats(segs))
    bible, _, _ = pp.merge_answers(P, man, segs)
    rules = bible["world_rules"]
    assert rules["director_pass"] is True and rules["muse_request_10s"] is True and "beat_merge_v2" not in rules
    # an existing project keeps what it has: a missing key stays off, an Owner-set merge key is carried
    (P / "story_bible.json").write_text(json.dumps({"world_rules": {"muse_request_10s": True}}), encoding="utf-8")
    rules = pp.merge_answers(P, man, segs)[0]["world_rules"]
    assert rules["director_pass"] is False and "beat_merge_v2" not in rules
    (P / "story_bible.json").write_text(json.dumps({"world_rules": {
        "muse_request_10s": True, "director_pass": True, "beat_merge_v2": True}}), encoding="utf-8")
    rules = pp.merge_answers(P, man, segs)[0]["world_rules"]
    assert rules["director_pass"] is True and rules["beat_merge_v2"] is True


# ------------------------------------------------------------------------------------------------ finish


def _answers(tmp_path, **old_rules):
    from muse_studio.tests.test_preprod_fast import _prepared, _fake_answers, _good_beats
    P, man, segs = _prepared(tmp_path)
    _fake_answers(P, segs, man, _good_beats(segs))
    if old_rules:
        (P / "story_bible.json").write_text(json.dumps({"world_rules": old_rules}), encoding="utf-8")
    return P


def test_finish_runs_the_pass_once_on_the_candidate_and_writes_the_files_once(tmp_path, monkeypatch):
    P = _answers(tmp_path)
    calls = []
    real = dw.run_director_pass
    monkeypatch.setattr(dw, "run_director_pass", lambda *a, **k: calls.append(1) or real(*a, **k))
    code, rep = pp.finish(P)
    assert code == 0, rep.get("error")
    assert len(calls) == 1 and rep["director_pass"]["added"] >= 0
    doc = json.loads((P / dw.DIRECTED_NAME).read_text(encoding="utf-8"))
    src = json.loads((P / "beats.json").read_text(encoding="utf-8"))
    assert doc["source_sha256"] == dw.beats_sha256(src)
    man = json.loads((P / "shots_manifest.json").read_text(encoding="utf-8"))
    assert [s["beat_id"] for s in man["shots"]] == [b["beat_id"] for b in doc["beats"]]
    assert dw.preflight_items(P, json.loads((P / "story_bible.json").read_text(encoding="utf-8")))[0] == []


def test_finish_with_the_pass_off_matches_the_legacy_files(tmp_path):
    P = _answers(tmp_path, muse_request_10s=True, director_pass=False)
    code, rep = pp.finish(P, force=True)
    assert code == 0 and "director_pass" not in rep
    assert not (P / dw.DIRECTED_NAME).exists() and not (P / dw.REPORT_NAME).exists()
    assert not (P / beat_merge.REPORT_NAME).exists()
    man = json.loads((P / "shots_manifest.json").read_text(encoding="utf-8"))
    assert len(man["shots"]) == len(json.loads((P / "beats.json").read_text(encoding="utf-8")))


def test_finish_pass_failure_is_exit_5_with_an_error_in_report_and_preflight(tmp_path, monkeypatch):
    P = _answers(tmp_path)
    monkeypatch.setattr(dw, "run_director_pass", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("kaput")))
    code, rep = pp.finish(P)
    assert code == 5 and "kaput" in rep["error"] and "kaput" in rep["director_pass"]["error"]
    assert "kaput" in json.loads((P / dw.REPORT_NAME).read_text(encoding="utf-8"))["error"]
    bible = json.loads((P / "story_bible.json").read_text(encoding="utf-8")) if (P / "story_bible.json").exists() else {
        "world_rules": {"director_pass": True}}
    assert [e["shot_id"] for e in dw.preflight_items(P, bible)[0]] == ["DIRECTOR_PASS_FAILED"]


def test_finish_merge_failure_is_exit_5_and_writes_an_error_report(tmp_path, monkeypatch):
    P = _answers(tmp_path, muse_request_10s=True, director_pass=True, beat_merge_v2=True)
    monkeypatch.setattr(beat_merge, "merge_beats", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("merge kaput")))
    code, rep = pp.finish(P, force=True)
    assert code == 5 and "merge kaput" in rep["error"]
    assert "merge kaput" in json.loads((P / beat_merge.REPORT_NAME).read_text(encoding="utf-8"))["error"]


def test_finish_merge_on_writes_its_report_and_the_merged_beats(tmp_path):
    P = _answers(tmp_path, muse_request_10s=True, director_pass=True, beat_merge_v2=True)
    code, rep = pp.finish(P, force=True)
    assert code == 0, rep.get("error")
    assert rep["beat_merge"]["beats_after"] <= rep["beat_merge"]["beats_before"]
    mrep = json.loads((P / beat_merge.REPORT_NAME).read_text(encoding="utf-8"))
    assert mrep["enabled"] is True and mrep["beats_after"] == rep["beat_merge"]["beats_after"]
    beats = json.loads((P / "beats.json").read_text(encoding="utf-8"))
    assert len(beats) == mrep["beats_after"]


def test_finish_never_re_merges_a_merged_project_that_has_stills(tmp_path):
    P = _answers(tmp_path, muse_request_10s=True, director_pass=True, beat_merge_v2=True)
    assert pp.finish(P, force=True)[0] == 0
    beats = json.loads((P / "beats.json").read_text(encoding="utf-8"))
    beats[0]["merged_from"] = [beats[0]["beat_id"], "B999"]                      # pretend a merge happened
    (P / "beats.json").write_text(json.dumps(beats), encoding="utf-8")
    man = json.loads((P / "shots_manifest.json").read_text(encoding="utf-8"))
    kf = P / "assets" / "keyframes"
    kf.mkdir(parents=True, exist_ok=True)
    (kf / "keyframes_index.json").write_text(json.dumps({man["shots"][0]["shot_id"]: "s.png"}), encoding="utf-8")
    (kf / "s.png").write_bytes(b"x")
    code, rep = pp.finish(P, force=True)                      # resumes the existing list (see the Codex tests below)
    assert code == 0, rep.get("error")
    assert json.loads((P / "beats.json").read_text(encoding="utf-8")) == beats


# ------------------------------------------------------------------------------------------------ 4 + 6


def test_version_constants_and_what_enters_the_render_fingerprint():
    from muse_studio.core.design_check import render_fingerprint
    from muse_studio.core.film_qc_engine import QC_ENGINE_VERSION
    assert QC_ENGINE_VERSION == "2026-12-12.17"
    base = {"compiled_prompt": "p", "duration_s": 10.0, "audio_mode": "SILENT_ACTION", "dialogue": None, "speaker": None}
    extra = {**base, "pre_action_s": 3.5, "lead_face_required": False, "framing_gate": {"action": "x"},
             "director_pass": {"inserted": True}}
    assert render_fingerprint(base, False) == render_fingerprint(extra, False)     # new shot fields stay out of it


def test_fills_are_silent_zero_source_time_and_request_10_seconds(tmp_path):
    P = _project(tmp_path, _movie(), muse_request_10s=True, director_pass=True)
    m = _compile(P)
    doc = json.loads((P / dw.DIRECTED_NAME).read_text(encoding="utf-8"))
    fills = [b for b in doc["beats"] if (b.get("director_pass") or {}).get("inserted")]
    assert fills
    for f in fills:
        assert f["source_start_s"] == f["source_end_s"] and f.get("target_trim_duration_s")
        assert not f.get("dialogue") and not f.get("speaker")
        shot = next(s for s in m["shots"] if s["beat_id"] == f["beat_id"])
        assert shot["duration_s"] == 10.0 and shot["audio_mode"] == "SILENT_ACTION"


def test_the_pass_never_tightens_a_beat_through_the_whole_wiring(tmp_path):
    rank = {"EWS": 0, "WS": 1, "MWS": 2, "TWO": 3, "OTS": 3, "INSERT": 3, "MS": 4, "UNKNOWN": 4, "MCU": 5, "CU": 6, "ECU": 7}
    beats = [_beat(i, f"Anna tears up {i}.", framing=f, speaker="Anna Reyes" if i % 2 else "Ivan Petrov",
                   line=f"Line {i}.", chars=("CHAR_ANNA", "CHAR_IVAN"))
             for i, f in enumerate(["Close-up", "Close-up", "Close-up", "Medium Close-up", "Medium Shot", "Wide Shot"], 1)]
    P = _project(tmp_path, beats, muse_request_10s=True, director_pass=True)
    _compile(P)
    out = {b["beat_id"]: b for b in json.loads((P / dw.DIRECTED_NAME).read_text(encoding="utf-8"))["beats"]}
    for b in beats:
        assert rank[size_class(out[b["beat_id"]]["framing"])] <= rank[size_class(b["framing"])], b["beat_id"]


def test_finish_rerun_with_a_still_keeps_the_framing_the_still_was_drawn_for(tmp_path):
    P = _answers(tmp_path)
    assert pp.finish(P)[0] == 0
    first = json.loads((P / dw.DIRECTED_NAME).read_text(encoding="utf-8"))["beats"]
    man = json.loads((P / "shots_manifest.json").read_text(encoding="utf-8"))
    kf = P / "assets" / "keyframes"
    kf.mkdir(parents=True)
    index = {s["shot_id"]: "s.png" for s in man["shots"]}
    (kf / "keyframes_index.json").write_text(json.dumps(index), encoding="utf-8")
    (kf / "s.png").write_bytes(b"x")
    assert pp.finish(P)[0] == 0
    second = json.loads((P / dw.DIRECTED_NAME).read_text(encoding="utf-8"))["beats"]
    assert [(b["beat_id"], b["framing"]) for b in second] == [(b["beat_id"], b["framing"]) for b in first]


# ------------------------------------------------------------------------------------------------ Codex post-review


def test_finish_rerun_resumes_the_directed_file_and_never_re_directs(tmp_path, monkeypatch):
    P = _answers(tmp_path)
    assert pp.finish(P)[0] == 0
    doc = json.loads((P / dw.DIRECTED_NAME).read_text(encoding="utf-8"))
    doc["beats"][0]["action_summary"] = "Approved directed action."
    (P / dw.DIRECTED_NAME).write_text(json.dumps(doc), encoding="utf-8")
    before = (P / dw.DIRECTED_NAME).read_bytes()
    calls = []
    real = dw.run_director_pass
    monkeypatch.setattr(dw, "run_director_pass", lambda *a, **k: calls.append(1) or real(*a, **k))
    code, rep = pp.finish(P)
    assert code == 0, rep.get("error")
    assert calls == []                                           # resumed, the pass did not run again
    assert (P / dw.DIRECTED_NAME).read_bytes() == before         # nothing rewritten
    man = json.loads((P / "shots_manifest.json").read_text(encoding="utf-8"))
    assert any("Approved directed action." in s["compiled_prompt"] for s in man["shots"])
    assert rep["director_pass"]["state"] == "resumed"


def test_finish_with_a_merged_project_and_stills_resumes_the_existing_list(tmp_path):
    P = _answers(tmp_path, muse_request_10s=True, director_pass=True, beat_merge_v2=True)
    assert pp.finish(P, force=True)[0] == 0
    beats = json.loads((P / "beats.json").read_text(encoding="utf-8"))
    beats[0]["merged_from"] = [beats[0]["beat_id"], "B999"]                      # pretend a merge happened
    (P / "beats.json").write_text(json.dumps(beats), encoding="utf-8")
    man = json.loads((P / "shots_manifest.json").read_text(encoding="utf-8"))
    kf = P / "assets" / "keyframes"
    kf.mkdir(parents=True, exist_ok=True)
    (kf / "keyframes_index.json").write_text(json.dumps({man["shots"][0]["shot_id"]: "s.png"}), encoding="utf-8")
    (kf / "s.png").write_bytes(b"x")
    code, rep = pp.finish(P, force=True)
    assert code == 0, rep.get("error")
    assert json.loads((P / "beats.json").read_text(encoding="utf-8")) == beats     # the existing list, not a re-cut
    assert rep["beat_merge"]["state"] == "resumed"


# a resume must not report OK while it leaves a merge / director-pass blocker for preflight

def _blockers(P):
    bible = json.loads((P / "story_bible.json").read_text(encoding="utf-8"))
    errors, _ = dw.preflight_items(P, bible)
    return [e["error"] for e in errors if e["shot_id"].startswith(("BEAT_MERGE_", "DIRECTOR_PASS_"))]


def _merged_with_stills(tmp_path):
    P = _answers(tmp_path, muse_request_10s=True, director_pass=True, beat_merge_v2=True)
    assert pp.finish(P, force=True)[0] == 0
    beats = json.loads((P / "beats.json").read_text(encoding="utf-8"))
    beats[0]["merged_from"] = [beats[0]["beat_id"], "B999"]
    (P / "beats.json").write_text(json.dumps(beats), encoding="utf-8")
    man = json.loads((P / "shots_manifest.json").read_text(encoding="utf-8"))
    kf = P / "assets" / "keyframes"
    kf.mkdir(parents=True, exist_ok=True)
    (kf / "keyframes_index.json").write_text(json.dumps({man["shots"][0]["shot_id"]: "s.png"}), encoding="utf-8")
    (kf / "s.png").write_bytes(b"x")
    return P, beats


def _state_merge_report_error(tmp_path):
    P, beats = _merged_with_stills(tmp_path)
    (P / beat_merge.REPORT_NAME).write_text(json.dumps({"error": "old failure"}), encoding="utf-8")
    return P, beats


def _state_merge_report_missing(tmp_path):
    P, beats = _merged_with_stills(tmp_path)
    (P / beat_merge.REPORT_NAME).unlink()
    return P, beats


def _state_director_report_error(tmp_path):
    P = _answers(tmp_path)
    assert pp.finish(P)[0] == 0
    (P / dw.REPORT_NAME).write_text(json.dumps({"error": "old failure", "source_sha256": None}), encoding="utf-8")
    return P, None


_STATES = [_state_merge_report_error, _state_merge_report_missing, _state_director_report_error]


@pytest.mark.parametrize("make", _STATES)
def test_a_resumed_finish_that_exits_0_leaves_no_merge_or_director_blocker(tmp_path, make):
    P, beats = make(tmp_path)
    code, rep = pp.finish(P, force=True)
    assert code == 0, rep.get("error")
    assert _blockers(P) == []
    if beats is not None:                                         # approved beats are never re-merged or renumbered
        assert json.loads((P / "beats.json").read_text(encoding="utf-8")) == beats
        mrep = json.loads((P / beat_merge.REPORT_NAME).read_text(encoding="utf-8"))
        assert mrep["state"] == "resumed" and mrep["beats_after"] == len(beats) and "error" not in mrep
        assert mrep["merges_by_type"]["silent_chain"] + mrep["merges_by_type"]["business_line"] >= 1


def test_every_exit_0_of_finish_has_no_blocker_over_the_three_probe_states(tmp_path):
    for i, make in enumerate(_STATES):
        (tmp_path / f"s{i}").mkdir()
        P, _ = make(tmp_path / f"s{i}")
        code, rep = pp.finish(P, force=True)
        assert code == 0 and _blockers(P) == [], (make.__name__, rep.get("error"), _blockers(P))


def test_a_failed_director_resume_rebuild_keeps_exit_5(tmp_path, monkeypatch):
    P, _ = _state_director_report_error(tmp_path)
    monkeypatch.setattr(dw, "run_director_pass", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    code, rep = pp.finish(P, force=True)
    assert code == 5 and "boom" in rep["error"]
    assert any("DIRECTOR_PASS_FAILED" in e for e in _blockers(P))


def test_a_frozen_fill_is_kept_verbatim_from_the_previous_file_never_regenerated():
    bible = _bible(muse_request_10s=True, director_pass=True)
    src = _movie()
    first = dw.direct(bible, src, {})
    fill = next(b for b in first["beats"] if (b.get("director_pass") or {}).get("inserted"))
    prev = json.loads(json.dumps(first["beats"]))
    for b in prev:
        if b["beat_id"] == fill["beat_id"]:
            b["action_summary"] = "Approved silent composition."
    second = dw.direct(bible, src, {fill["beat_id"]: "still drawn"}, prev)
    got = next(b for b in second["beats"] if b["beat_id"] == fill["beat_id"])
    assert got == next(b for b in prev if b["beat_id"] == fill["beat_id"])
    # an unfrozen fill is regenerated as before
    third = dw.direct(bible, src, {}, prev)
    assert next(b for b in third["beats"] if b["beat_id"] == fill["beat_id"])["action_summary"] != \
        "Approved silent composition."


def test_restage_red_without_a_character_never_tightens_when_not_allowed():
    bible, beat, manifest, _ = _red("Extreme Wide Shot")
    beat["characters_present"] = []
    beat["speaker"] = None
    beat["action_summary"] = "A machine pours water into a cup."
    beat["opening_state"] = "The machine stands still."
    manifest = {"shots": [{"shot_id": "S001", "beat_id": "B001", **beat}]}
    ratings = pp.rate_manifest(manifest, bible)
    assert ratings["S001"]["level"] == "RED"
    legacy = json.loads(json.dumps(beat))
    pp.restage_red([legacy], manifest, ratings, bible, False)
    assert legacy["framing"] == "Wide Shot"                       # flag-off behaviour is unchanged
    log = pp.restage_red([beat], manifest, ratings, bible, False, allow_tighten=False)
    assert log and beat["framing"] == "Extreme Wide Shot"


def test_listener_side_and_props_part_of_a_string_contract():
    from muse_studio.core import director_pass as dpass
    assert dpass._listener_anchor({"listener_side": "screen-left"}).get("side") == "left"
    mode = dpass._contract_mode({"contract": "Anna -> Ivan; listener VISIBLE; gaze axis; props phone on desk"})
    assert "phone" not in mode
    assert "phone" in dpass._contract_mode({"contract": "Anna -> Ivan; on the phone; listener OFF_FRAME"})


def test_no_source_file_carries_a_control_character():
    root = Path(pp.__file__).resolve().parents[1]
    bad = []
    for path in root.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if any(c in text for c in "\x07\x08\x0c"):
            bad.append(str(path.relative_to(root)))
    assert bad == []
