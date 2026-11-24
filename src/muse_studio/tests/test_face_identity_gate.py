"""Take identity gate (Gate 4C): a take whose lead face stops looking like the anchor is REJECTed FACE_IDENTITY_DRIFT.
The embedder is mocked (2-d unit vectors: cosine to the anchor == the chosen similarity): no model download, no real
film, no provider, no browser."""
import math
from pathlib import Path

import pytest

from studio_face import backend
from studio_face import face_identity as FI
from muse_studio.core.film_qc_engine import QC_ENGINE_VERSION, FilmQCEngine
from muse_studio.tests.test_v4_qc_engine import _make_panning_or_steady_clip

ANCHOR = [1.0, 0.0]


def vec(sim: float) -> list:
    """A unit vector whose cosine to ANCHOR is ``sim``."""
    return [sim, math.sqrt(max(0.0, 1.0 - sim * sim))]


def samples(sims, step=0.5):
    """(t, cos to anchor, None) at frame centres; None = no face in that frame."""
    return [(step / 2 + i * step, s, None) for i, s in enumerate(sims)]


# ---- pure judgement ---------------------------------------------------------------------------------------------------
def test_steady_match_passes():
    r = FI.judge_face_track(samples([0.71, 0.68, 0.72, 0.66, 0.7, 0.69]))
    assert r["status"] == "PASS" and r["min"] == 0.66 and r["median"] == 0.695 and r["first_below_s"] is None


def test_mid_take_drift_rejects_with_numbers():
    sims = [0.7, 0.68, 0.7, 0.3, 0.28, 0.31, 0.3, 0.29]
    r = FI.judge_face_track(samples(sims), needed_s=4.0)
    assert r["status"] == "REJECT" and r["reason"] == "run_below_min"
    assert r["drift_start_s"] == 1.75 and r["first_below_s"] == 1.75 and r["min"] == 0.28
    res = FI.judge_take({"CHAR_ANDRE": samples(sims)}, needed_s=4.0, lead="CHAR_ANDRE")
    assert res["status"] == "REJECT" and res["reject_characters"] == ["CHAR_ANDRE"]
    msg = FI.defect_message(res)
    assert msg.startswith("DEFECT_FACE_IDENTITY_DRIFT: CHAR_ANDRE") and "min 0.28" in msg


def test_low_median_rejects_even_without_a_matched_start():
    r = FI.judge_face_track(samples([0.30, 0.34, 0.31, 0.33, 0.29, 0.32]))   # never matched: off identity from the start
    assert r["status"] == "REJECT" and r["reason"] == "median_below_min" and r["drift_start_s"] is None


def test_short_dip_is_not_a_drift():
    r = FI.judge_face_track(samples([0.7, 0.4, 0.7, 0.7, 0.4, 0.7, 0.7, 0.7]))   # single 0.5 s dips
    assert r["status"] == "PASS" and r["first_below_s"] == 0.75


def test_late_drift_suggests_a_trim_instead_of_rejecting():
    s = samples([0.7] * 7 + [0.3] * 3)   # drift from 3.75 s
    assert FI.judge_face_track(s)["status"] == "REJECT"
    r = FI.judge_face_track(s, needed_s=3.5)
    assert r["status"] == "PASS" and r["reason"] == "DRIFT_AFTER_NEEDED" and r["suggested_trim_out_s"] == 3.75
    assert FI.judge_take({"CHAR_ANDRE": s}, needed_s=3.5)["suggested_trim_out_s"] == 3.75
    assert FI.judge_face_track(s, needed_s=4.5)["status"] == "REJECT"   # the drift is inside the used part


def test_no_face_is_not_run_never_pass():
    r = FI.judge_face_track(samples([None] * 6))
    assert r["status"] == "NOT_RUN" and r["reason"] == "NO_FACE"
    assert FI.judge_face_track(samples([0.7, None, None, None]))["status"] == "NOT_RUN"
    res = FI.judge_take({"CHAR_ANDRE": samples([None] * 6)})
    assert res["status"] == "NOT_RUN"
    assert FI.judge_take({})["status"] == "NOT_RUN"


def test_one_bad_character_rejects_the_take_and_flags_a_bad_keyframe():
    good = samples([0.7] * 6)
    bad = [(t, c, 0.29) for t, c, _ in samples([0.3] * 6)]
    res = FI.judge_take({"CHAR_BRYCE": good, "CHAR_ANDRE": bad})
    assert res["status"] == "REJECT" and res["reject_characters"] == ["CHAR_ANDRE"]


