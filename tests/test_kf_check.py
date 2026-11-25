"""V5 keyframe check at lane intake: the pure rules, the NOT_RUN paths and the intake wiring (no models, no real state)."""
from __future__ import annotations

import json

import pytest

from film_pipeline.agentic import kf_check as KC
from film_pipeline.agentic import lane_intake as LI
from s2_lite_support import make_world
from test_s2_lite_intake import FakeMuse
from test_s5_stills_intake import states, stills_run, write_still

CHARS = [
    {"id": "CHAR_ANDRE", "name": "Andre Quinn", "axis_gaze": "looking screen-right"},
    {"id": "CHAR_BRYCE", "name": "Bryce Holden", "axis_gaze": "looking screen-left"},
    {"id": "CHAR_WELLS", "name": "Gavin Wells", "axis_gaze": "looking screen-left"},
    {"id": "CHAR_DOG", "name": "the farm dog", "axis_gaze": "looking screen-left"},
]
TWO = {"shot_id": "S1", "is_multi_person": True, "characters_present": ["CHAR_ANDRE", "CHAR_BRYCE"]}
ONE = {"shot_id": "S2", "is_multi_person": False, "characters_present": ["CHAR_ANDRE"]}


def face(cx: float, who: str | None = None, *, top: float = 0.7, score: float = 0.9, hr: float = 0.3) -> dict:
    """A detected face named ``who`` at cosine ``top`` (others well below), or an unknown face."""
    cos = {c["id"]: 0.2 for c in CHARS if c["id"] != "CHAR_DOG"}
    if who:
        cos[who] = top
    return {"cx": cx, "hr": hr, "score": score, "cos": cos}


# ---- pure rules ----------------------------------------------------------------------------------------------------
def test_side_reads_the_bible_gaze_phrase():
    assert KC.side("looking screen-left") == "left" and KC.side("Screen right, eyes down") == "right"
    assert KC.side("looking at camera") is None and KC.side(None) is None


def test_axis_plan_follows_the_composer_and_is_strict():
    by_id = {c["id"]: c for c in CHARS}
    assert KC.axis_plan(TWO, by_id) == {"CHAR_ANDRE": "left", "CHAR_BRYCE": "right"}
    swapped = {**TWO, "characters_present": ["CHAR_BRYCE", "CHAR_ANDRE"]}
    assert KC.axis_plan(swapped, by_id) == {"CHAR_ANDRE": "left", "CHAR_BRYCE": "right"}
    same_way = {**TWO, "characters_present": ["CHAR_BRYCE", "CHAR_WELLS"]}   # both look screen-left: no plan
    assert KC.axis_plan(same_way, by_id) is None
    assert KC.axis_plan({**TWO, "is_multi_person": False}, by_id) is None
    assert KC.axis_plan(ONE, by_id) is None


def test_named_in_opening_uses_name_words_not_titles():
    shot = {"opening_state": "Bryce's truck idles while Wells waits by the farm gate."}
    assert KC.named_in_opening(shot, CHARS) == {"CHAR_BRYCE", "CHAR_WELLS"}
    assert KC.named_in_opening({"opening_state": "The farm at dawn."}, CHARS) == set()


def test_good_two_shot_passes():
    r = KC.judge_kf(TWO, CHARS, [face(0.3, "CHAR_ANDRE"), face(0.7, "CHAR_BRYCE")])
    assert r["verdict"] == "PASS" and r["reasons"] == []
    assert {k: v["status"] for k, v in r["items"].items()} == {"count": "PASS", "identity": "PASS", "axis": "PASS"}


def test_reversed_pair_fails_axis():
    r = KC.judge_kf(TWO, CHARS, [face(0.3, "CHAR_BRYCE"), face(0.7, "CHAR_ANDRE")])
    assert r["verdict"] == "FAIL" and r["reasons"] == ["AXIS_REVERSED"]


def test_one_identified_on_the_wrong_side_fails_axis():
    r = KC.judge_kf(TWO, CHARS, [face(0.8, "CHAR_ANDRE"), face(0.2)])
    assert r["verdict"] == "FAIL" and r["reasons"] == ["AXIS_SIDE:CHAR_ANDRE"]


