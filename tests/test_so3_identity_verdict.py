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
def _sha256(path):
    import hashlib
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def test_only_signed_out_of_lineage_stills_are_kept(tmp_path):
    """Rule 1: signed approval record only; never the take's own keyframe, its shot lineage (S1 / S1b) or a chain
    parent / child; never a chained frame, a missing file, a bare path string or an unsigned first_frame_path."""
    names = ["KF_S2.png", "KF_S3.png", "KF_S1b.png", "KF_S4.png", "KF_S5.png", "KF_S7.png", "KF_S8.png"]
    paths = {n: tmp_path / n for n in names}
    chained = tmp_path / "chain" / "S6_first.png"
    chained.parent.mkdir()
    for f in [*paths.values(), chained]:
        f.write_bytes(f.name.encode())
    unsigned = {"KF_S3.png"}
    signed = {_sha256(f) for n, f in paths.items() if n not in unsigned} | {_sha256(chained)}
    shot = {"shot_id": "S1", "characters_present": ["CHAR_A"], "first_frame_path": str(paths["KF_S7.png"]),
            "chain": {"version": "take_chaining/1", "prev_shot_id": "S5", "decision": "CHAIN"}}
    cands = {"CHAR_A": [
        [str(paths["KF_S2.png"]), "S2", None],          # kept
        [str(paths["KF_S3.png"]), "S3", None],          # unsigned
        [str(paths["KF_S1b.png"]), "S1b", None],        # same base shot id
        [str(paths["KF_S4.png"]), "S4", "S1"],          # chain child of S1
        [str(paths["KF_S5.png"]), "S5", None],          # chain parent of S1
        [str(paths["KF_S7.png"]), "S7", None],          # the shot's own first_frame_path
        [str(chained), "S6", None],                     # cut from a take
        [str(tmp_path / "gone.png"), "S9", None],       # missing
        str(paths["KF_S8.png"]),                        # no shot id: not a candidate
    ]}
    chars = [{"id": "CHAR_A", "anchor_image": "a.png"}]
    (tmp_path / "a.png").write_bytes(b"anchor")
    ctx = fi.build_context(shot, chars, tmp_path, lead="CHAR_A", identity_v1=True, still_candidates=cands,
                           signed_stills=signed)
    assert [Path(p).name for p, _ in ctx["identity_stills"]["CHAR_A"]] == ["KF_S2.png"]
    none = fi.build_context(shot, chars, tmp_path, lead="CHAR_A", identity_v1=True, still_candidates=cands)
    assert none["identity_stills"]["CHAR_A"] == []         # no signed set -> no stills at all
    child = fi.build_context({"shot_id": "S1b", "characters_present": ["CHAR_A"]}, chars, tmp_path, lead="CHAR_A",
                             identity_v1=True, still_candidates=cands, signed_stills=signed)
    assert "KF_S1b.png" not in [Path(p).name for p, _ in child["identity_stills"]["CHAR_A"]]


def test_shot_base_and_candidates_from_the_manifest():
    assert [fi.shot_base(x) for x in ("S510b", "S510", "S014__dp_listener1", "S052b")] == ["S510", "S510", "S014", "S052"]
    shots = [{"shot_id": "S1", "characters_present": ["CHAR_A"], "first_frame_path": "kf1.png"},
             {"shot_id": "S2", "characters_present": ["CHAR_A", "CHAR_B"], "first_frame_path": "kf2.png",
              "chain": {"prev_shot_id": "S1", "decision": "CHAIN"}},
             {"shot_id": "S3", "characters_present": ["CHAR_A"], "first_frame_path": "kf3.png",
              "chain": {"prev_shot_id": "S2", "decision": "NONE"}}]
    assert fi.still_candidates_from_shots(shots) == {"CHAR_A": [["kf1.png", "S1", None], ["kf2.png", "S2", "S1"],
                                                                ["kf3.png", "S3", None]],
                                                     "CHAR_B": [["kf2.png", "S2", "S1"]],
                                                     fi.CHAIN_EDGES_KEY: [["", "S2", "S1"]]}