def test_supporting_character_uses_the_looser_threshold_but_the_lead_does_not():
    mid = samples([0.38] * 6)   # between OTHER_ID_MIN and FACE_ID_MIN
    assert FI.OTHER_ID_MIN < 0.38 < FI.FACE_ID_MIN
    as_lead = FI.judge_take({"CHAR_ANDRE": mid}, lead="CHAR_ANDRE")
    assert as_lead["status"] == "REJECT"
    as_support = FI.judge_take({"CHAR_JAYLEN": mid}, lead="CHAR_ANDRE")
    assert as_support["status"] == "PASS"
    assert as_support["characters"]["CHAR_JAYLEN"]["min_sim"] == FI.OTHER_ID_MIN
    low = FI.judge_take({"CHAR_JAYLEN": samples([0.1] * 6)}, lead="CHAR_ANDRE")
    assert low["status"] == "REJECT"
    # no known lead: every character is held to the strict threshold
    assert FI.judge_take({"CHAR_JAYLEN": mid})["status"] == "REJECT"


# ---- analysis with the mocked embedder --------------------------------------------------------------------------------
def fake_faces(frame):
    """Frame = similarity to the anchor of the main (large) face, or None for no face."""
    return [] if frame is None else [{"hr": 0.3, "score": 0.9, "emb": vec(frame)}]


def test_analyse_clip_tracks_similarity_and_keyframe():
    refs = {"CHAR_ANDRE": [ANCHOR]}
    frames = [(0.25, 0.7), (0.75, 0.6), (1.25, None)]
    tracks, kf_cos = FI.analyse_clip(Path("x.mp4"), refs, fake_faces(0.7), frames_fn=lambda c, st: frames,
                                     faces_fn=fake_faces)
    t = tracks["CHAR_ANDRE"]
    assert [None if a is None else round(a, 2) for _, a, _ in t] == [0.7, 0.6, None]
    assert t[0][2] == pytest.approx(1.0) and t[2][2] is None
    assert kf_cos["CHAR_ANDRE"] == pytest.approx(0.7)


def test_small_faces_are_ignored_and_best_character_wins():
    refs = {"CHAR_ANDRE": [ANCHOR], "CHAR_BRYCE": [[0.0, 1.0]]}
    tiny = {"hr": 0.02, "score": 0.9, "emb": vec(0.9)}
    real = {"hr": 0.3, "score": 0.9, "emb": vec(0.5)}
    assert len(FI._assign([tiny, real], refs)) == 1           # the tiny background face is dropped
    off = FI._assign([{"hr": 0.3, "score": 0.9, "emb": [0.0, 1.0]}], refs)
    assert list(off) == ["CHAR_BRYCE"]                         # a Bryce face is not scored against Andre


def test_bystander_of_similar_size_does_not_replace_the_matching_face():
    refs = {"CHAR_ANDRE": [ANCHOR]}
    andre = {"hr": 0.23, "score": 0.9, "emb": vec(0.7)}
    bystander = {"hr": 0.24, "score": 0.9, "emb": vec(0.2)}   # slightly larger, a different person
    assert FI._assign([andre, bystander], refs)["CHAR_ANDRE"]["cos"] == pytest.approx(0.7)
    far = {"hr": 0.5, "score": 0.9, "emb": vec(0.2)}          # clearly the main face: it decides (Andre drifted)
    assert FI._assign([andre, far], refs)["CHAR_ANDRE"]["cos"] == pytest.approx(0.2)