def test_no_plan_or_nobody_identified_is_not_run_for_the_axis():
    r = KC.judge_kf({**TWO, "characters_present": ["CHAR_BRYCE", "CHAR_WELLS"]}, CHARS,
                    [face(0.8, "CHAR_BRYCE"), face(0.2, "CHAR_WELLS")])
    assert r["items"]["axis"] == {"status": "NOT_RUN", "reasons": ["AXIS_NO_PLAN"]} and r["verdict"] == "PASS"
    r = KC.judge_kf(TWO, CHARS, [face(0.3), face(0.7)])
    assert r["items"]["axis"]["reasons"] == ["AXIS_UNIDENTIFIED"]


def test_same_character_twice_fails_count():
    r = KC.judge_kf(ONE, CHARS, [face(0.3, "CHAR_ANDRE"), face(0.7, "CHAR_ANDRE")])
    assert r["verdict"] == "FAIL" and r["reasons"] == ["COUNT_DUPLICATE:CHAR_ANDRE"]


def test_extra_face_alone_does_not_fail_count():
    r = KC.judge_kf(ONE, CHARS, [face(0.3, "CHAR_ANDRE"), face(0.7)])
    assert r["verdict"] == "PASS" and r["items"]["count"]["detail"] == "faces 2, humans expected 1"


def test_unplanned_character_fails_identity_only_when_sure():
    r = KC.judge_kf(ONE, CHARS, [face(0.3, "CHAR_ANDRE"), face(0.7, "CHAR_WELLS", top=0.6)])
    assert r["verdict"] == "FAIL" and r["reasons"] == ["IDENTITY_UNEXPECTED:CHAR_WELLS"]
    r = KC.judge_kf(ONE, CHARS, [face(0.3, "CHAR_ANDRE"), face(0.7, "CHAR_WELLS", top=0.5)])   # extras reach 0.51
    assert r["verdict"] == "PASS"
    named = {**ONE, "opening_state": "Wells watches from the porch."}
    assert KC.judge_kf(named, CHARS, [face(0.3, "CHAR_ANDRE"), face(0.7, "CHAR_WELLS", top=0.6)])["verdict"] == "PASS"


def test_a_face_without_margin_is_unknown():
    f = face(0.3, "CHAR_ANDRE", top=0.5)
    f["cos"]["CHAR_BRYCE"] = 0.45   # top-1 only 0.05 above the runner-up
    r = KC.judge_kf(ONE, CHARS, [f])
    assert r["faces"][0]["id"] is None and r["items"]["identity"]["status"] == "NOT_RUN"
    assert r["notes"] == ["IDENTITY_UNCONFIRMED:CHAR_ANDRE"] and r["verdict"] == "PASS"   # count still ran


def test_weak_or_background_faces_are_ignored():
    r = KC.judge_kf(ONE, CHARS, [face(0.3, "CHAR_ANDRE"), face(0.6, "CHAR_ANDRE", score=0.6),
                                 face(0.8, "CHAR_ANDRE", hr=0.05)])
    assert r["verdict"] == "PASS" and len(r["faces"]) == 1


def test_no_face_is_not_run_never_pass():
    r = KC.judge_kf(ONE, CHARS, [])
    assert r["verdict"] == "NOT_RUN" and r["items"]["count"]["reasons"] == ["NO_FACES"]


def test_the_dog_is_never_a_counted_person():
    shot = {"shot_id": "S3", "is_multi_person": True, "characters_present": ["CHAR_ANDRE", "CHAR_DOG"]}
    r = KC.judge_kf(shot, CHARS, [face(0.3, "CHAR_ANDRE")])
    assert r["items"]["count"]["detail"] == "faces 1, humans expected 1" and r["verdict"] == "PASS"


# ---- check_keyframes: NOT_RUN paths and the resend list --------------------------------------------------------------
def write_project(root, shots=(TWO, ONE)):
    root.mkdir(parents=True, exist_ok=True)
    (root / "shots_manifest.json").write_text(json.dumps({"shots": list(shots)}), encoding="utf-8")
    (root / "story_bible.json").write_text(json.dumps({"characters": CHARS}), encoding="utf-8")
    return root


ITEMS = [{"slot_id": "shot_01", "shot_id": "KF_S1", "path": "a.png"},
         {"slot_id": "shot_02", "shot_id": "KF_S2", "path": "b.png"}]


