"""G4: offline framing and pose-aware identity, with immutable-base flag-off byte parity."""
import json
import math
import subprocess
import sys
import types
from pathlib import Path

import pytest

from studio_face import face_identity as fi, take_drift as td
from studio_face.design_exempt import gap_g4_enabled
from muse_studio.core import take_review as tr

BASE = "7e5bfa182d95f7d7a0ed595e92a047239b1f0b11"
ROOT = Path(__file__).resolve().parents[1]
ON = {"world_rules": {"gap_g4_v1": True}}


@pytest.fixture(scope="module")
def legacy():
    out = {}
    for name in ("take_drift", "face_identity", "take_review"):
        package = "muse_studio.core" if name == "take_review" else "studio_face"
        path = f"src/{package.replace('.', '/')}/{name}.py"
        source = subprocess.run(["git", "show", f"{BASE}:{path}"], cwd=ROOT, capture_output=True, check=True).stdout
        mod = types.ModuleType(f"{package}._g4_base_{name}")
        mod.__package__, mod.__file__ = package, str(ROOT / path)
        sys.modules[mod.__name__] = mod
        exec(compile(source, mod.__file__, "exec"), mod.__dict__)
        out[name] = mod
    yield out
    for mod in out.values():
        sys.modules.pop(mod.__name__, None)


def blob(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False).encode()


def samples(step=3.0, relative=1.0):
    return [{"t": i * .5, "scale": relative, "p50": 55, "dark": .3,
             **({"absolute_hr": td._centre(step)} if i in (0, 3, 5) else {})} for i in range(6)]


def track(cos, yaw=.7, profile_cos=None, hr=.3):
    return dict(tracks={"lead": [(i * .5, a, None) for i, a in enumerate(cos)]}, lead="lead",
                heights={"lead": [[i * .5, hr] for i in range(len(cos))]},
                profiles={"lead": [[i * .5, yaw, profile_cos] for i in range(len(cos))]}, gap_g4_v1=True)


@pytest.mark.parametrize("flag", [None, False, "true", "false", 1, 0, {}, []])
def test_flag_off_bytes_for_existing_fixtures(legacy, flag, tmp_path):
    assert not gap_g4_enabled({"world_rules": {"gap_g4_v1": flag}})
    from muse_studio.tests.test_take_drift_take_v1 import _samples, _s510_scales, ECU
    for scales in ([1.] * 20, _s510_scales(), [1 + i * .2 for i in range(20)]):
        for gate in (td.ANALYSIS_VERSION, td.CRAFT_VERSION):
            shot = {**ECU, "take_drift_gate": gate, "world_rules": {"gap_g4_v1": flag}}
            args = shot, _samples(scales), (2., 8.), {"p50": 50.}
            assert blob(td.judge(*args)) == blob(legacy["take_drift"].judge(*args))
    old = legacy["face_identity"]
    for vals in ([.8] * 6, [.3] * 6, [.8, .8, .3, .3, .3, .3], [None] * 6):
        kw = track(vals)
        kw.pop("profiles")
        kw.pop("gap_g4_v1")
        got = fi.judge_take(**kw, gap_g4_v1=flag)
        assert blob(got) == blob(old.judge_take(**kw))
        assert blob(fi.rejudge(got, needed_s=2., from_s=.5)) == blob(old.rejudge(got, needed_s=2., from_s=.5))
    shot = {"characters_present": ["lead"], "framing": "Medium Shot"}
    chars = [{"id": "lead", "anchor_image": "lead.png"}]
    (tmp_path / "lead.png").write_bytes(b"fixture")
    assert blob(fi.build_context(shot, chars, tmp_path, lead="lead", gap_g4_v1=flag)) == blob(old.build_context(shot, chars, tmp_path, lead="lead"))
    emb = [.35, math.sqrt(1. - .35 ** 2)]
    args = dict(refs={"lead": [[1., 0.]]}, frames_fn=lambda *a: [(i * .5, None) for i in range(6)],
                faces_fn=lambda f: [{"hr": .3, "score": .99, "emb": emb, "box": (50., 50., 30.), "yaw": .7}])
    ctx = {"lead": "lead", "gap_g4_v1": flag}
    assert blob(fi.run_gate(Path("fake"), ctx, **args)) == blob(old.run_gate(Path("fake"), ctx, **args))
    from muse_studio.tests.test_take_review_v1 import _record, LOST
    for rec in (_record(), _record(**LOST), _record(status="FAIL")):
        assert tr.hold_reason(rec) == legacy["take_review"].hold_reason(rec)