# ---- run_gate: configuration and NOT_RUN paths ----------------------------------------------------------------------
def test_run_gate_not_run_paths(tmp_path, monkeypatch):
    clip = tmp_path / "c.mp4"
    assert FI.run_gate(clip, None)["status"] == "NOT_RUN"
    assert FI.run_gate(clip, {"anchors": {}})["status"] == "NOT_APPLICABLE"
    ctx = {"anchors": {"CHAR_ANDRE": [[str(tmp_path / "a.png"), "x"]]}, "keyframe": None, "lead": "CHAR_ANDRE"}
    monkeypatch.setattr(backend, "models_available", lambda: False)
    assert FI.run_gate(clip, ctx)["reason"] == "MODELS_MISSING"
    monkeypatch.setattr(backend, "models_available", lambda: True)
    monkeypatch.setattr(FI, "reference_embeddings_from_paths", lambda paths: {})
    assert FI.run_gate(clip, ctx)["reason"] == "NO_ANCHOR_FACE"
    monkeypatch.setattr(FI, "reference_embeddings_from_paths", lambda paths: {"CHAR_ANDRE": [ANCHOR]})

    def boom(c, step=0.5):
        raise OSError("cannot open")
    monkeypatch.setattr(FI, "real_frames", boom)
    r = FI.run_gate(clip, ctx)
    assert r["status"] == "NOT_RUN" and r["reason"].startswith("GATE_ERROR")


def test_build_context_lists_anchors_with_sha_and_skips_animals(tmp_path):
    anchors = tmp_path / "assets" / "anchors"
    anchors.mkdir(parents=True)
    (anchors / "andre.png").write_bytes(b"a")
    (anchors / "andre_side.png").write_bytes(b"b")
    chars = [{"id": "CHAR_ANDRE", "anchor_image": "andre.png",
              "turnaround_images": {"side": "andre_side.png", "back": "gone.png"}},
             {"id": "CHAR_DOG", "name": "the farm dog", "species": "dog", "anchor_image": "andre.png"}]
    shot = {"shot_id": "S1", "characters_present": ["CHAR_ANDRE", "CHAR_DOG"]}
    assert FI.anchors_dir_for(shot, tmp_path) == anchors
    ctx = FI.build_context(shot, chars, anchors, lead="CHAR_ANDRE")
    assert len(ctx["anchors"]["CHAR_ANDRE"]) == 2 and ctx["lead"] == "CHAR_ANDRE"
    (anchors / "andre.png").write_bytes(b"changed")
    assert FI.build_context(shot, chars, anchors, lead="CHAR_ANDRE") != ctx   # anchor SHA is part of the cache key
    assert FI.build_context({"characters_present": []}, chars, anchors)["anchors"] == {}


# ---- wiring in evaluate_generated_clip -------------------------------------------------------------------------------
@pytest.fixture
def steady_clip(tmp_path):
    clip, _ = _make_panning_or_steady_clip(tmp_path / "steady.mp4", duration_s=5.0)
    return clip


@pytest.fixture
def gate(monkeypatch):
    """Route the engine's gate to the mocked embedder; returns set_sims(list) -> the shot's face_gate context."""
    script = {}
    ctx = {"anchors": {"CHAR_ANDRE": [["a.png", "sha"]]}, "keyframe": None, "lead": "CHAR_ANDRE"}
    real_run = FI.run_gate

    def fake_run(clip, c, **kw):
        return real_run(clip, c, frames_fn=lambda cl, st: script["frames"], faces_fn=fake_faces,
                        refs={"CHAR_ANDRE": [ANCHOR]}, **kw)
    monkeypatch.setattr(FI, "run_gate", fake_run)

    def set_sims(sims):
        script["frames"] = [(0.25 + 0.5 * i, s) for i, s in enumerate(sims)]
        return ctx
    return set_sims


def evaluate(clip, ctx):
    return FilmQCEngine.evaluate_generated_clip(clip, {"id": "S1", "face_gate": ctx}, min_duration_s=2.0)


def test_engine_version_bumped():
    assert QC_ENGINE_VERSION >= "2026-11-24.4"


def test_engine_steady_match_passes(steady_clip, gate):
    res = evaluate(steady_clip, gate([0.7] * 10))
    fi = res["metrics"]["face_identity"]
    assert res["verdict"] == "PASS", res["defects"]
    assert fi["status"] == "PASS" and fi["characters"]["CHAR_ANDRE"]["min"] == 0.7


def test_engine_mid_take_drift_rejects(steady_clip, gate):
    res = evaluate(steady_clip, gate([0.7, 0.7, 0.3, 0.3, 0.3, 0.3, 0.3, 0.3, 0.3, 0.3]))
    assert res["verdict"] == "REJECT"
    assert any(d.startswith("DEFECT_FACE_IDENTITY_DRIFT") for d in res["defects"])
    assert res["metrics"]["face_identity"]["status"] == "REJECT"


