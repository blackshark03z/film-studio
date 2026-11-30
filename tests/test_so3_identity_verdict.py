"""SO3 identity verdict (identity_v1): multi-reference anchor + quality-filtered samples; an unmeasurable face is
IDENTITY_INCONCLUSIVE (held for a signed judge verdict), a measurable drift stays REJECT. Flag OFF and non-Muse routes
are byte-identical to the base. Mocked embedder / synthetic clips only: no provider, no film files, no sends."""
import json
import math
import subprocess
import sys
import types
from pathlib import Path

import pytest

from studio_face import face_identity as fi

BASE = "3f2731fb"   # branch base of WP SO3 (before identity_v1)
ROOT = Path(__file__).resolve().parents[1]
ANCHOR = [1.0, 0.0]


def vec(sim):
    return [sim, math.sqrt(max(0.0, 1.0 - sim * sim))]


def blob(v):
    return json.dumps(v, sort_keys=True, ensure_ascii=False, default=str).encode()


@pytest.fixture(scope="module")
def legacy():
    path = "src/studio_face/face_identity.py"
    src = subprocess.run(["git", "show", f"{BASE}:{path}"], cwd=ROOT, capture_output=True, check=True).stdout
    mod = types.ModuleType("studio_face._so3_base_face_identity")
    mod.__package__, mod.__file__ = "studio_face", str(ROOT / path)
    sys.modules[mod.__name__] = mod
    exec(compile(src, mod.__file__, "exec"), mod.__dict__)
    yield mod
    sys.modules.pop(mod.__name__, None)


def face(sim, *, hr=0.3, score=0.9, sharp=50.0, yaw=0.0):
    return {"hr": hr, "score": score, "emb": vec(sim), "box": (50.0, 50.0, 30.0), "yaw": yaw, "sharpness": sharp}


def frames(sims):
    return [(0.25 + 0.5 * i, s) for i, s in enumerate(sims)]


def gate(sims, ctx, *, faces=None, still_faces=None, needed_s=None):
    """run_gate on mocked frames: a frame is a similarity (or a face dict, or None for no face)."""
    def faces_fn(f):
        if f is None:
            return []
        return [f] if isinstance(f, dict) else [(faces or face)(f)]
    return fi.run_gate(Path("fake.mp4"), ctx, needed_s=needed_s, frames_fn=lambda c, st: frames(sims),
                       faces_fn=faces_fn, refs={"CHAR_A": [ANCHOR]}, still_faces_fn=still_faces)


def on_ctx(**extra):
    return {"lead": "CHAR_A", "identity_verdict_v1": True, "identity_stills": {}, "yaw_free": {"CHAR_A": False},
            **extra}


# ---- invariant 1: a measurable drift keeps REJECT (cf766f4b fixtures replayed with the flag ON) -------------------------
@pytest.mark.parametrize("sims", [
    [0.7, 0.68, 0.7, 0.3, 0.28, 0.31, 0.3, 0.29],          # mid-take drift
    [0.30, 0.34, 0.31, 0.33, 0.29, 0.32],                  # off identity from the start (median)
    [0.7] * 7 + [0.3] * 3,                                 # late drift, whole take judged
])
def test_measurable_drift_rejects_with_flag_on(sims):
    old = gate(sims, {"lead": "CHAR_A"})
    new = gate(sims, on_ctx())
    assert old["status"] == "REJECT"
    assert new["status"] == "REJECT" and new["identity_v1"] is True and new["reject_characters"] == ["CHAR_A"]
    assert fi.defect_message(new).startswith("DEFECT_FACE_IDENTITY_DRIFT")


def test_late_drift_after_needed_is_still_a_trim_hint_not_a_pass_of_the_drift():
    sims = [0.7] * 7 + [0.3] * 3
    r = gate(sims, on_ctx(), needed_s=3.5)
    assert r["status"] == "PASS" and r["suggested_trim_out_s"] == 3.75
    assert gate(sims, on_ctx(), needed_s=4.5)["status"] == "REJECT"