def test_json_true_enables_g4():
    assert gap_g4_enabled(ON)


def test_reported_bugs_reproduce_at_immutable_base(legacy):
    assert legacy["take_drift"].judge({"framing": "Medium Shot", **ON}, samples(5.), (0., 3.), None)["status"] == "PASS"
    kw = track([.35] * 6)
    kw.pop("profiles")
    kw.pop("gap_g4_v1")
    assert legacy["face_identity"].judge_take(**kw)["status"] == "REJECT"


@pytest.mark.parametrize("step,status,warn", [(3., "PASS", False), (4., "PASS", True), (4.5, "PASS", True),
                                              (5., "FAIL", False), (1., "FAIL", False)])
def test_absolute_wrong_from_frame_one(step, status, warn):
    r = td.judge({"framing": "Medium Shot", **ON}, samples(step), (0., 3.), None)
    assert r["status"] == status
    assert r["items"]["absolute_size"]["planned_step"] == 3.
    assert len(r["items"]["absolute_size"]["samples"]) == 3
    assert bool(r.get("warnings")) is warn
    if status == "FAIL":
        assert r["reasons"] == [td.SIZE_CODE]
        assert "absolute framing" in td.defect_text(r)[0]


def test_frame_one_cannot_be_diluted_or_trimmed_away():
    ss = samples()
    ss[0]["absolute_hr"] = td._centre(5.)
    r = td.judge({"framing": "Medium Shot", **ON}, ss, (1., 3.), None)
    assert r["status"] == "FAIL"


def test_missing_subject_and_missing_absolute_evidence_are_unchecked():
    for missing in (True, False):
        ss = samples()
        for s in ss:
            if "absolute_hr" in s:
                if missing:
                    s["absolute_hr"] = None
                else:
                    del s["absolute_hr"]
        r = td.judge({"framing": "Medium Shot", **ON}, ss, (0., 3.), {"p50": 55})
        assert td.unchecked_reason(r).startswith("absolute framing:")


def test_planned_move_still_checks_opening_size():
    ss = samples(5.)
    shot = {"framing": "Medium Shot", "camera_motion": "push-in", **ON}
    assert td.judge(shot, ss, (0., 3.), None)["status"] == "FAIL"
    ss[0]["absolute_hr"] = td._centre(3.)
    assert td.judge(shot, ss, (0., 3.), None)["status"] == "PASS"


def test_real_analysis_adds_only_three_measurements_and_off_does_not_detect(monkeypatch):
    frames = [(i * .5, i) for i in range(6)]
    monkeypatch.setattr(td, "read_frames", lambda *a, **k: frames)
    monkeypatch.setattr(td, "chain_scales", lambda fs: [{"t": t, "scale": 1.} for t, _ in fs])
    calls = []
    fn = lambda im: calls.append(im) or .25
    assert all("absolute_hr" not in s for s in td.analyse_clip(Path("fake"), size_fn=fn))
    assert calls == []
    r = td.analyse_clip(Path("fake"), absolute=True, size_fn=fn)
    assert calls == [0, 3, 5]
    assert [s["absolute_hr"] for s in r if "absolute_hr" in s] == [.25] * 3


def test_detector_failure_is_unchecked(monkeypatch):
    monkeypatch.setattr(td, "read_frames", lambda *a, **k: [(i * .5, i) for i in range(6)])
    monkeypatch.setattr(td, "chain_scales", lambda fs: [{"t": t, "scale": 1., "p50": 55., "dark": .3} for t, _ in fs])
    def broken(im):
        raise OSError("models missing")
    ss = td.analyse_clip(Path("fake"), absolute=True, size_fn=broken)
    assert "no subject" in td.unchecked_reason(td.judge({"framing": "Medium Shot", **ON}, ss, None, None))