def test_missing_models_is_not_run(tmp_path, monkeypatch):
    pytest.importorskip("cv2")
    monkeypatch.setenv("FILM_PIPELINE_MODELS", str(tmp_path / "no_models"))
    out = KC.check_keyframes(write_project(tmp_path / "p"), ITEMS)
    assert out["status"] == "NOT_RUN" and out["reason"] == "MODELS_MISSING" and out["resend"] == []
    assert [r["verdict"] for r in out["results"]] == ["NOT_RUN", "NOT_RUN"]


@pytest.fixture
def fake_models(monkeypatch):
    pytest.importorskip("cv2")
    from film_pipeline.drama import autoqc
    monkeypatch.setattr(autoqc, "models_available", lambda: True)
    monkeypatch.setattr(KC, "reference_embeddings", lambda muse, chars: {"CHAR_ANDRE": [[1.0]]})


def test_missing_manifest_or_references_is_not_run(tmp_path, monkeypatch, fake_models):
    assert KC.check_keyframes(tmp_path / "empty", ITEMS)["reason"] == "MANIFEST_MISSING"
    monkeypatch.setattr(KC, "reference_embeddings", lambda muse, chars: {})
    out = KC.check_keyframes(write_project(tmp_path / "p"), ITEMS)
    assert out["status"] == "NOT_RUN" and out["reason"] == "NO_REFERENCES"


def test_failed_keyframes_go_on_the_resend_list(tmp_path, monkeypatch, fake_models):
    faces = {"a.png": [face(0.3, "CHAR_BRYCE"), face(0.7, "CHAR_ANDRE")],   # reversed
             "b.png": [face(0.5, "CHAR_ANDRE")], "x.png": None}
    monkeypatch.setattr(KC, "face_features", lambda path, refs: faces[path.name])
    items = ITEMS + [{"slot_id": "shot_03", "shot_id": "CHAR_ANDRE", "path": "c.png"},       # an anchor, not a scene
                     {"slot_id": "shot_04", "shot_id": "KF_S2", "path": "x.png"}]
    out = KC.check_keyframes(write_project(tmp_path / "p"), items)
    assert out["status"] == "RUN" and out["resend"] == ["KF_S1"]
    assert [(r["verdict"], r["notes"][:1]) for r in out["results"]] == [
        ("FAIL", []), ("PASS", []), ("NOT_RUN", ["NOT_A_SCENE_KEYFRAME"]), ("NOT_RUN", ["IMAGE_UNREADABLE"])]


# ---- intake wiring -----------------------------------------------------------------------------------------------
def stills_intake(tmp_path, checker):
    w = make_world(tmp_path, kind="stills")
    assert w.check(0, 1)["go"]
    stills_run(w, [write_still(w, 0), write_still(w, 1)])
    return w, LI.intake_job(w.job["job_key"], store=w.store, broker_db=w.broker.db_path, muse_runner=FakeMuse(w),
                            kf_checker=checker)


def test_intake_records_a_failed_keyframe_for_resend_without_touching_custody(tmp_path):
    seen = []

    def checker(muse_film, items):
        seen.extend(items)
        return {"status": "RUN", "reason": "", "resend": ["S2"],
                "results": [{"slot_id": i["slot_id"], "shot_id": i["shot_id"],
                             "verdict": "FAIL" if i["shot_id"] == "S2" else "PASS"} for i in items]}

    w, out = stills_intake(tmp_path, checker)
    assert [i["slot_id"] for i in seen] == ["shot_01", "shot_02"]
    assert seen[0]["path"].endswith("S1_v1_t1.png") and all(i["take_id"] for i in seen)
    assert states(w) == {"shot_01": ("REGISTERED", "RESULT_EXACT_EVIDENCE"),
                         "shot_02": ("REGISTERED", "RESULT_EXACT_EVIDENCE")}
    assert out["kf_check"]["resend"] == ["S2"] and out["attention"]
    assert {"code": "KF_CHECK_FAIL", "detail": "resend S2"} in out["alarms"]
    saved = json.loads((w.film / "takes" / "jobs" / w.job["job_dir"] / "kf_check.json").read_text(encoding="utf-8"))
    assert saved["resend"] == ["S2"]
    ev = [e for e in w.store.events(job_key=w.job["job_key"]) if e["kind"] == "KF_CHECK"]
    assert len(ev) == 1 and json.loads(ev[0]["payload"])["resend"] == ["S2"]