def test_signed_still_shas_reads_signed_still_rows_only(tmp_path):
    run = tmp_path / "films" / "f1" / "_autopilot" / "r1"
    run.mkdir(parents=True)
    rows = [{"kind": "still", "sha256": "a" * 64, "signed": "agent:tech-lead (x)"},
            {"kind": "still", "sha256": "b" * 64, "signed": ""},
            {"kind": "take", "sha256": "c" * 64, "signed": "agent:tech-lead"},
            {"kind": "still", "sha256": None, "signed": "agent:autopilot"}]
    (run / "approvals.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\nnot json\n", encoding="utf-8")
    assert fi.signed_still_shas(tmp_path / "films") == frozenset({"a" * 64})
    proj = tmp_path / "projects" / "p1"
    proj.mkdir(parents=True)
    assert fi.signed_stills_for_project(proj) == frozenset({"a" * 64})
    assert fi.signed_still_shas(tmp_path / "nope") == frozenset()


def _still_ctx(tmp_path):
    still = tmp_path / "KF_S2.png"
    still.write_bytes(b"s2")
    shot = {"shot_id": "S1", "characters_present": ["CHAR_A"]}
    chars = [{"id": "CHAR_A", "anchor_image": "a.png"}]
    (tmp_path / "a.png").write_bytes(b"anchor")
    return fi.build_context(shot, chars, tmp_path, lead="CHAR_A", identity_v1=True,
                            still_candidates={"CHAR_A": [[str(still), "S2", None]]}, signed_stills={_sha256(still)})


@pytest.mark.parametrize("sim", [0.40, 0.30])
def test_portrait_floor_stills_never_lift_a_take(tmp_path, sim):
    """Rule 2: a frame under FACE_ID_MIN to the portrait that matches a signed still (0.97) stays REJECT; the still
    is recorded as confidence only."""
    ctx = _still_ctx(tmp_path)
    f = {"hr": 0.3, "score": 0.9, "emb": vec(sim), "box": (50.0, 50.0, 30.0), "yaw": 0.0, "sharpness": 50.0}
    kw = dict(frames_fn=lambda c, st: [(0.25 + 0.5 * i, f) for i in range(6)], faces_fn=lambda fr: [fr],
              refs={"CHAR_A": [ANCHOR]})
    assert fi.run_gate(Path("fake.mp4"), {"lead": "CHAR_A"}, **kw)["status"] == "REJECT"
    r = fi.run_gate(Path("fake.mp4"), ctx, still_faces_fn=lambda path, sha: [face(0.6)], **kw)   # still 0.6 to portrait
    ch = r["characters"]["CHAR_A"]
    assert [n for n, _ in r["identity_refs"]["CHAR_A"]["stills_accepted"]] == ["KF_S2.png"]
    assert ch["still_median"] > 0.9                        # the frame matches the signed still closely
    assert r["status"] == "REJECT" and ch["median"] == pytest.approx(sim, abs=1e-3)


def test_still_is_measured_but_never_names_or_scores(tmp_path):
    ctx = _still_ctx(tmp_path)
    kw = dict(frames_fn=lambda c, st: frames([0.7] * 6), faces_fn=lambda fr: [face(fr)], refs={"CHAR_A": [ANCHOR]})
    plain = fi.run_gate(Path("fake.mp4"), on_ctx(), **kw)
    r = fi.run_gate(Path("fake.mp4"), ctx, still_faces_fn=lambda path, sha: [face(0.9)], **kw)
    assert r["status"] == plain["status"] == "PASS"
    ch, pl = r["characters"]["CHAR_A"], plain["characters"]["CHAR_A"]
    assert ch["median"] == pl["median"] and ch["quality_samples"] == pl["quality_samples"] == 6
    assert ch["still_median"] is not None and pl["still_median"] is None
    assert [n for n, _ in r["identity_refs"]["CHAR_A"]["stills_accepted"]] == ["KF_S2.png"]