@pytest.mark.parametrize("cos", [.27, .35, .44])
def test_profile_compares_to_view_references(cos):
    r = fi.judge_take(**track([cos] * 6, profile_cos=.8))
    assert r["status"] == fi.PASS and not r.get("review_required")
    assert fi.rejudge(r, from_s=.5, needed_s=2.)["status"] == fi.PASS


def test_profile_reference_failure_keeps_threshold():
    r = fi.judge_take(**track([.35] * 6, profile_cos=.4499))
    assert r["status"] == fi.REJECT
    assert r["characters"]["lead"]["min_sim"] == fi.FACE_ID_MIN == .45


@pytest.mark.parametrize("advisory", [None, ["lead"]])
@pytest.mark.parametrize("cos", [.35, .9])
def test_profile_without_view_refs_warns_and_holds_even_with_other_pass(advisory, cos):
    kw = track([cos] * 6)
    kw["tracks"]["other"] = [(i * .5, .9, None) for i in range(6)]
    r = fi.judge_take(**kw, advisory=advisory)
    assert r["status"] == "UNVERIFIED_PROFILE" and r["review_required"] is True
    assert r["warnings"][0].startswith("UNVERIFIED_PROFILE: lead:")
    assert r["reject_characters"] == []
    assert fi.rejudge(r, from_s=.5, needed_s=2.)["status"] == "UNVERIFIED_PROFILE"


def test_frontal_wrong_face_still_rejects_even_with_profile_refs_and_design_exemption():
    kw = track([.35] * 6, yaw=0., profile_cos=.9)
    assert fi.judge_take(**kw, unverified={"lead": "turned away"})["status"] == fi.REJECT


def test_mixed_front_and_profile_windows_cannot_hide_frontal_failure():
    kw = track([.3, .3, .35, .35, .35, .35], profile_cos=.9)
    kw["profiles"]["lead"][:2] = [[0., 0., .9], [.5, 0., .9]]
    r = fi.judge_take(**kw)
    assert r["status"] == fi.REJECT
    assert fi.rejudge(r, from_s=1., needed_s=3.)["status"] == fi.PASS


def test_small_face_uses_profile_refs_under_existing_small_face_rule():
    kw = track([.35] * 6, yaw=0., profile_cos=.8, hr=.09)
    assert fi.judge_take(**kw, kf_cos={"lead": .8})["status"] == fi.PASS
    kw["profiles"]["lead"] = [[i * .5, 0., .44] for i in range(6)]
    assert fi.judge_take(**kw, kf_cos={"lead": .8})["status"] == fi.REJECT
    kw["profiles"]["lead"] = []
    assert fi.judge_take(**kw, kf_cos={"lead": .8})["status"] == "UNVERIFIED_PROFILE"
    assert fi.judge_take(**kw, kf_cos={"lead": .4})["status"] == fi.REJECT


def test_trimmed_profile_does_not_hold_frontal_kept_span():
    kw = track([.35, .35, .8, .8, .8, .8])
    kw["profiles"]["lead"][2:] = [[i * .5, 0., None] for i in range(2, 6)]
    r = fi.judge_take(**kw)
    assert r["status"] == "UNVERIFIED_PROFILE"
    assert fi.rejudge(r, from_s=1., needed_s=3.)["status"] == fi.PASS


def test_context_discovers_and_hashes_profile_pack_only_when_on(tmp_path):
    chars = [{"id": "lead", "anchor_image": "lead.png", "turnaround_images": {"profile_left": "side.png"}}]
    for name in ("lead.png", "side.png", "lead__three_quarter_right.png"):
        (tmp_path / name).write_bytes(name.encode())
    shot = {"characters_present": ["lead"]}
    off = fi.build_context(shot, chars, tmp_path, lead="lead")
    on = fi.build_context(shot, chars, tmp_path, lead="lead", gap_g4_v1=True)
    assert "profile_anchors" not in off
    assert on["gate"] == off["gate"] + fi.G4_SUFFIX
    assert {Path(p).name for p, sha in on["profile_anchors"]["lead"] if sha} == {"side.png", "lead__three_quarter_right.png"}
    (tmp_path / "side.png").write_bytes(b"new")
    assert blob(on) != blob(fi.build_context(shot, chars, tmp_path, lead="lead", gap_g4_v1=True))