def test_engine_late_drift_gives_a_trim_hint_or_rejects_by_used_window(steady_clip, gate):
    res = evaluate(steady_clip, gate([0.7] * 7 + [0.3] * 3))     # drift from 3.75 s
    fi = res["metrics"]["face_identity"]
    if res["metrics"]["trim_window"]["trim_out_s"] <= 3.75 + 1e-6 or fi["status"] == "PASS":
        assert fi["status"] == "PASS" and not any("FACE_IDENTITY" in d for d in res["defects"])
        assert res["metrics"]["face_identity_suggested_trim_out_s"] == 3.75
    else:
        assert fi["status"] == "REJECT"


def test_engine_no_face_is_not_run_and_changes_nothing_else(steady_clip, gate):
    base = FilmQCEngine.evaluate_generated_clip(steady_clip, {"id": "S1"}, min_duration_s=2.0)
    res = evaluate(steady_clip, gate([None] * 10))
    assert res["verdict"] == base["verdict"]
    assert [w for w in res["warnings"] if not w.startswith("FACE_GATE_NOT_RUN")] == base["warnings"]
    assert any(w.startswith("FACE_GATE_NOT_RUN: NO_FACE") for w in res["warnings"])   # explicit, never a silent skip
    assert res["metrics"]["face_identity"]["status"] == "NOT_RUN"
    assert "face_identity" not in base["metrics"]      # no context: the gate is simply absent, as before


def test_engine_gate_error_is_recorded_not_a_pass(steady_clip, gate, monkeypatch):
    ctx = gate([0.7] * 10)

    def boom(*a, **k):
        raise RuntimeError("boom")
    monkeypatch.setattr(FI, "run_gate", boom)
    res = evaluate(steady_clip, ctx)
    assert res["metrics"]["face_identity"]["status"] == "NOT_RUN" and "boom" in res["metrics"]["face_identity"]["reason"]


# ---- Codex review of cf766f4b: one test per finding --------------------------------------------------------------------
# 1. stored (rounded) samples must re-judge to the first verdict
def test_f1_rounding_makes_judge_and_rejudge_agree():
    sims = [0.7, 0.7, 0.44996, 0.44996, 0.44996, 0.44996, 0.7, 0.7]   # 0.44996 is stored as 0.45: on the threshold, not below
    res = FI.judge_take({"CHAR_ANDRE": samples(sims)}, needed_s=4.0, lead="CHAR_ANDRE")
    again = FI.rejudge(res, needed_s=4.0)
    assert res["characters"]["CHAR_ANDRE"]["samples"][2][1] == 0.45
    assert res["status"] == again["status"] == "PASS"
    assert res["characters"]["CHAR_ANDRE"]["min"] == again["characters"]["CHAR_ANDRE"]["min"] == 0.45
    low = [0.7, 0.7] + [0.44994] * 4 + [0.7, 0.7]                       # stored as 0.4499: below, both times
    res = FI.judge_take({"CHAR_ANDRE": samples(low)}, needed_s=4.0, lead="CHAR_ANDRE")
    assert res["status"] == FI.rejudge(res, needed_s=4.0)["status"] == "REJECT"


# 2. spatial continuity: a lead that drifts to another look keeps its own track
def test_f2_drifting_lead_is_not_handed_to_another_character():
    def face(emb, cx=300.0):
        return {"hr": 0.3, "score": 0.9, "emb": emb, "box": (cx, 200.0, 120.0)}
    refs = {"CHAR_ANDRE": [ANCHOR], "CHAR_JAYLEN": [[0.0, 1.0]]}
    frames = [(0.25 + 0.5 * i, [face(vec(0.9)) if i < 3 else face([0.0, 1.0])]) for i in range(8)]
    tracks, _ = FI.analyse_clip(Path("x.mp4"), refs, None, frames_fn=lambda c, st: frames, faces_fn=lambda f: f)
    andre = [None if a is None else round(a, 2) for _, a, _ in tracks["CHAR_ANDRE"]]
    assert andre == [0.9, 0.9, 0.9, 0.0, 0.0, 0.0, 0.0, 0.0]            # the same box stays Andre's whatever it looks like
    assert all(a is None for _, a, _ in tracks["CHAR_JAYLEN"])          # ... and Jaylen does not absorb it
    assert FI.judge_take(tracks, needed_s=4.0, lead="CHAR_ANDRE")["status"] == "REJECT"
    # a different face far from the track is a different person: similarity names it, Andre's track just loses a frame
    far = [(0.25, [face(vec(0.9))]), (0.75, [face(vec(0.9))]), (1.25, [face([0.0, 1.0], cx=2000.0)])]
    t2, _ = FI.analyse_clip(Path("x.mp4"), refs, None, frames_fn=lambda c, st: far, faces_fn=lambda f: f)
    assert t2["CHAR_ANDRE"][2][1] is None and t2["CHAR_JAYLEN"][2][1] == pytest.approx(1.0)