# ---- rule 3: the old run rule is a floor on the quality samples ---------------------------------------------------------
S510_LIKE = [0.6, 0.6, 0.6, 0.6, 0.38, 0.38, 0.38, 0.6, 0.6, 0.6, 0.6, 0.6]   # median 0.6 >= 0.45, a 1.0 s low run


def test_old_run_rule_rejects_when_the_run_is_in_quality_samples():
    old = gate(S510_LIKE, {"lead": "CHAR_A"})
    assert old["status"] == "REJECT" and old["characters"]["CHAR_A"]["reason"] == "run_below_min"
    new = gate(S510_LIKE, on_ctx())
    assert new["status"] == "REJECT" and new["characters"]["CHAR_A"]["reason"] == "quality_run_below_min"


def test_old_reject_from_low_quality_samples_only_may_pass():
    """The one allowed REJECT -> PASS: the low run sits on blurred faces, >= 3 quality samples clean."""
    blurred = {4, 5, 6}
    it = iter(range(100))
    r = gate(S510_LIKE, on_ctx(), faces=lambda s: face(s, sharp=5.0 if next(it) in blurred else 50.0))
    assert gate(S510_LIKE, {"lead": "CHAR_A"})["status"] == "REJECT"
    ch = r["characters"]["CHAR_A"]
    assert r["status"] == "PASS" and ch["reason"] == "OLD_EVIDENCE_LOW_QUALITY_ONLY" and ch["old_status"] == "REJECT"
    assert ch["quality_samples"] == 9


def test_s035_an_old_reject_on_three_or_four_quality_samples_is_held_not_lifted():
    """S035 (s3, batch a53bc9b9e522): old run_below_min REJECT, 3 clean quality samples, judged OFF-IDENTITY by the
    tech lead. 3-4 quality samples may not overrule an old REJECT: held for a signed judge; 5 may lift."""
    assert gate(S510_LIKE, {"lead": "CHAR_A"})["status"] == "REJECT"
    for n_quality, want in ((3, "IDENTITY_INCONCLUSIVE"), (4, "IDENTITY_INCONCLUSIVE"), (5, "PASS")):
        clean = set(range(7, 7 + n_quality))            # the low run (4-6) and every other sample are blurred
        it = iter(range(100))
        r = gate(S510_LIKE, on_ctx(), faces=lambda s, it=it, clean=clean: face(s, sharp=50.0 if next(it) in clean else 5.0))
        ch = r["characters"]["CHAR_A"]
        assert ch["quality_samples"] == n_quality and r["status"] == want, (n_quality, r["status"], ch["reason"])
        if want != "PASS":
            assert ch["reason"] == "lift_too_few_quality_samples" and ch["old_status"] == "REJECT"


def test_old_small_face_hold_is_never_promoted_to_pass():
    sims = [0.7, 0.7, 0.7, 0.7, 0.3, 0.3, 0.3, 0.3]
    hrs = [0.3] * 4 + [0.05] * 4                           # the drift is on tiny faces only
    samples = [(0.25 + 0.5 * i, s, None) for i, s in enumerate(sims)]
    heights = [[t, h] for (t, _, _), h in zip(samples, hrs, strict=True)]
    quality = [[t, 0.9, h, 50.0, 0.0, 0] for (t, _, _), h in zip(samples, hrs, strict=True)]
    old = fi.judge_face_track(samples, heights=heights, kf_anchor_cos=0.99)
    assert old["status"] == "INCONCLUSIVE_SMALL_FACE"
    new = fi.judge_identity_track(samples, quality, heights=heights, kf_anchor_cos=0.99)
    assert new["status"] == "IDENTITY_INCONCLUSIVE" and new["reason"] == "old_inconclusive_small_face"
    assert new["quality_samples"] == 4 and new["old_status"] == "INCONCLUSIVE_SMALL_FACE"