def test_run_gate_measures_yaw_and_profile_similarity_offline():
    emb = [.35, math.sqrt(1. - .35 ** 2)]
    face = {"hr": .3, "score": .99, "emb": emb, "box": (50., 50., 30.),
            "yaw": fi.yaw_ratio([0., 0., 10., 0., 12., 0.])}
    args = dict(refs={"lead": [[1., 0.]]}, frames_fn=lambda *a: [(i * .5, None) for i in range(6)],
                faces_fn=lambda f: [face])
    ctx = {"lead": "lead", "gap_g4_v1": True}
    assert fi.run_gate(Path("fake"), ctx, profile_refs={"lead": [emb]}, **args)["status"] == fi.PASS
    assert fi.run_gate(Path("fake"), ctx, profile_refs={}, **args)["status"] == "UNVERIFIED_PROFILE"
    assert fi.run_gate(Path("fake"), {"lead": "lead"}, **args)["status"] == fi.REJECT


def test_profile_reference_names_the_lead_before_first_assignment_or_reacquisition():
    emb = [.2, math.sqrt(.96)]
    face = {"hr": .3, "score": .99, "emb": emb, "box": (50., 50., 30.), "yaw": .7}
    refs = {"lead": [[1., 0.]], "other": [[0., 1.]]}
    profile_refs = {"lead": [emb], "other": [[-1., 0.]]}
    frames = [(i * .5, None if 2 <= i <= 4 else face) for i in range(9)]
    r = fi.run_gate(Path("fake"), {"lead": "lead", "gap_g4_v1": True}, refs=refs, profile_refs=profile_refs,
                    frames_fn=lambda *a: frames, faces_fn=lambda f: [f] if f else [])
    assert r["status"] == fi.PASS and r["reject_characters"] == []
    assert r["characters"]["lead"]["status"] == fi.PASS
    assert r["characters"]["lead"]["samples"][0][1] == .2


def test_take_review_surfaces_profile_and_requires_a_bound_verdict(tmp_path):
    assert tr.enabled(ON)
    clip = tmp_path / "take.mp4"
    clip.write_bytes(b"fixture")
    face = fi.judge_take(**track([.35] * 6))
    record = {"metrics": {"face_identity": face, "trim_window": {"trim_in_s": 0., "trim_out_s": 3.},
                          "take_drift": {"version": td.G4_VERSION, "status": "PASS", "window": [0., 3.]}}}
    manifest, clips, reports = {"shots": [{"shot_id": "S1"}]}, {"S1": clip}, {"S1": record}
    assert tr.hold_reason(record).startswith("UNVERIFIED_PROFILE:")
    assert tr.build(tmp_path, manifest, clips, reports)["shots"]["S1"]["verdict"] == ""
    assert tr.check(tmp_path, manifest, clips, reports)["S1"]["status"] == "PENDING"
    facts = tr.held_takes(manifest, clips, reports)["S1"]
    stale = {**facts, "verdict": "PASS", "reviewer": "agent:old", "evidence": "drift looked fine"}
    stale.pop("review_scope")
    (tmp_path / tr.VERDICT_FILE).write_text(json.dumps({"shots": {"S1": stale}}))
    assert tr.check(tmp_path, manifest, clips, reports)["S1"]["status"] == "STALE"
    assert tr.build(tmp_path, manifest, clips, reports)["shots"]["S1"]["verdict"] == ""
    with pytest.raises(ValueError, match="human reviewer"):
        tr.record(tmp_path, manifest, clips, reports, "S1", "PASS", "face at 0..3s", "agent:test")
    tr.record(tmp_path, manifest, clips, reports, "S1", "PASS", "face at 0..3s", "human:test")
    assert tr.check(tmp_path, manifest, clips, reports)["S1"]["status"] == "PASS"
    clip.write_bytes(b"changed")
    assert tr.check(tmp_path, manifest, clips, reports)["S1"]["status"] == "STALE"
    record["metrics"].pop("face_identity")
    assert tr.hold_reason(record) == ""


def test_partial_absolute_measurements_cannot_pass_silently():
    ss = samples()
    del ss[0]["absolute_hr"]
    assert td.unchecked_reason(td.judge({"framing": "Medium Shot", **ON}, ss, None, None))