def test_steady_match_passes_with_flag_on():
    r = gate([0.7] * 8, on_ctx())
    assert r["status"] == "PASS" and r["characters"]["CHAR_A"]["quality_samples"] == 8


# ---- test 13: below the measurable floor -> INCONCLUSIVE, never PASS and never REJECT ---------------------------------
@pytest.mark.parametrize("bad", [dict(sharp=5.0), dict(score=0.7), dict(hr=0.08), dict(yaw=0.8), dict(sharp=None)])
def test_unmeasurable_faces_are_identity_inconclusive(bad):
    sims = [0.3] * 8                                       # low similarity, but on faces the gate cannot measure
    r = gate(sims, on_ctx(), faces=lambda s: face(s, **bad))
    assert r["status"] == "IDENTITY_INCONCLUSIVE" and r["identity_inconclusive_characters"] == ["CHAR_A"]
    msg = fi.inconclusive_message(r)
    assert msg.startswith("DEFECT_IDENTITY_INCONCLUSIVE") and "signed judge verdict" in msg


def test_two_quality_samples_are_not_enough_three_are():
    def mixed(n_good):
        return lambda s: face(s, sharp=50.0 if mixed.i.__next__() < n_good else 5.0)
    for n, want in ((2, "IDENTITY_INCONCLUSIVE"), (3, "PASS")):
        mixed.i = iter(range(100))
        assert gate([0.7] * 8, on_ctx(), faces=mixed(n))["status"] == want


def test_profile_yaw_counts_when_the_character_has_profile_refs():
    sims = [0.7] * 6
    turned = lambda s: face(s, yaw=0.8)   # noqa: E731
    assert gate(sims, on_ctx(), faces=turned)["status"] == "IDENTITY_INCONCLUSIVE"
    assert gate(sims, on_ctx(yaw_free={"CHAR_A": True}), faces=turned)["status"] == "PASS"


def test_g4_and_identity_v1_both_on_identity_v1_governs():
    r = gate([0.7] * 6, on_ctx(gap_g4_v1=True), faces=lambda s: face(s, yaw=0.8))
    assert r["status"] == "IDENTITY_INCONCLUSIVE"         # never UNVERIFIED_PROFILE
    assert gate([0.3] * 6, on_ctx(gap_g4_v1=True))["status"] == "REJECT"


def test_rejudge_keeps_the_identity_v1_verdict_on_the_kept_window():
    r = gate([0.7, 0.7, 0.7, 0.7, 0.3, 0.3, 0.3, 0.3], on_ctx())
    assert r["status"] == "REJECT"
    head = fi.rejudge(r, needed_s=2.0, from_s=0.0)
    assert head["status"] == "PASS" and head["identity_v1"] is True
    tail = fi.rejudge(r, needed_s=4.0, from_s=3.0)
    assert tail["status"] == "IDENTITY_INCONCLUSIVE"       # 2 samples in [3, 4): not measurable