# 3. a shot the audit could not prepare is an explicit NOT_RUN, not a silent skip
def test_f3_unprepared_gate_is_recorded_as_not_run(tmp_path, monkeypatch, steady_clip):
    import sys

    import studio_face as face_pkg
    from muse_studio import cli
    shot = {"shot_id": "S1", "characters_present": ["CHAR_ANDRE"]}
    lead, chars, why = cli._face_gate_inputs(tmp_path)                    # no story bible at all
    assert chars == [] and why.startswith("NO_CHARACTERS")
    blocked = cli._with_face_gate(shot, tmp_path, chars, lead, why)
    assert blocked["face_gate"]["not_run"].startswith("NO_CHARACTERS") and blocked["face_gate"]["anchors"] == {}
    nobody = {"shot_id": "S2", "characters_present": []}
    assert cli._with_face_gate(nobody, tmp_path, [], None, why) == nobody   # no character in the shot: nothing to gate
    with monkeypatch.context() as m:                                       # setup raises
        m.setattr(FI, "lead_for_project", lambda p: (_ for _ in ()).throw(ValueError("bad bible")))
        assert cli._face_gate_inputs(tmp_path)[2].startswith("FACE_GATE_SETUP_ERROR: ValueError: bad bible")
    with monkeypatch.context() as m:                                       # building the context raises
        m.setattr(FI, "build_context", lambda *a, **k: (_ for _ in ()).throw(OSError("disk")))
        ctxerr = cli._with_face_gate(shot, tmp_path, [{"id": "CHAR_ANDRE"}], "CHAR_ANDRE")
        assert ctxerr["face_gate"]["not_run"].startswith("FACE_GATE_CONTEXT_ERROR: OSError: disk")
    with monkeypatch.context() as m:                                       # face_identity cannot be imported
        m.setitem(sys.modules, "studio_face.face_identity", None)
        m.delattr(face_pkg, "face_identity")
        noimp = cli._with_face_gate(shot, tmp_path, [{"id": "CHAR_ANDRE"}], "CHAR_ANDRE")
        assert noimp["face_gate"]["not_run"].startswith("FACE_GATE_CONTEXT_ERROR")
    assert FI.run_gate(tmp_path / "c.mp4", blocked["face_gate"])["status"] == "NOT_RUN"
    res = FilmQCEngine.evaluate_generated_clip(steady_clip, blocked, min_duration_s=2.0)
    fi = res["metrics"]["face_identity"]
    assert fi["status"] == "NOT_RUN" and fi["reason"].startswith("NO_CHARACTERS")
    assert any(w.startswith("FACE_GATE_NOT_RUN: NO_CHARACTERS") for w in res["warnings"])


# 4. a drift that begins inside the used part is a REJECT, never a trim hint
def test_f4_drift_before_needed_rejects_drift_at_needed_trims():
    s = samples([0.7] * 6 + [0.3] * 4)                                   # first low sample at 3.25 s
    r = FI.judge_face_track(s, needed_s=3.5)
    assert r["status"] == "REJECT" and r["drift_start_s"] == 3.25 and "suggested_trim_out_s" not in r
    ok = FI.judge_face_track(s, needed_s=3.25)
    assert ok["status"] == "PASS" and ok["reason"] == "DRIFT_AFTER_NEEDED" and ok["suggested_trim_out_s"] == 3.25
    assert "suggested_trim_out_s" not in FI.judge_take({"CHAR_ANDRE": s}, needed_s=3.5)