# --- wiring: CLI keys and project flag reader (coordinator follow-up to the Codex core) ---

def test_wiring_take_drift_key_carries_g4_version_only_when_flag_on():
    from muse_studio import cli
    gate = {"take_drift_gate_v1": True}
    assert cli._take_drift_key({"world_rules": dict(gate)}) == td.ANALYSIS_VERSION
    assert cli._take_drift_key({"world_rules": {**gate, "craft_s2_v1": True}}) == td.CRAFT_VERSION
    assert cli._take_drift_key({"world_rules": {**gate, "gap_g4_v1": True}}) == td.G4_VERSION
    assert cli._take_drift_key({"world_rules": {**gate, "gap_g4_v1": True, "craft_s2_v1": True}}) == td.G4_CRAFT_VERSION
    assert cli._take_drift_key({"world_rules": {**gate, "gap_g4_v1": "true"}}) == td.ANALYSIS_VERSION
    assert cli._take_drift_key({"world_rules": {"gap_g4_v1": True}}) == td.G4_VERSION   # Codex r1 Medium 3
    assert cli._take_drift_key({"world_rules": {"gap_g4_v1": True, "craft_s2_v1": True}}) == td.G4_CRAFT_VERSION
    assert cli._take_drift_key({"world_rules": {}}) is None
    assert td.absolute_enabled({"take_drift_gate": td.G4_VERSION})
    assert not td.absolute_enabled({"take_drift_gate": td.ANALYSIS_VERSION})


def test_wiring_project_flag_reader(tmp_path):
    assert fi.gap_g4_for_project(tmp_path) is False
    (tmp_path / "story_bible.json").write_text(json.dumps({"world_rules": {"gap_g4_v1": True}}), encoding="utf-8")
    assert fi.gap_g4_for_project(tmp_path) is True
    bad = tmp_path / "bad"   # own folder: the reader caches by (path, mtime_ns)
    bad.mkdir()
    (bad / "story_bible.json").write_text("{not json", encoding="utf-8")
    assert fi.gap_g4_for_project(bad) is False


# --- Codex review r1 fixes ---

def test_r1_high1_interleaved_profile_scores_cannot_outvote_wrong_frontal_samples():
    kw = track([.3, .35, .3, .35, .35, .35], profile_cos=.9)
    kw["profiles"]["lead"][0] = [0., 0., .9]
    kw["profiles"]["lead"][2] = [1., 0., .9]
    r = fi.judge_take(**kw)
    assert r["status"] == fi.REJECT


def test_r1_high2_pre_g4_records_are_held_when_g4_is_on(tmp_path):
    clip = tmp_path / "take.mp4"
    clip.write_bytes(b"fixture")
    old_face = {"status": "PASS", "characters": {"lead": {"status": "PASS"}}}
    rec = {"metrics": {"face_identity": old_face, "trim_window": {"trim_in_s": 0., "trim_out_s": 3.},
                       "take_drift": {"version": td.ANALYSIS_VERSION, "status": "PASS", "window": [0., 3.]}}}
    assert tr.hold_reason(rec) == ""                       # flag OFF: unchanged
    assert "gap_g4_v1" in tr.hold_reason(rec, g4=True)     # pre-G4 face record
    g4_face = {**old_face, "gap_g4_v1": True, "gap_g4_version": fi.G4_JUDGE_VERSION}
    rec2 = {"metrics": {**rec["metrics"], "face_identity": g4_face}}
    assert "absolute size" in tr.hold_reason(rec2, g4=True)  # pre-G4 drift version
    rec3 = {"metrics": {**rec2["metrics"], "take_drift": {**rec["metrics"]["take_drift"], "version": td.G4_VERSION}}}
    assert tr.hold_reason(rec3, g4=True) == ""
    manifest, clips, reports = {"shots": [{"shot_id": "S1"}]}, {"S1": clip}, {"S1": rec}
    assert tr.check(tmp_path, manifest, clips, reports) == {}
    (tmp_path / "story_bible.json").write_text(json.dumps({"world_rules": {"gap_g4_v1": True}}), encoding="utf-8")
    assert tr.check(tmp_path, manifest, clips, reports)["S1"]["status"] == "PENDING"