# ---- multi-reference anchor --------------------------------------------------------------------------------------------
def test_stills_join_the_reference_set_only_when_they_match_the_portrait(tmp_path):
    good, off, chained = tmp_path / "KF_S1.png", tmp_path / "KF_S2.png", tmp_path / "chain" / "S3_first.png"
    chained.parent.mkdir()
    for p in (good, off, chained):
        p.write_bytes(p.name.encode())
    by_name = {"KF_S1.png": [face(0.6)], "KF_S2.png": [face(0.2)], "S3_first.png": [face(0.9)]}
    shot = {"shot_id": "S1", "characters_present": ["CHAR_A"]}
    chars = [{"id": "CHAR_A", "anchor_image": "a.png"}]
    (tmp_path / "a.png").write_bytes(b"anchor")
    ctx = fi.build_context(shot, chars, tmp_path, lead="CHAR_A", identity_v1=True,
                           still_candidates={"CHAR_A": [str(good), str(off), str(chained), str(tmp_path / "gone.png")]})
    assert [Path(p).name for p, _ in ctx["identity_stills"]["CHAR_A"]] == ["KF_S1.png", "KF_S2.png"]
    # a frame at 0.40 to the portrait (a REJECT against the portrait alone) that matches the approved still (0.97)
    f = {"hr": 0.3, "score": 0.9, "emb": vec(0.40), "box": (50.0, 50.0, 30.0), "yaw": 0.0, "sharpness": 50.0}
    kw = dict(frames_fn=lambda c, st: [(0.25 + 0.5 * i, f) for i in range(6)], faces_fn=lambda fr: [fr],
              refs={"CHAR_A": [ANCHOR]})
    assert fi.run_gate(Path("fake.mp4"), {"lead": "CHAR_A"}, **kw)["status"] == "REJECT"
    r = fi.run_gate(Path("fake.mp4"), ctx, still_faces_fn=lambda path, sha: by_name[Path(path).name], **kw)
    log = r["identity_refs"]["CHAR_A"]
    assert [n for n, _ in log["stills_accepted"]] == ["KF_S1.png"]
    assert [(n, why) for n, why, _ in log["stills_rejected"]] == [("KF_S2.png", "LOW_COS")]
    assert r["status"] == "PASS" and r["characters"]["CHAR_A"]["median"] > 0.9


def test_gate_version_carries_the_suffix_and_a_ref_set_hash_only_when_on(tmp_path, legacy):
    shot = {"shot_id": "S1", "characters_present": ["CHAR_A"]}
    chars = [{"id": "CHAR_A", "anchor_image": "a.png"}]
    (tmp_path / "a.png").write_bytes(b"anchor")
    still = tmp_path / "KF_S1.png"
    still.write_bytes(b"one")
    off = fi.build_context(shot, chars, tmp_path, lead="CHAR_A")
    assert blob(off) == blob(legacy.build_context(shot, chars, tmp_path, lead="CHAR_A"))
    on = fi.build_context(shot, chars, tmp_path, lead="CHAR_A", identity_v1=True, still_candidates={"CHAR_A": [str(still)]})
    assert on["gate"].startswith(off["gate"] + fi.IDV1_SUFFIX + "+refs:")
    still.write_bytes(b"two")                              # a changed still re-audits
    on2 = fi.build_context(shot, chars, tmp_path, lead="CHAR_A", identity_v1=True, still_candidates={"CHAR_A": [str(still)]})
    assert on2["gate"] != on["gate"]


# ---- invariant: flag OFF byte-identical to the base ---------------------------------------------------------------------
@pytest.mark.parametrize("flag", [False, None, "true", 1, {}])
def test_flag_off_is_byte_identical_to_the_base(tmp_path, legacy, flag):
    shot = {"shot_id": "S1", "characters_present": ["CHAR_A"], "framing": "Medium Shot"}
    chars = [{"id": "CHAR_A", "anchor_image": "a.png"}]
    (tmp_path / "a.png").write_bytes(b"anchor")
    assert blob(fi.build_context(shot, chars, tmp_path, lead="CHAR_A", identity_v1=flag,
                                 still_candidates={"CHAR_A": [str(tmp_path / "a.png")]})) == \
        blob(legacy.build_context(shot, chars, tmp_path, lead="CHAR_A"))
    old_faces = lambda f: [] if f is None else [{"hr": 0.3, "score": 0.9, "emb": vec(f), "box": (50., 50., 30.), "yaw": 0.0}]  # noqa: E731
    for sims in ([0.7] * 8, [0.3] * 8, [0.7, 0.7, 0.3, 0.3, 0.3, 0.3], [None] * 6, [0.7, None, 0.3, 0.3, 0.3]):
        ctx = {"lead": "CHAR_A", "identity_verdict_v1": flag}
        kw = dict(frames_fn=lambda c, st, s=sims: frames(s), faces_fn=old_faces, refs={"CHAR_A": [ANCHOR]})
        got, want = fi.run_gate(Path("f"), ctx, **kw), legacy.run_gate(Path("f"), ctx, **kw)
        assert blob(got) == blob(want)
        assert blob(fi.rejudge(got, needed_s=2.0, from_s=0.5)) == blob(legacy.rejudge(want, needed_s=2.0, from_s=0.5))