def test_a_broken_checker_is_not_run_and_the_intake_still_finishes(tmp_path):
    def checker(muse_film, items):
        raise RuntimeError("boom")

    w, out = stills_intake(tmp_path, checker)
    assert out["ok"] and out["state"] == "REGISTERED"
    assert out["kf_check"]["status"] == "NOT_RUN" and out["kf_check"]["reason"].startswith("CHECK_ERROR")
    assert out["kf_check"]["resend"] == [] and not out["attention"]


def test_video_jobs_are_not_keyframe_checked(tmp_path):
    def checker(muse_film, items):
        raise AssertionError("a video job must not be keyframe-checked")

    w = make_world(tmp_path)
    w.clean_run()
    out = LI.intake_job(w.job["job_key"], store=w.store, broker_db=w.broker.db_path, muse_runner=FakeMuse(w),
                        kf_checker=checker)
    assert out["ok"] and out["state"] == "REGISTERED" and "kf_check" not in out


# ---- corrections (auto-resend) ------------------------------------------------------------------------------------
def _fail(*reasons, plan=None):
    return {"verdict": "FAIL", "reasons": list(reasons), "items": {"axis": {"plan": plan}} if plan else {}}


def test_correction_for_each_reason_class():
    assert KC.correction_for(_fail("COUNT_DUPLICATE:CHAR_ANDRE"), CHARS) == (
        "Correction: Each person appears exactly once in the frame: no twins, doubles or mirror copies of anyone.")
    assert KC.correction_for(_fail("IDENTITY_UNEXPECTED:CHAR_WELLS,CHAR_BRYCE"), CHARS) == (
        "Correction: Nobody in the frame looks like Gavin Wells, Bryce Holden; only the characters described here "
        "are present.")
    plan = {"CHAR_BRYCE": "left", "CHAR_ANDRE": "right"}
    want = ("Correction: Strict placement: Bryce Holden stands on the left side of the frame and Andre Quinn on the "
            "right side of the frame.")
    assert KC.correction_for(_fail("AXIS_REVERSED", plan=plan), CHARS) == want
    assert KC.correction_for(_fail("AXIS_SIDE:CHAR_ANDRE", plan=plan), CHARS) == want


def test_correction_for_dedupes_ignores_unknown_and_falls_back_to_the_id():
    both = KC.correction_for(_fail("COUNT_DUPLICATE:CHAR_ANDRE", "SOMETHING_NEW:x", "COUNT_DUPLICATE:CHAR_BRYCE"), CHARS)
    assert both.count("no twins") == 1 and "SOMETHING_NEW" not in both
    assert KC.correction_for(_fail("IDENTITY_UNEXPECTED:CHAR_GHOST"), CHARS).startswith(
        "Correction: Nobody in the frame looks like CHAR_GHOST;")
    assert KC.correction_for(_fail("SOMETHING_NEW:x"), CHARS) == ""
    assert KC.correction_for(_fail("AXIS_REVERSED"), CHARS) == ""   # no plan to name the sides
    assert KC.correction_for({"verdict": "PASS", "reasons": []}, CHARS) == ""


def test_check_keyframes_returns_corrections_for_the_resend_ids(tmp_path, monkeypatch, fake_models):
    faces = {"a.png": [face(0.3, "CHAR_BRYCE"), face(0.7, "CHAR_ANDRE")], "b.png": [face(0.5, "CHAR_ANDRE")]}
    monkeypatch.setattr(KC, "face_features", lambda path, refs: faces[path.name])
    out = KC.check_keyframes(write_project(tmp_path / "p"), ITEMS)
    assert out["resend"] == ["KF_S1"] and list(out["corrections"]) == ["KF_S1"]
    assert out["corrections"]["KF_S1"].startswith("Correction: Strict placement:")
    assert out["results"][0]["correction"] == out["corrections"]["KF_S1"] and "correction" not in out["results"][1]
    assert KC.check_keyframes(tmp_path / "missing", ITEMS)["corrections"] == {}


# ---- lead character: stricter identity threshold ------------------------------------------------------------------
def lead_face(cx: float, top: float) -> dict:
    """A face whose best match is the lead at ``top`` (an unnamed face when ``top`` is under ID_MIN)."""
    return face(cx, "CHAR_ANDRE", top=top)