# --- Codex review r2 fixes ---

def test_r2_high1_records_judged_by_older_g4_logic_are_re_audited(tmp_path):
    from muse_studio import cli
    chars = [{"id": "lead", "anchor_image": "lead.png"}]
    (tmp_path / "lead.png").write_bytes(b"lead")
    shot = {"shot_id": "S1", "characters_present": ["lead"]}
    off = fi.build_context(shot, chars, tmp_path, lead="lead")
    on = fi.build_context(shot, chars, tmp_path, lead="lead", gap_g4_v1=True)
    assert off["gate"] == fi.GATE_VERSION and "gap_g4_v1" not in off            # flag OFF: unchanged
    pre_fix = {**on, "gate": fi.GATE_VERSION + "+gap_g4_v1"}                   # the 5587ec7d G4 block
    key = lambda ctx: cli._qc_cache_key("c" * 64, {**shot, "face_gate": ctx}, "fp", 1.)
    assert key(on) != key(pre_fix)          # the QC cache no longer reuses a record judged by the old G4 logic
    # the frontal .30 / profile .90 case: the current G4 result is stamped; an unstamped G4 PASS is held for re-audit
    kw = track([.3, .35, .3, .35, .35, .35], profile_cos=.9)
    kw["profiles"]["lead"][0] = [0., 0., .9]
    kw["profiles"]["lead"][2] = [1., 0., .9]
    r = fi.judge_take(**kw)
    assert r["status"] == fi.REJECT and r["gap_g4_version"] == fi.G4_JUDGE_VERSION
    assert fi.rejudge(r, needed_s=3.)["gap_g4_version"] == fi.G4_JUDGE_VERSION
    assert "gap_g4_version" not in fi.judge_take(**{**kw, "gap_g4_v1": False})
    stale = {"status": "PASS", "gap_g4_v1": True, "characters": {"lead": {"status": "PASS"}}}
    rec = {"metrics": {"face_identity": stale, "trim_window": {"trim_in_s": 0., "trim_out_s": 3.},
                       "take_drift": {"version": td.G4_VERSION, "status": "PASS", "window": [0., 3.]}}}
    assert "run qc-audit again" in tr.hold_reason(rec, g4=True)
    assert tr.hold_reason(rec) == ""                                           # flag OFF: unchanged


def test_r2_high2_review_recorded_before_g4_goes_stale(tmp_path):
    clip = tmp_path / "take.mp4"
    clip.write_bytes(b"fixture")
    rec = {"metrics": {"trim_window": {"trim_in_s": 0., "trim_out_s": 3.}}}     # no take-drift record: held either way
    manifest, clips, reports = {"shots": [{"shot_id": "S1"}]}, {"S1": clip}, {"S1": rec}
    tr.record(tmp_path, manifest, clips, reports, "S1", "PASS", "take.mp4 0-3s same face", "agent:test")
    st = tr.check(tmp_path, manifest, clips, reports)
    assert st["S1"]["status"] == "PASS" and tr.blocking(st) == []
    assert "gap_g4_review" not in (tmp_path / tr.VERDICT_FILE).read_text(encoding="utf-8")   # flag OFF: no new key
    (tmp_path / "story_bible.json").write_text(json.dumps({"world_rules": {"gap_g4_v1": True}}), encoding="utf-8")
    st = tr.check(tmp_path, manifest, clips, reports)
    assert st["S1"]["status"] == "STALE" and tr.blocking(st) == ["S1"]
    data = tr.build(tmp_path, manifest, clips, reports)
    assert data["shots"]["S1"]["verdict"] == "" and data["shots"]["S1"]["stale_verdict"]["verdict"] == "PASS"
    assert tr.check(tmp_path, manifest, clips, reports)["S1"]["status"] == "STALE"
    row = tr.record(tmp_path, manifest, clips, reports, "S1", "PASS", "take.mp4 0-3s same face", "agent:test")
    assert row["gap_g4_review"] == fi.G4_JUDGE_VERSION
    assert tr.check(tmp_path, manifest, clips, reports)["S1"]["status"] == "PASS"