def test_kf_check_thresholds_unchanged():
    from film_pipeline.agentic import kf_check
    assert kf_check.LEAD_ID_MIN == 0.50 and kf_check.ID_MIN == 0.35
    assert fi.FACE_ID_MIN == 0.45 and fi.OTHER_ID_MIN == 0.30 and fi.GATE_VERSION == "2026-11-25.4"


# ---- route: flag ON only on this pipeline's own video route ------------------------------------------------------------
@pytest.mark.parametrize("rules,want", [
    ({"identity_verdict_v1": True}, True),
    ({"identity_verdict_v1": True, "video_provider": ""}, True),
    ({"identity_verdict_v1": True, "video_provider": "muse"}, True),
    ({"identity_verdict_v1": True, "video_provider": " Muse "}, True),
    ({"identity_verdict_v1": True, "video_provider": "flow"}, False),
    ({"identity_verdict_v1": True, "video_provider": "afp"}, False),
    ({"identity_verdict_v1": True, "video_provider": "seedance"}, False),
    ({"identity_verdict_v1": True, "video_provider": "minimax"}, False),
    ({"identity_verdict_v1": True, "video_provider": ["muse", "flow"]}, False),   # mixed route: not ours alone
    ({"identity_verdict_v1": True, "video_provider": 1}, False),
    ({"identity_verdict_v1": "true"}, False),
    ({"identity_verdict_v1": 1}, False),
    ({}, False),
])
def test_route_predicate(rules, want):
    from muse_studio import cli
    assert cli._identity_v1_on({"world_rules": rules}) is want
    assert cli._identity_v1_on(None) is False and cli._identity_v1_on({"world_rules": None}) is False


@pytest.mark.parametrize("rules", [{}, {"identity_verdict_v1": False}, {"identity_verdict_v1": True, "video_provider": "flow"},
                                   {"identity_verdict_v1": True, "video_provider": "seedance"}])
def test_qc_shot_record_is_byte_identical_when_off_or_off_route(tmp_path, monkeypatch, legacy, rules):
    """The QC cache key is the shot record: OFF / another route -> the face_gate block the base would build."""
    from muse_studio import cli
    pdir = tmp_path / "proj"
    (pdir / "assets" / "anchors").mkdir(parents=True)
    (pdir / "assets" / "anchors" / "a.png").write_bytes(b"anchor")
    kf = pdir / "assets" / "KF_S1.png"
    kf.write_bytes(b"kf")
    shot = {"shot_id": "S1", "characters_present": ["CHAR_A"], "first_frame_path": str(kf)}
    (pdir / "shots_manifest.json").write_text(json.dumps({"shots": [shot]}), encoding="utf-8")
    chars = [{"id": "CHAR_A", "anchor_image": "a.png"}]
    bible = {"world_rules": rules, "characters": chars}
    rec = cli._qc_eval_shot(shot, pdir, bible, chars, "CHAR_A", None, None, False)
    on = cli._qc_eval_shot(shot, pdir, {"world_rules": {"identity_verdict_v1": True}}, chars, "CHAR_A", None, None, False)
    base_ctx = legacy.build_context(shot, chars, fi.anchors_dir_for(shot, pdir), lead="CHAR_A")
    assert "face_gate" in rec and blob(rec["face_gate"]) == blob(base_ctx)
    assert on["face_gate"]["identity_verdict_v1"] is True and on["face_gate"]["gate"] != rec["face_gate"]["gate"]
    assert [Path(p).name for p, _ in on["face_gate"]["identity_stills"]["CHAR_A"]] == ["KF_S1.png"]