# 5. time without a face does not count towards the drift run
def test_f5_no_face_gaps_do_not_build_a_drift_run():
    gappy = samples([0.7, 0.3, None, 0.3, None, 0.3, 0.7, 0.7])          # three single low frames, each isolated
    assert FI.drift_start(gappy) is None
    assert FI.judge_face_track(gappy)["status"] == "PASS"
    jump = [(0.25, 0.7, None), (0.75, 0.3, None), (2.25, 0.3, None), (2.75, 0.3, None)]   # frames missing in between
    assert FI.drift_start(jump) == 2.25                                  # the run starts after the gap, not at 0.75
    assert FI.drift_start([(0.25, 0.7, None), (0.75, 0.3, None), (1.25, 0.3, None)]) == 0.75   # consecutive: still counts


# 6. drift in the part the engine trims away must not reject the kept window
def test_f6_drift_in_discarded_prefix_is_ignored(steady_clip, gate, monkeypatch):
    s = samples([0.7] + [0.3] * 4 + [0.7] * 5)                           # drift 0.75 .. 2.75 s, clean afterwards
    full = FI.judge_take({"CHAR_ANDRE": s}, needed_s=5.0, lead="CHAR_ANDRE")
    assert full["status"] == "REJECT"
    kept = FI.judge_take({"CHAR_ANDRE": s}, needed_s=5.0, from_s=2.75, lead="CHAR_ANDRE")
    assert kept["status"] == "PASS" and kept["characters"]["CHAR_ANDRE"]["window_from_s"] == 2.75
    assert FI.rejudge(full, needed_s=5.0, from_s=2.75)["status"] == "PASS"
    seen = {}                                                            # the engine hands the take's trim-in to the rejudge
    real = FI.rejudge

    def spy(result, **kw):
        seen.update(kw)
        return real(result, **kw)
    monkeypatch.setattr(FI, "rejudge", spy)
    res = evaluate(steady_clip, gate([0.7] * 10))
    assert seen["from_s"] == pytest.approx(res["metrics"]["trim_window"]["trim_in_s"])
    assert seen["needed_s"] == pytest.approx(res["metrics"]["trim_window"]["trim_out_s"])