# ---- rule 5: PASS set within old PASS + {old REJECT with clean quality evidence} ---------------------------------------
def test_pass_set_is_a_subset_by_construction():
    """Seeded random takes (quality and low-quality frames drawn from separate similarity levels): every new PASS is
    an old PASS, or an old REJECT whose quality samples (>= 3) are clean under the old median and run rules. A third
    of the takes mark the lead ``lead_face_required: false`` (advisory): there a new NOT_APPLICABLE counts as passed
    too and needs an old pass-like verdict (replay s3 S027)."""
    import random
    rng = random.Random(20261130)
    spec = {"ok": {}, "blur": dict(sharp=5.0), "small": dict(hr=0.10), "yaw": dict(yaw=0.8),
            "lowscore": dict(score=0.7), "tiny": dict(hr=0.05)}
    seen = {"old_pass": 0, "moved": 0, "held": 0, "reject_kept": 0, "adv_old_reject": 0}
    passlike = ("PASS", "NOT_APPLICABLE")
    for _ in range(3000):       # 3000: the blurred-match median hole (astra r2 #1) needs it to show up
        n = rng.randint(3, 14)
        good, bad = rng.choice([0.38, 0.47, 0.55, 0.7]), rng.choice([0.25, 0.4, 0.6])
        kinds = [rng.choice(["ok", "ok", "ok", "blur", "blur", "small", "yaw", "lowscore", "tiny"]) for _ in range(n)]
        late = rng.random() < 0.3      # quality faces drift after mid-take (the kept window may stay clean)
        sims = [None if rng.random() < 0.08 else
                round(min(0.99, max(0.0, rng.gauss((good - 0.3 if late and i >= n // 2 else good) if k == "ok"
                                                   else bad, 0.08))), 3) for i, k in enumerate(kinds)]
        needed = rng.choice([None, None, 2.0, 4.0])
        frs = [(0.25 + 0.5 * i, (0.25 + 0.5 * i, x)) for i, x in enumerate(sims)]
        kmap = {t: k for (t, _), k in zip(frs, kinds, strict=True)}

        def faces_fn(fr, kmap=kmap):
            return [] if fr[1] is None else [face(fr[1], **spec[kmap[fr[0]]])]
        kw = dict(frames_fn=lambda c, st, frs=frs: frs, faces_fn=faces_fn, refs={"CHAR_A": [ANCHOR]}, needed_s=needed)
        adv = {"advisory": ["CHAR_A"]} if rng.random() < 0.33 else {}
        old = fi.run_gate(Path("f"), {"lead": "CHAR_A", **adv}, **kw)
        new = fi.run_gate(Path("f"), on_ctx(**adv), **kw)
        seen["adv_old_reject"] += bool(adv) and old["status"] == "REJECT"
        if new["status"] not in passlike:
            seen["held" if new["status"] == "IDENTITY_INCONCLUSIVE" else "reject_kept"] += 1
            continue
        if old["status"] in passlike:
            seen["old_pass"] += 1
            continue
        seen["moved"] += 1
        ch = new["characters"]["CHAR_A"]
        assert old["status"] == "REJECT" and ch["status"] == "PASS", (sims, kinds, old["status"], ch["status"])
        assert ch["quality_samples"] >= fi.LIFT_MIN_QUALITY_SAMPLES and ch["quality_median"] >= fi.FACE_ID_MIN
        ok_used = sum(1 for (t, (_, x)), k in zip(frs, kinds, strict=True) if x is not None and k == "ok" and (needed is None or t < needed))
        assert ok_used >= fi.LIFT_MIN_QUALITY_SAMPLES, (sims, kinds)
        q = [(t, x, None) for (t, (_, x)), k in zip(frs, kinds, strict=True) if x is not None and k == "ok"]
        # the old rules on the full sequence with every low NON-quality sample removed must not reject
        masked = [(t, x if x is None or x >= fi.FACE_ID_MIN or k == "ok" else None, None)
                  for (t, (_, x)), k in zip(frs, kinds, strict=True)]
        assert fi.judge_face_track(masked, needed_s=needed)["status"] != "REJECT", (sims, kinds)
        assert fi.judge_face_track(q, needed_s=needed)["status"] != "REJECT", (sims, kinds)
        run = fi._quality_run(q, fi.FACE_ID_MIN)
        assert run is None or (needed is not None and run >= needed), (sims, kinds)
    assert all(v > 0 for v in seen.values()), seen      # every branch of the property was exercised


# ---- astra round 1 regressions ------------------------------------------------------------------------------------------
def test_a_low_quality_match_still_seeds_the_run_rule():
    sims = [0.70, 0.30, 0.30, 0.70, 0.70, 0.70]           # only the first (matched) sample is blurred
    it = iter(range(100))
    faces = lambda s: face(s, sharp=5.0 if next(it) == 0 else 50.0)   # noqa: E731
    assert gate(sims, {"lead": "CHAR_A"}, faces=faces)["status"] == "REJECT"
    it = iter(range(100))
    r = fi.run_gate(Path("f"), on_ctx(), frames_fn=lambda c, st: [(t, t) for t, _ in frames(sims)],
                    faces_fn=lambda t: [face(dict(frames(sims))[t], sharp=5.0 if t == 0.25 else 50.0)],
                    refs={"CHAR_A": [ANCHOR]}, needed_s=None)
    assert r["status"] == "REJECT", r["characters"]["CHAR_A"]["reason"]


def test_g4_and_identity_v1_never_lift_a_g4_reject():
    sims = [0.30, 0.30, 0.70, 0.70, 0.70]                   # a 1 s wrong face at the head of the take
    g4 = gate(sims, {"lead": "CHAR_A", "gap_g4_v1": True})
    both = gate(sims, on_ctx(gap_g4_v1=True))
    assert g4["status"] == "REJECT"
    assert both["status"] == "REJECT" and both["characters"]["CHAR_A"]["g4_status"] == "REJECT"


def test_rejudge_never_passes_a_stored_result_of_another_identity_version():
    r = gate([0.9] * 6, on_ctx())
    assert r["status"] == "PASS" and fi.rejudge(r, needed_s=None)["status"] == "PASS"
    old = {**r, "identity_version": "identity_v1.1"}       # v1.1 samples were max(portrait, still) scores
    got = fi.rejudge(old, needed_s=None)
    assert got["status"] == "IDENTITY_INCONCLUSIVE" and got["reason"] == "STALE_IDENTITY_VERSION"
    assert got["characters"]["CHAR_A"]["status"] == "IDENTITY_INCONCLUSIVE"
    bad = {**gate([0.3] * 6, on_ctx()), "identity_version": "identity_v1.1"}
    assert fi.rejudge(bad, needed_s=None)["status"] == "REJECT"


def test_median_floor_uses_the_unrounded_median():
    samples = [(0.25 + 0.5 * i, x, None) for i, x in enumerate([0.4498, 0.70, 0.4498, 0.70, 0.70])]
    quality = [[t, 0.9, 0.3, 50.0, 0.0, 0] for t, _, _ in samples]
    r = fi.judge_identity_track(samples, quality, needed_s=1.5)
    assert r["status"] == "REJECT"


def test_absent_second_character_keeps_the_old_not_run_handling(legacy):
    """No face at all for B (NOT_RUN) is the old gate's behaviour, not a new PASS: identity_v1 matches the base."""
    tracks = {"CHAR_A": [(0.25 + 0.5 * i, 0.7, None) for i in range(6)],
              "CHAR_B": [(0.25 + 0.5 * i, None, None) for i in range(6)]}
    quality = {"CHAR_A": [[0.25 + 0.5 * i, 0.9, 0.3, 50.0, 0.0, 0] for i in range(6)], "CHAR_B": []}
    base = legacy.judge_take(tracks, needed_s=None, lead="CHAR_A")
    new = fi.judge_take(tracks, needed_s=None, lead="CHAR_A", identity_v1=True, quality=quality)
    assert base["status"] == new["status"] == "PASS" and new["characters"]["CHAR_B"]["status"] == "NOT_RUN"


@pytest.mark.parametrize("g4", [False, True])
def test_old_advisory_large_face_reject_is_never_lifted(legacy, g4):
    """G-ID replay s3 S027: lead_face_required false, 3 large wrong-face frames (old: advisory REJECT), none a quality
    sample -> identity_v1 is too_few_quality_samples; it must be held, not downgraded to ADVISORY and passed."""
    ts = [0.25 + 0.5 * i for i in range(20)]
    lead_s = {5.75: 0.05, 7.75: -0.16, 9.25: 0.04}
    lead_h = {5.75: 0.054, 7.75: 0.3355, 9.25: 0.3988}
    tracks = {"CHAR_A": [(t, lead_s.get(t), None) for t in ts],
              "CHAR_B": [(t, 0.6, None) for t in ts]}
    heights = {"CHAR_A": [[t, lead_h.get(t)] for t in ts], "CHAR_B": [[t, 0.2] for t in ts]}
    quality = {"CHAR_A": [[t, 0.5, lead_h[t], 50.0, 0.0, 0] for t in lead_s],          # detector score too low
               "CHAR_B": [[t, 0.9, 0.2, 50.0, 0.0, 0] for t in ts]}
    kw = dict(needed_s=None, lead="CHAR_A", heights=heights, advisory=["CHAR_A"], gap_g4_v1=g4)
    base = legacy.judge_take(tracks, **kw)
    new = fi.judge_take(tracks, identity_v1=True, quality=quality, **kw)
    assert base["status"] == "REJECT"
    if g4:   # both ON: the G4 REJECT itself is kept (never held), so the take stays REJECT
        assert new["status"] == "REJECT" and new["characters"]["CHAR_A"]["g4_status"] == "REJECT"
        return
    assert new["status"] == "IDENTITY_INCONCLUSIVE", new["characters"]["CHAR_A"]
    assert new["characters"]["CHAR_A"]["reason"] == "old_advisory_large_face_off_identity"


# ---- astra round 2 regressions ------------------------------------------------------------------------------------------
def test_a_blurred_match_never_lifts_the_quality_median():
    sims = [0.3, 0.3, 0.7, 0.7, 0.3, 0.7, 0.3]               # the last two samples are blurred
    samples = [(0.25 + 0.5 * i, x, None) for i, x in enumerate(sims)]
    quality = [[t, 0.9, 0.3, 50.0 if i < 5 else 5.0, 0.0, 0] for i, (t, _, _) in enumerate(samples)]
    assert fi.judge_face_track(samples, needed_s=2.0)["status"] == "REJECT"
    assert fi.judge_identity_track(samples, quality, needed_s=2.0)["status"] == "REJECT"


def test_both_flags_measure_profiles_and_keep_the_g4_reject():
    emb = vec(0.9)
    side = {"hr": 0.3, "score": 0.99, "emb": emb, "box": (50.0, 50.0, 30.0), "yaw": 0.8, "sharpness": 50.0}
    kw = dict(refs={"CHAR_A": [ANCHOR]}, profile_refs={"CHAR_A": [[-0.9, 0.436]]},
              frames_fn=lambda *a: [(0.25 + 0.5 * i, None) for i in range(6)], faces_fn=lambda f: [side])
    g4 = fi.run_gate(Path("fake"), {"lead": "CHAR_A", "gap_g4_v1": True}, **kw)
    both = fi.run_gate(Path("fake"), on_ctx(gap_g4_v1=True, yaw_free={"CHAR_A": True}), **kw)
    assert g4["status"] == "REJECT"
    assert both["status"] == "REJECT" and both["characters"]["CHAR_A"]["g4_status"] == "REJECT"


def test_a_g4_reject_is_never_held_and_then_advised_away():
    ts = [0.25, 0.75, 1.25, 1.75]
    tracks = {"CHAR_A": [(t, x, None) for t, x in zip(ts, [0.3, None, 0.3, None], strict=True)],
              "CHAR_B": [(t, 0.6, None) for t in ts]}
    heights = {"CHAR_A": [[t, 0.3 if x else None] for t, x in zip(ts, [1, 0, 1, 0], strict=True)], "CHAR_B": [[t, 0.2] for t in ts]}
    quality = {"CHAR_A": [], "CHAR_B": [[t, 0.9, 0.2, 50.0, 0.0, 0] for t in ts]}
    r = fi.judge_take(tracks, needed_s=None, lead="CHAR_A", heights=heights, advisory=["CHAR_A"], gap_g4_v1=True,
                      identity_v1=True, quality=quality)
    assert r["characters"]["CHAR_A"]["g4_status"] == "REJECT"
    assert r["status"] == "REJECT"


@pytest.mark.parametrize("stored", ["identity_v1.1", "identity_v1.2", "identity_v1.3"])
def test_a_held_stale_result_stays_held_on_every_rejudge(stored):
    r = {**gate([0.9] * 6, on_ctx()), "identity_version": stored}
    once = fi.rejudge(r, needed_s=None)
    twice = fi.rejudge(once, needed_s=None)
    assert once["status"] == twice["status"] == "IDENTITY_INCONCLUSIVE"
    assert twice["stale_identity_version"] == stored and fi.IDV1_VERSION != stored


def test_lineage_runs_through_a_chained_shot_without_characters(tmp_path):
    kfs = {}
    for sid in ("S1", "S2", "S3", "S9"):
        kfs[sid] = tmp_path / f"KF_{sid}.png"
        kfs[sid].write_bytes(sid.encode())
    (tmp_path / "a.png").write_bytes(b"anchor")
    shots = [{"shot_id": "S1", "characters_present": ["CHAR_A"], "first_frame_path": str(kfs["S1"])},
             {"shot_id": "S2", "characters_present": [], "first_frame_path": str(kfs["S2"]),
              "chain": {"prev_shot_id": "S1", "decision": "CHAIN"}},
             {"shot_id": "S3", "characters_present": ["CHAR_A"], "first_frame_path": str(kfs["S3"]),
              "chain": {"prev_shot_id": "S2", "decision": "CHAIN"}},
             {"shot_id": "S9", "characters_present": ["CHAR_A"], "first_frame_path": str(kfs["S9"])}]
    ctx = fi.build_context(shots[2], [{"id": "CHAR_A", "anchor_image": "a.png"}], tmp_path, lead="CHAR_A",
                           identity_v1=True, still_candidates=fi.still_candidates_from_shots(shots),
                           signed_stills={_sha256(f) for f in kfs.values()})
    assert [Path(p).name for p, _ in ctx["identity_stills"]["CHAR_A"]] == ["KF_S9.png"]


def test_own_keyframe_under_another_path_and_multi_step_chains_are_excluded(tmp_path):
    (tmp_path / "assets").mkdir()
    kf = tmp_path / "assets" / "kf.png"
    kf.write_bytes(b"own")
    s1 = tmp_path / "assets" / "KF_S1.png"
    s1.write_bytes(b"s1")
    s9 = tmp_path / "assets" / "KF_S9.png"
    s9.write_bytes(b"s9")
    signed = {_sha256(kf), _sha256(s1), _sha256(s9)}
    chars = [{"id": "CHAR_A", "anchor_image": "a.png"}]
    (tmp_path / "a.png").write_bytes(b"anchor")
    shot = {"shot_id": "S3", "characters_present": ["CHAR_A"], "first_frame_path": str(kf),
            "chain": {"prev_shot_id": "S2", "decision": "CHAIN"}}
    cands = {"CHAR_A": [[str(tmp_path / "assets" / ".." / "assets" / "kf.png"), "S8", None],   # own KF, other path
                        [str(s1), "S1", None],                                              # S3 <- S2 <- S1
                        [str(tmp_path / "assets" / "KF_S2.png"), "S2", "S1"],
                        [str(s9), "S9", None]]}
    ctx = fi.build_context(shot, chars, tmp_path, lead="CHAR_A", identity_v1=True, still_candidates=cands,
                           signed_stills=signed)
    assert [Path(p).name for p, _ in ctx["identity_stills"]["CHAR_A"]] == ["KF_S9.png"]


def test_gate_version_carries_the_suffix_and_a_ref_set_hash_only_when_on(tmp_path, legacy):
    shot = {"shot_id": "S1", "characters_present": ["CHAR_A"]}
    chars = [{"id": "CHAR_A", "anchor_image": "a.png"}]
    (tmp_path / "a.png").write_bytes(b"anchor")
    still = tmp_path / "KF_S2.png"
    still.write_bytes(b"one")
    off = fi.build_context(shot, chars, tmp_path, lead="CHAR_A")
    assert blob(off) == blob(legacy.build_context(shot, chars, tmp_path, lead="CHAR_A"))
    cands = {"CHAR_A": [[str(still), "S2", None]]}
    on = fi.build_context(shot, chars, tmp_path, lead="CHAR_A", identity_v1=True, still_candidates=cands,
                          signed_stills={_sha256(still)})
    assert on["gate"].startswith(off["gate"] + fi.IDV1_SUFFIX + "+refs:") and on["identity_stills"]["CHAR_A"]
    import os
    old_signature = _sha256(still)
    stamp = still.stat()
    still.write_bytes(b"two")                              # a changed (re-signed) still re-audits
    os.utime(still, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    stale = fi.build_context(shot, chars, tmp_path, lead="CHAR_A", identity_v1=True,
                             still_candidates=cands, signed_stills={old_signature})
    assert not stale["identity_stills"]["CHAR_A"]
    on2 = fi.build_context(shot, chars, tmp_path, lead="CHAR_A", identity_v1=True, still_candidates=cands,
                           signed_stills={_sha256(still)})
    assert on2["identity_stills"]["CHAR_A"] and on2["gate"] != on["gate"]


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
    kf, kf2 = pdir / "assets" / "KF_S1.png", pdir / "assets" / "KF_S2.png"
    kf.write_bytes(b"kf")
    kf2.write_bytes(b"kf2")
    shot = {"shot_id": "S1", "characters_present": ["CHAR_A"], "first_frame_path": str(kf)}
    other = {"shot_id": "S2", "characters_present": ["CHAR_A"], "first_frame_path": str(kf2)}
    (pdir / "shots_manifest.json").write_text(json.dumps({"shots": [shot, other]}), encoding="utf-8")
    monkeypatch.setattr(fi, "signed_stills_for_project", lambda d: frozenset({_sha256(kf), _sha256(kf2)}))
    chars = [{"id": "CHAR_A", "anchor_image": "a.png"}]
    bible = {"world_rules": rules, "characters": chars}
    rec = cli._qc_eval_shot(shot, pdir, bible, chars, "CHAR_A", None, None, False)
    on = cli._qc_eval_shot(shot, pdir, {"world_rules": {"identity_verdict_v1": True}}, chars, "CHAR_A", None, None, False)
    base_ctx = legacy.build_context(shot, chars, fi.anchors_dir_for(shot, pdir), lead="CHAR_A")
    assert "face_gate" in rec and blob(rec["face_gate"]) == blob(base_ctx)
    assert on["face_gate"]["identity_verdict_v1"] is True and on["face_gate"]["gate"] != rec["face_gate"]["gate"]
    assert [Path(p).name for p, _ in on["face_gate"]["identity_stills"]["CHAR_A"]] == ["KF_S2.png"]   # never own KF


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