# ---- engine: IDENTITY_INCONCLUSIVE is a defect (never a PASS) ----------------------------------------------------------
@pytest.fixture
def steady_clip(tmp_path):
    from muse_studio.tests.test_v4_qc_engine import _make_panning_or_steady_clip
    clip, _ = _make_panning_or_steady_clip(tmp_path / "steady.mp4", duration_s=5.0)
    return clip


def test_engine_holds_an_inconclusive_take_and_keeps_a_drift_reject(steady_clip, monkeypatch):
    from muse_studio.core.film_qc_engine import FilmQCEngine
    script = {}
    real = fi.run_gate

    def fake(clip, c, **kw):
        return real(clip, c, frames_fn=lambda cl, st: frames(script["sims"]),
                    faces_fn=lambda f: [] if f is None else [script["face"](f)], refs={"CHAR_A": [ANCHOR]}, **kw)
    monkeypatch.setattr(fi, "run_gate", fake)
    ctx = {"anchors": {"CHAR_A": [["a.png", "sha"]]}, "keyframe": None, "lead": "CHAR_A", **on_ctx()}

    def ev(sims, mk):
        script.update(sims=sims, face=mk)
        return FilmQCEngine.evaluate_generated_clip(steady_clip, {"id": "S1", "face_gate": ctx}, min_duration_s=2.0)
    held = ev([0.3] * 10, lambda s: face(s, sharp=3.0))
    assert held["verdict"] == "REJECT" and any(d.startswith("DEFECT_IDENTITY_INCONCLUSIVE") for d in held["defects"])
    assert not any(d.startswith("DEFECT_FACE_IDENTITY_DRIFT") for d in held["defects"])
    drift = ev([0.7, 0.7] + [0.3] * 8, face)
    assert drift["verdict"] == "REJECT" and any(d.startswith("DEFECT_FACE_IDENTITY_DRIFT") for d in drift["defects"])
    ok = ev([0.7] * 10, face)
    assert ok["verdict"] == "PASS", ok["defects"]


# ---- qc-audit / promote-take / assemble input: held, never kept without a signed verdict -------------------------------
INC = "DEFECT_IDENTITY_INCONCLUSIVE: identity not measurable for CHAR_A (1 quality samples)"


def _eval(monkeypatch, defects_by_tag):
    from muse_studio.core.film_qc_engine import FilmQCEngine

    def fake(clip_path, shot_spec=None, min_duration_s=3.0, strip_output_path=None, **kw):
        tag = Path(clip_path).read_bytes()[:8].rstrip(b"\x00").decode()
        d = list(defects_by_tag.get(tag, []))
        return {"verdict": "REJECT" if d else "PASS", "defects": d,
                "metrics": {"quality_score": 50.0,
                            "trim_window": {"trim_in_s": 0.5, "trim_out_s": 4.5, "trimmed_duration_s": 4.0}}}
    monkeypatch.setattr(FilmQCEngine, "evaluate_generated_clip", staticmethod(fake))
    monkeypatch.setattr(FilmQCEngine, "get_whisper_model", classmethod(lambda cls, *a, **k: None))
    monkeypatch.setattr(FilmQCEngine, "probe_clip", staticmethod(lambda p: ({"duration": 6.0}, None)))


def _audit(proj, capsys):
    from muse_studio import cli
    from muse_studio.tests.test_review6_fixes import _audit as read
    assert cli.main(["qc-audit", str(proj)]) == 0
    capsys.readouterr()
    return read(proj)