@pytest.mark.parametrize("top", [0.34, 0.28, 0.49])   # S510 / S610 style keyframes and just under the bar
def test_off_identity_lead_keyframe_fails(top):
    r = KC.judge_kf(ONE, CHARS, [lead_face(0.5, top)], lead="CHAR_ANDRE")
    assert r["verdict"] == "FAIL" and r["reasons"] == ["LEAD_IDENTITY_LOW:CHAR_ANDRE"]
    assert r["items"]["lead"]["cos"] == round(top, 3)
    assert "exact face" in KC.correction_for(r, CHARS)


def test_lead_at_the_threshold_passes_and_stays_off_without_lead():
    assert KC.judge_kf(ONE, CHARS, [lead_face(0.5, KC.LEAD_ID_MIN)], lead="CHAR_ANDRE")["verdict"] == "PASS"
    r = KC.judge_kf(ONE, CHARS, [lead_face(0.5, 0.34)])   # no lead given: behaviour unchanged (0.34 = unknown face)
    assert "lead" not in r["items"] and r["items"]["identity"]["status"] == "NOT_RUN"


def test_lead_check_ignores_the_other_named_character_and_needs_a_face():
    r = KC.judge_kf(TWO, CHARS, [face(0.3, "CHAR_ANDRE", top=0.8), face(0.7, "CHAR_BRYCE")], lead="CHAR_ANDRE")
    assert r["items"]["lead"]["status"] == "PASS"
    only_bryce = KC.judge_kf(TWO, CHARS, [face(0.7, "CHAR_BRYCE")], lead="CHAR_ANDRE")
    assert only_bryce["items"]["lead"] == {"status": "NOT_RUN", "reasons": ["LEAD_NOT_VISIBLE"], "lead": "CHAR_ANDRE"}
    assert KC.judge_kf(ONE, CHARS, [], lead="CHAR_ANDRE")["items"]["lead"]["reasons"] == ["NO_FACES"]
    # S2b: a shot that does not list the film lead is judged on its own lead (here Bryce), no longer skipped
    assert KC.judge_kf({**ONE, "characters_present": ["CHAR_BRYCE"]}, CHARS, [face(0.5)], lead="CHAR_ANDRE")["items"]["lead"]["lead"] == "CHAR_BRYCE"


def test_lead_character_is_explicit_else_most_frequent_human():
    shots = [{"characters_present": ["CHAR_BRYCE", "CHAR_DOG"]}, {"characters_present": ["CHAR_ANDRE", "CHAR_BRYCE"]},
             {"characters_present": ["CHAR_BRYCE"]}, {"characters_present": ["CHAR_ANDRE"]}]
    assert KC.lead_character(shots, CHARS) == "CHAR_BRYCE"                                   # 3 vs 2, the dog never leads
    assert KC.lead_character(shots, CHARS, manifest={"lead": "CHAR_ANDRE"}) == "CHAR_ANDRE"
    assert KC.lead_character(shots, CHARS, bible={"lead": "CHAR_DOG"}) == "CHAR_BRYCE"       # an animal cannot be the lead
    flagged = [{**c, "is_lead": c["id"] == "CHAR_WELLS"} for c in CHARS]
    assert KC.lead_character(shots, flagged) == "CHAR_WELLS"
    tie = [{"characters_present": ["CHAR_WELLS"]}, {"characters_present": ["CHAR_ANDRE"]}]
    assert KC.lead_character(tie, CHARS) == "CHAR_WELLS"                                      # first seen wins a tie
    assert KC.lead_character([], CHARS) is None


def test_check_keyframes_applies_the_lead_threshold(tmp_path, monkeypatch, fake_models):
    faces = {"a.png": [face(0.3, "CHAR_ANDRE", top=0.8), face(0.7, "CHAR_BRYCE")], "b.png": [lead_face(0.5, 0.34)]}
    monkeypatch.setattr(KC, "face_features", lambda path, refs: faces[path.name])
    out = KC.check_keyframes(write_project(tmp_path / "p"), ITEMS)
    assert out["lead"] == "CHAR_ANDRE" and out["resend"] == ["KF_S2"]
    assert out["results"][1]["reasons"] == ["LEAD_IDENTITY_LOW:CHAR_ANDRE"]
    assert "lead_id_min" in out["params"]