# 7. the shared YuNet/SFace instances are never used by two threads at once
def test_f7_detector_calls_are_serialised(monkeypatch):
    import threading
    import time

    class Frame:
        shape = (10, 10, 3)

    class SlowDetector:
        def __init__(self):
            self.owner = None
            self.violations = 0
            self.active = 0
            self.peak = 0

        def setInputSize(self, size):   # noqa: N802 - cv2 API name
            self.owner = threading.get_ident()
            self.active += 1
            self.peak = max(self.peak, self.active)
            time.sleep(0.01)

        def setScoreThreshold(self, v):   # noqa: N802
            time.sleep(0.005)

        def detect(self, frame):
            time.sleep(0.01)
            if self.owner != threading.get_ident():
                self.violations += 1      # another thread re-configured the shared instance in between
            self.active -= 1
            return None, None

    det = SlowDetector()
    monkeypatch.setattr(backend, "_detector", lambda: det)
    threads = [threading.Thread(target=lambda: [backend.detect_faces(Frame()) for _ in range(5)]) for _ in range(6)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert det.violations == 0 and det.peak == 1


# ---- round 3 (Codex re-review of c515b519) ----------------------------------------------------------------------------
def _face(emb, cx=300.0):
    return {"hr": 0.3, "score": 0.9, "emb": emb, "box": (cx, 200.0, 120.0)}


def _run(frames, refs=None):
    refs = refs or {"CHAR_ANDRE": [ANCHOR], "CHAR_JAYLEN": [[0.0, 1.0]]}
    return FI.analyse_clip(Path("x.mp4"), refs, None, frames_fn=lambda c, st: frames,
                           faces_fn=lambda f: f)[0]


# A. a lead that loses its face keeps the track: the face returning at its last position is the lead's, not the supporter's
def test_a_lead_keeps_ownership_across_a_face_gap():
    frames = ([(0.25 + 0.5 * i, [_face(vec(0.9))]) for i in range(3)] + [(1.75, []), (2.25, [])]
              + [(2.75 + 0.5 * i, [_face([0.0, 1.0])]) for i in range(5)])
    tracks = _run(frames)
    andre = [None if a is None else round(a, 2) for _, a, _ in tracks["CHAR_ANDRE"]]
    assert andre == [0.9, 0.9, 0.9, None, None, 0.0, 0.0, 0.0, 0.0, 0.0]
    assert all(a is None for _, a, _ in tracks["CHAR_JAYLEN"])
    assert FI.judge_take(tracks, needed_s=5.25, lead="CHAR_ANDRE")["status"] == "REJECT"
    # a face that returns far from the lead's last box is somebody else: similarity names it
    far = frames[:5] + [(2.75, [_face([0.0, 1.0], cx=2000.0)]), (3.25, [_face([0.0, 1.0], cx=2000.0)])]
    t2 = _run(far)
    assert t2["CHAR_ANDRE"][5][1] is None and t2["CHAR_JAYLEN"][5][1] == pytest.approx(1.0)


# B. a match before trim_in seeds the run: low samples inside the kept window still count
def test_b_low_run_inside_kept_window_counts_without_an_in_window_match():
    s = samples([0.7, 0.3, 0.3, 0.3] + [0.7] * 6)                        # centres 0.25, 0.75, ...; low 0.75 .. 1.75
    assert FI.judge_face_track(s, needed_s=5.0, from_s=0.5)["status"] == "REJECT"
    assert FI.judge_take({"CHAR_ANDRE": s}, needed_s=5.0, from_s=0.5, lead="CHAR_ANDRE")["status"] == "REJECT"
    assert FI.judge_face_track(samples([0.7] * 10), needed_s=5.0, from_s=0.5)["status"] == "PASS"
    # no match anywhere before: the old rule (a take that never matched is judged by the median only) is unchanged
    assert FI.drift_start(samples([0.3, 0.3, 0.7])) is None
    assert FI.drift_start(samples([0.3, 0.3, 0.3]), matched0=True) == 0.25


# C. the cache key follows the engine and the gate version
def test_c_engine_and_gate_version_feed_the_cache_key(tmp_path):
    assert QC_ENGINE_VERSION >= "2026-11-24.4" and FI.GATE_VERSION
    shot = {"shot_id": "S1", "characters_present": []}
    assert FI.build_context(shot, [], None, lead="CHAR_ANDRE")["gate"] == FI.GATE_VERSION
    import muse_studio.cli as cli
    src = Path(cli.__file__).read_text(encoding="utf-8")
    assert '"engine": QC_ENGINE_VERSION' in src and '.get("engine_version") != QC_ENGINE_VERSION' in src


# D (reverted): identity-first assignment hid drift in two ways, so assignment stays position/size based. Known
# limitation, deliberately conservative: two actors who swap places can swap tracks -> a false REJECT (goes to review).
def test_d_known_limitation_actors_swapping_places_may_reject():
    frames = [(0.25 + 0.5 * i, [_face(vec(0.9), cx=100.0 if i < 4 else 220.0),
                                _face([0.0, 1.0], cx=220.0 if i < 4 else 100.0)]) for i in range(8)]
    assert FI.judge_take(_run(frames), needed_s=4.0, lead="CHAR_ANDRE")["status"] == "REJECT"


# Codex round 3, scenario 1: a drifting lead must not be handed a better-looking second face (a supporter who resembles it)
def test_drifting_lead_is_not_given_the_second_best_face():
    frames = [(0.25 + 0.5 * i, [_face(vec(0.9 if i < 3 else 0.3), cx=300.0), _face(vec(0.5), cx=700.0)]) for i in range(8)]
    tracks = _run(frames)
    assert [round(a, 2) for _, a, _ in tracks["CHAR_ANDRE"]][3:] == [0.3] * 5
    assert FI.judge_take(tracks, needed_s=4.0, lead="CHAR_ANDRE")["status"] == "REJECT"


# Codex round 3, scenario 2: a tiny background face that matches the lead must not replace the drifting foreground lead
def test_tiny_background_face_does_not_replace_the_drifting_lead():
    tiny = {"hr": 0.06, "score": 0.9, "emb": vec(0.9), "box": (900.0, 100.0, 30.0)}
    frames = [(0.25 + 0.5 * i, [_face(vec(0.9 if i < 3 else 0.3), cx=300.0), tiny]) for i in range(8)]
    tracks = _run(frames)
    assert [round(a, 2) for _, a, _ in tracks["CHAR_ANDRE"]][3:] == [0.3] * 5
    assert FI.judge_take(tracks, needed_s=4.0, lead="CHAR_ANDRE")["status"] == "REJECT"


# ---- small faces: INCONCLUSIVE_SMALL_FACE (not PASS, not REJECT) ------------------------------------------------------
def _hs(hr, n=6, step=0.5):
    return [[step / 2 + i * step, hr] for i in range(n)]


def test_small_face_drift_with_a_good_keyframe_is_inconclusive_not_reject():
    low = samples([0.75, 0.40, 0.42, 0.41, 0.43, 0.40])      # drift run from 0.75 s
    r = FI.judge_take({"CHAR_ANDRE": low}, lead="CHAR_ANDRE", kf_cos={"CHAR_ANDRE": 0.79}, heights={"CHAR_ANDRE": _hs(0.09)})
    assert r["status"] == FI.INCONCLUSIVE == "INCONCLUSIVE_SMALL_FACE" and r["inconclusive_characters"] == ["CHAR_ANDRE"]
    assert r["reject_characters"] == [] and r["characters"]["CHAR_ANDRE"]["median_face_hr"] == 0.09
    again = FI.rejudge(r, needed_s=None)                    # stored heights + keyframe cos re-judge the same
    assert again["status"] == FI.INCONCLUSIVE


def test_normal_size_face_or_off_identity_keyframe_or_unknown_size_keeps_reject():
    low = samples([0.75, 0.40, 0.42, 0.41, 0.43, 0.40])
    ok = dict(lead="CHAR_ANDRE")
    assert FI.judge_take({"CHAR_ANDRE": low}, kf_cos={"CHAR_ANDRE": 0.79}, heights={"CHAR_ANDRE": _hs(0.30)}, **ok)["status"] == "REJECT"
    assert FI.judge_take({"CHAR_ANDRE": low}, kf_cos={"CHAR_ANDRE": 0.55}, heights={"CHAR_ANDRE": _hs(0.09)}, **ok)["status"] == "REJECT"
    assert FI.judge_take({"CHAR_ANDRE": low}, kf_cos={"CHAR_ANDRE": None}, heights={"CHAR_ANDRE": _hs(0.09)}, **ok)["status"] == "REJECT"
    assert FI.judge_take({"CHAR_ANDRE": low}, kf_cos={"CHAR_ANDRE": 0.79}, **ok)["status"] == "REJECT"   # old result, no heights
    mixed = FI.judge_take({"CHAR_ANDRE": low, "CHAR_BRYCE": samples([0.2] * 6)}, kf_cos={"CHAR_ANDRE": 0.79, "CHAR_BRYCE": 0.8},
                          heights={"CHAR_ANDRE": _hs(0.09), "CHAR_BRYCE": _hs(0.4)}, lead="CHAR_ANDRE")
    assert mixed["status"] == "REJECT" and mixed["reject_characters"] == ["CHAR_BRYCE"]    # a real reject elsewhere wins


def test_analyse_clip_records_face_heights():
    frames = [(0.25, "a"), (0.75, "b")]
    faces = lambda f: [{"hr": 0.1 if f == "a" else 0.2, "score": 0.9, "emb": vec(0.7), "box": (100.0, 100.0, 50.0)}]
    out = {}
    FI.analyse_clip(Path("x.mp4"), {"CHAR_ANDRE": [ANCHOR]}, None, frames_fn=lambda c, s: frames, faces_fn=faces, heights_out=out)
    assert out == {"CHAR_ANDRE": [[0.25, 0.1], [0.75, 0.2]]}


def test_close_up_of_a_different_face_after_a_wide_shot_is_still_a_reject():
    # 10 wide-shot samples that match, then 6 large-face samples that do not: the drift is on LARGE faces
    sims = [0.7] * 10 + [0.1] * 6
    hts = [[0.25 + i * 0.5, 0.06 if i < 10 else 0.35] for i in range(16)]
    r = FI.judge_take({"CHAR_ANDRE": samples(sims)}, lead="CHAR_ANDRE", kf_cos={"CHAR_ANDRE": 0.8}, heights={"CHAR_ANDRE": hts})
    assert r["status"] == "REJECT" and r["reject_characters"] == ["CHAR_ANDRE"]
    small = [[0.25 + i * 0.5, 0.06] for i in range(16)]            # same drift on small faces only -> inconclusive
    r2 = FI.judge_take({"CHAR_ANDRE": samples(sims)}, lead="CHAR_ANDRE", kf_cos={"CHAR_ANDRE": 0.8}, heights={"CHAR_ANDRE": small})
    assert r2["status"] == FI.INCONCLUSIVE