def test_inconclusive_take_is_held_never_kept_and_is_released_only_by_a_signed_pinned_verdict(tmp_path, monkeypatch, capsys):
    from muse_studio import cli
    from muse_studio.tests.test_qc_auto_review import _two_takes
    proj, sid, c1, c2 = _two_takes(tmp_path)
    _eval(monkeypatch, {"A1": [INC], "A2": [INC]})
    rep = _audit(proj, capsys)
    assert sid not in rep["passed_clips"]                                   # never reaches assemble
    row = [r for r in rep["failed_or_missing"] if r["shot_id"] == sid][-1]
    assert row["reason"] == "IDENTITY_INCONCLUSIVE" and len(row["inconclusive_takes"]) == 2
    from film_pipeline.agentic import lane_autopilot as AP
    assert AP.shot_verdict(rep, sid)[:2] == ("FAIL", "IDENTITY_INCONCLUSIVE")
    assert cli.main(["promote-take", str(proj), sid, str(c2)]) == 1           # no verdict: no promotion
    assert json.loads(capsys.readouterr().out)["error"] == "TAKE_NOT_PASSING"
    assert cli.main(["promote-take", str(proj), sid, str(c2), "--allow-qc-reject"]) == 1   # unsigned: refused
    assert json.loads(capsys.readouterr().out)["error"] == "WHY_REQUIRED"
    assert cli.main(["promote-take", str(proj), sid, str(c2), "--allow-qc-reject",
                     "--why", "judge: same man, face turned away; kept window checked"]) == 0
    capsys.readouterr()
    rep = _audit(proj, capsys)
    rec = rep["per_shot_qc"][sid]
    assert sid in rep["passed_clips"] and rec["pin"]["identity_release"] is True
    tw = rec["metrics"]["trim_window"]
    assert (rec["pin"]["trim_in_s"], rec["pin"]["trim_out_s"]) == (0.5, 4.5) == (tw["trim_in_s"], tw["trim_out_s"])
    assert AP.shot_verdict(rep, sid)[0] == "PASS"


def test_a_real_defect_next_to_inconclusive_stays_a_qc_reject(tmp_path, monkeypatch, capsys):
    from muse_studio.tests.test_qc_auto_review import _two_takes
    proj, sid, c1, c2 = _two_takes(tmp_path)
    _eval(monkeypatch, {"A1": [INC, "DEFECT_HARD_CUT: x"], "A2": ["DEFECT_FACE_IDENTITY_DRIFT: CHAR_A"]})
    rep = _audit(proj, capsys)
    row = [r for r in rep["failed_or_missing"] if r["shot_id"] == sid][-1]
    assert row["reason"] == "QC_REJECT" and "inconclusive_takes" not in row


# ---- lane: IDENTITY_INCONCLUSIVE is FLAGGED with 0 further sends, also at the final audit ------------------------------
def test_lane_flags_an_inconclusive_take_without_a_resend(tmp_path):
    sys.path.insert(0, str(ROOT / "tests"))
    from test_s1_autopilot import World
    w = World(tmp_path, stills=(), video=("V1",), needs={})
    w.video_script["V1"] = [("IDENTITY_INCONCLUSIVE", [INC]), "PASS"]
    w.go()
    st = w.state()
    assert st["video"]["V1"]["status"] == "FLAGGED" and st["video"]["V1"]["attempts"] == 1
    assert sum(1 for s in w.sent if s["wave"]["kind"] != "stills") == 1


def test_final_audit_turning_inconclusive_flags_instead_of_resending(tmp_path):
    sys.path.insert(0, str(ROOT / "tests"))
    from test_s1_autopilot import World
    w = World(tmp_path, stills=(), video=("V1",), needs={})

    def regress(world):
        world.report["passed_clips"].pop("V1", None)
        world.report["failed_or_missing"] = [{"shot_id": "V1", "reason": "IDENTITY_INCONCLUSIVE", "defects": [INC]}]
        (world.muse / "qc_audit_report.json").write_text(json.dumps(world.report), encoding="utf-8")
    w.audit_hook = regress
    w.go()
    st = w.state()
    assert st["video"]["V1"]["status"] == "FLAGGED" and st["video"]["V1"]["reason"] == "IDENTITY_INCONCLUSIVE"
    assert sum(1 for s in w.sent if s["wave"]["kind"] != "stills") == 1
