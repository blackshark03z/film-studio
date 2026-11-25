"""L69b keyframe face preflight (``core/kf_face_check.py`` + ``studio_face.face_identity.judge_keyframe_face``) and its
wiring (``cli preflight --strict-face``, ``lane_plan.spec(kind="video", strict_face=...)``), plus the L69a face-away
regex fixes. Fakes only (injected detector / embedder), everything under tmp_path: no models, no sends."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from muse_studio import cli
from muse_studio.core import kf_face_check as K
from muse_studio.core import kf_staging as S
from muse_studio.core import lane_plan as lp
from muse_studio.tests.test_p1_lane_design import _image, _make_project
from muse_studio.tests.test_parallel_pool_nx6 import _make_clean_16_9_png, _seed_manifest_project
from studio_face import face_identity as fi

LEAD = "CHAR_LEAD"
GOOD = [1.0, 0.0, 0.0]      # cos 1.0 to the anchor
OFF = [0.0, 1.0, 0.0]       # cos 0.0 to the anchor
MID = [0.5, 0.8660254, 0.0]  # cos 0.50: on identity (>= FACE_ID_MIN) but under the small-face waiver
REFS = {LEAD: [GOOD]}


def _face(hr=0.2, emb=GOOD, score=0.95, yaw=0.0):
    return {"hr": hr, "score": score, "emb": emb, "box": (100.0, 100.0, 100.0 * hr), "yaw": yaw}


# -------------------------------------------------------------------------------------------- judge_keyframe_face
def test_judge_ok_weak_reasons_and_constants():
    ok = fi.judge_keyframe_face([_face(0.2)], REFS, LEAD)
    assert ok["status"] == "OK" and ok["reasons"] == [] and ok["hr"] == 0.2 and ok["cos"] == 1.0
    small = fi.judge_keyframe_face([_face(fi.SMALL_FACE_HR - 0.01, MID)], REFS, LEAD)
    assert small["status"] == "WEAK" and small["reasons"] == ["SMALL_FACE"]
    off = fi.judge_keyframe_face([_face(0.2, OFF)], REFS, LEAD)
    assert off["status"] == "WEAK" and off["reasons"] == ["OFF_IDENTITY"]
    both = fi.judge_keyframe_face([_face(0.05, OFF)], REFS, LEAD)
    assert both["reasons"] == ["SMALL_FACE", "OFF_IDENTITY"]
    # the thresholds are the take gate's constants, not copies
    assert small["params"]["min_hr"] == fi.SMALL_FACE_HR and small["params"]["min_cos"] == fi.FACE_ID_MIN
    assert small["params"]["face_min_height"] == fi.FACE_MIN_HEIGHT and small["params"]["face_min_score"] == fi.FACE_MIN_SCORE


def test_judge_small_face_waived_by_a_clear_identity_match():
    """WP1 item 1: a medium / two-shot lead face (6-12% of the frame) that matches the anchor at >= 0.55 is not WEAK for
    size; the cosine floor itself (FACE_ID_MIN) is never relaxed, and a waiver under it is impossible."""
    hi = [0.6, 0.8, 0.0]                                    # cos 0.60
    w = fi.judge_keyframe_face([_face(0.08, hi)], REFS, LEAD)
    assert w["status"] == "OK" and w["reasons"] == [] and w["small_face_waived"] is True
    assert w["params"]["waive_cos"] == fi.KF_SMALL_FACE_WAIVE_COS == 0.55
    edge = fi.judge_keyframe_face([_face(0.08, [0.55, (1 - 0.55 ** 2) ** 0.5, 0.0])], REFS, LEAD)      # exactly at the waiver
    assert edge["status"] == "OK" and edge.get("small_face_waived") is True
    under = fi.judge_keyframe_face([_face(0.08, [0.54, (1 - 0.54 ** 2) ** 0.5, 0.0])], REFS, LEAD)     # just under: floor stays
    assert under["reasons"] == ["SMALL_FACE"] and "small_face_waived" not in under
    big = fi.judge_keyframe_face([_face(0.2, hi)], REFS, LEAD)                          # not small: nothing to waive
    assert big["status"] == "OK" and "small_face_waived" not in big
    off = fi.judge_keyframe_face([_face(0.08, OFF)], REFS, LEAD)                       # off identity: never waived
    assert off["reasons"] == ["SMALL_FACE", "OFF_IDENTITY"]
    bare = fi.judge_keyframe_face([_face(0.08, hi)], REFS, LEAD, waive_cos=None)       # opt-out keeps the bare floor
    assert bare["reasons"] == ["SMALL_FACE"]
    low = fi.judge_keyframe_face([_face(0.08, [0.4, 0.9165, 0.0])], REFS, LEAD, waive_cos=0.1)   # clamped to min_cos
    assert low["reasons"] == ["SMALL_FACE", "OFF_IDENTITY"] and "small_face_waived" not in low


def test_check_strict_passes_a_small_on_identity_medium_key(tmp_path):
    """The agy farmer run: a strict-face Medium Two-Shot key with the lead at 8% height and cos 0.6 is not refused."""
    _image(tmp_path / "a.png")
    found, summary = _run(tmp_path, [_shot("S1", tmp_path / "a.png", framing="Medium Two-Shot")],
                          {"a.png": [_face(0.08, [0.6, 0.8, 0.0])]}, strict=True)
    assert found == [] and summary["weak"] == 0
    assert summary["rows"][0]["status"] == "OK" and summary["rows"][0]["small_face_waived"] is True


def test_judge_no_face_and_no_anchor():
    assert fi.judge_keyframe_face([], REFS, LEAD)["reasons"] == ["NO_FACE"]
    assert fi.judge_keyframe_face([_face(fi.FACE_MIN_HEIGHT / 2)], REFS, LEAD)["reasons"] == ["NO_FACE"]   # below candidate size
    assert fi.judge_keyframe_face([_face(score=fi.FACE_MIN_SCORE - 0.1)], REFS, LEAD)["reasons"] == ["NO_FACE"]
    assert fi.judge_keyframe_face([_face()], {}, LEAD)["status"] == fi.NOT_RUN


def test_yaw_ratio():
    assert fi.yaw_ratio([]) is None and fi.yaw_ratio([0, 0, 0, 0]) is None
    assert fi.yaw_ratio([10, 0, 10, 0, 12, 5]) is None                       # zero eye distance
    assert fi.yaw_ratio([40, 50, 60, 50, 50, 70]) == 0.0                     # nose centred
    assert fi.yaw_ratio([40, 50, 60, 50, 60, 70]) == 0.5                     # nose at the left-eye side: turned


# -------------------------------------------------------------------------------------------- check_shots
def _shot(sid, ff, present=(LEAD,), **kw):
    return {"shot_id": sid, "beat_id": sid, "first_frame_path": str(ff), "characters_present": list(present),
            "framing": "Medium Shot", **kw}


def _bible():
    return {"characters": [{"id": LEAD, "name": "Lead", "anchor_image": "lead.png"}]}


def _project(tmp_path: Path) -> Path:
    proj = tmp_path / "proj"
    _make_clean_16_9_png(proj / "assets" / "anchors" / "lead.png")
    return proj


def _run(tmp_path, shots, faces, **kw):
    """check_shots with the injected detector: ``faces[path.name]`` is the list of faces of that still."""
    proj = _project(tmp_path)
    return K.check_shots(shots, _bible(), proj, faces_fn=lambda p: faces[p.name], refs_fn=lambda paths: REFS, **kw)


def test_check_flags_weak_lead_only_and_reports_numbers(tmp_path):
    for n in ("a.png", "b.png", "c.png"):
        _image(tmp_path / n)
    shots = [_shot("S1", tmp_path / "a.png"), _shot("S2", tmp_path / "b.png"), _shot("S3", tmp_path / "c.png")]
    faces = {"a.png": [_face(0.2)], "b.png": [_face(0.05, MID)], "c.png": []}
    found, summary = _run(tmp_path, shots, faces)
    assert [f["shot_id"] for f in found] == ["S2", "S3"]
    assert {f["class"] for f in found} == {K.CODE} and {f["severity"] for f in found} == {"WARN"}
    assert found[0]["reasons"] == ["SMALL_FACE"] and "5.0%" in found[0]["finding"] and "cos to anchor 0.50" in found[0]["finding"]
    assert found[1]["reasons"] == ["NO_FACE"]
    assert (summary["checked"], summary["weak"], summary["skipped"]) == (3, 2, None)
    assert {r["shot_id"]: r["status"] for r in summary["rows"]} == {"S1": "OK", "S2": "WEAK", "S3": "WEAK"}


def test_check_strict_makes_findings_hard(tmp_path):
    _image(tmp_path / "a.png")
    found, _ = _run(tmp_path, [_shot("S1", tmp_path / "a.png"), _shot("S2", tmp_path / "a.png")],
                    {"a.png": [_face(0.01 + fi.FACE_MIN_HEIGHT, MID)]}, strict=True)
    assert found and {f["severity"] for f in found} == {"HARD"}


def test_check_skips_inserts_non_lead_and_missing_keyframes(tmp_path):
    _image(tmp_path / "a.png")
    shots = [_shot("S1", tmp_path / "a.png"),                                               # lead, weak
             _shot("S2", tmp_path / "a.png", framing="Macro Prop Insert"),                   # insert
             _shot("S3", tmp_path / "a.png", cutaway_type="prop_insert"),                    # insert
             _shot("S4", tmp_path / "a.png", present=("CHAR_OTHER",)),                       # the lead is not in it
             _shot("S5", tmp_path / "missing.png"),                                          # no still yet
             _shot("S6", "")]
    found, summary = _run(tmp_path, shots, {"a.png": []})
    assert [f["shot_id"] for f in found] == ["S1"] and summary["checked"] == 1


def test_check_only_ids_limits_but_keeps_the_film_lead(tmp_path):
    _image(tmp_path / "a.png")
    shots = [_shot("S1", tmp_path / "a.png"), _shot("S2", tmp_path / "a.png")]
    found, summary = _run(tmp_path, shots, {"a.png": []}, only_ids=["S2"])
    assert [f["shot_id"] for f in found] == ["S2"] and summary["checked"] == 1


def test_check_without_models_is_an_explicit_skip(tmp_path, monkeypatch):
    import studio_face.backend as be
    monkeypatch.setattr(be, "models_available", lambda: False)
    _image(tmp_path / "a.png")
    found, summary = K.check_shots([_shot("S1", tmp_path / "a.png")], _bible(), _project(tmp_path))
    assert found == [] and summary["skipped"] == "MODELS_MISSING" and K.unverified(summary)
    assert not K.unverified({"skipped": "NO_LEAD"}) and not K.unverified({"skipped": None})


def test_check_unmeasurable_lead_shots_count_as_unverified(tmp_path):
    """No anchor embedding or no keyframe: nothing is measured, so strict must not read it as a pass."""
    _image(tmp_path / "a.png")
    proj = _project(tmp_path)
    found, summary = K.check_shots([_shot("S1", tmp_path / "a.png")], _bible(), proj, strict=True,
                                   faces_fn=lambda p: [_face()], refs_fn=lambda paths: {})
    assert found == [] and summary["checked"] == 0 and summary["unmeasured"] == ["S1:NO_ANCHOR_FACE"]
    assert K.unverified(summary) and "S1:NO_ANCHOR_FACE" in K.why_unverified(summary)
    found, summary = K.check_shots([_shot("S2", tmp_path / "gone.png")], _bible(), proj, strict=True,
                                   faces_fn=lambda p: [_face()], refs_fn=lambda paths: REFS)
    assert summary["unmeasured"] == ["S2:NO_KEYFRAME"] and K.unverified(summary)


def test_check_no_lead_is_not_unverified(tmp_path):
    found, summary = K.check_shots([{"shot_id": "S1", "characters_present": []}], {"characters": []}, _project(tmp_path))
    assert found == [] and summary["skipped"] == "NO_LEAD" and not K.unverified(summary)


# -------------------------------------------------------------------------------------------- preflight wiring
def _preflight_project(tmp_path: Path, monkeypatch, weak: bool):
    proj = _seed_manifest_project(tmp_path / "proj", num_shots=2)
    mp = proj / "shots_manifest.json"
    manifest = json.loads(mp.read_text(encoding="utf-8"))
    for i, shot in enumerate(manifest["shots"]):
        kf = _make_clean_16_9_png(proj / "assets" / "keyframes" / f"kf{i}.png")
        shot["first_frame_path"] = str(kf)
        shot["characters_present"] = [LEAD]
    mp.write_text(json.dumps(manifest), encoding="utf-8")
    real = K.check_shots
    faces = {"kf0.png": [_face(0.2)], "kf1.png": [_face(0.04)] if weak else [_face(0.2)]}
    monkeypatch.setattr(K, "check_shots", lambda *a, **k: real(*a, faces_fn=lambda p: faces[p.name],
                                                                refs_fn=lambda paths: REFS, **k))
    return proj


def _pre(proj, capsys, *flags):
    rc = cli.main(["preflight", str(proj), "--no-srt-gate", *flags])
    out = capsys.readouterr().out
    return rc, json.loads((proj / "preflight_report.json").read_text(encoding="utf-8")), out


def test_preflight_no_strict_face_warns_and_does_not_block(tmp_path, monkeypatch, capsys):
    proj = _preflight_project(tmp_path, monkeypatch, weak=True)
    rc, rep, out = _pre(proj, capsys, "--no-strict-face")
    assert not [e for e in rep["errors"] if "KF_LEAD_FACE" in str(e["error"])]
    assert len(rep["kf_face_warnings"]) == 1 and "KF_LEAD_FACE_WEAK [SHOT_002_CH01]" in rep["kf_face_warnings"][0]
    assert rep["kf_face_check"] == {"checked": 2, "weak": 1, "skipped": None, "unmeasured": [], "not_required": []}
    assert rep["strict_face"] is False and "[KF_FACE_WARN]" in out


def _set_face_gate(proj: Path, block) -> None:
    bp = proj / "story_bible.json"
    bible = json.loads(bp.read_text(encoding="utf-8"))
    bible["face_gate"] = block
    bp.write_text(json.dumps(bible), encoding="utf-8")


def test_preflight_strict_face_follows_the_bible_legacy_film_warns(tmp_path, monkeypatch, capsys):
    proj = _preflight_project(tmp_path, monkeypatch, weak=True)
    rc, rep, _ = _pre(proj, capsys)                     # T2 review H3: no face_gate block = legacy film, WARN only
    assert rep["strict_face"] is False and not [e for e in rep["errors"] if "KF_LEAD_FACE" in str(e["error"])]
    assert len(rep["kf_face_warnings"]) == 1
    _set_face_gate(proj, {"strict": True})              # what `framing-gate --apply` writes before the first still
    rc, rep, _ = _pre(proj, capsys)
    hits = [e for e in rep["errors"] if str(e["error"]).startswith("KF_LEAD_FACE_WEAK")]
    assert rc == 1 and rep["strict_face"] is True and len(hits) == 1 and hits[0]["severity"] == "HARD"


def test_preflight_film_opt_out_in_the_bible_and_cli_wins(tmp_path, monkeypatch, capsys):
    proj = _preflight_project(tmp_path, monkeypatch, weak=True)
    bp = proj / "story_bible.json"
    bible = json.loads(bp.read_text(encoding="utf-8"))
    bible["face_gate"] = {"strict": False}
    bp.write_text(json.dumps(bible), encoding="utf-8")
    rc, rep, _ = _pre(proj, capsys)
    assert rep["strict_face"] is False and not [e for e in rep["errors"] if "KF_LEAD_FACE" in str(e["error"])]
    rc, rep, _ = _pre(proj, capsys, "--strict-face")
    assert rc == 1 and rep["strict_face"] is True


def test_preflight_strict_face_blocks(tmp_path, monkeypatch, capsys):
    proj = _preflight_project(tmp_path, monkeypatch, weak=True)
    rc, rep, out = _pre(proj, capsys, "--strict-face")
    hits = [e for e in rep["errors"] if str(e["error"]).startswith("KF_LEAD_FACE_WEAK")]
    assert rc == 1 and len(hits) == 1 and hits[0]["severity"] == "HARD" and hits[0]["shot_id"] == "SHOT_002_CH01"
    assert rep["kf_face_warnings"] == []


def test_preflight_strict_face_passes_a_clean_film(tmp_path, monkeypatch, capsys):
    proj = _preflight_project(tmp_path, monkeypatch, weak=False)
    rc, rep, _ = _pre(proj, capsys, "--strict-face")
    assert not [e for e in rep["errors"] if "KF_LEAD_FACE" in str(e["error"])]
    assert rep["kf_face_check"]["weak"] == 0


def test_preflight_strict_face_blocks_when_models_are_missing(tmp_path, monkeypatch, capsys):
    import studio_face.backend as be
    proj = _seed_manifest_project(tmp_path / "proj", num_shots=2)
    mp = proj / "shots_manifest.json"
    manifest = json.loads(mp.read_text(encoding="utf-8"))
    for shot in manifest["shots"]:
        shot["characters_present"] = [LEAD]
    mp.write_text(json.dumps(manifest), encoding="utf-8")
    monkeypatch.setattr(be, "models_available", lambda: False)
    rc, rep, out = _pre(proj, capsys, "--no-strict-face")   # opt-out: reported, not blocking
    assert rep["kf_face_check"]["skipped"] == "MODELS_MISSING" and "[KF_FACE_SKIPPED]" in out
    assert not [e for e in rep["errors"] if "KF_LEAD_FACE" in str(e["error"])]
    rc, rep, _ = _pre(proj, capsys)                          # legacy film (no face_gate block): WARN only
    assert not [e for e in rep["errors"] if "KF_LEAD_FACE" in str(e["error"])]
    _set_face_gate(proj, {"strict": True})
    rc, rep, _ = _pre(proj, capsys)                          # strict film blocks
    assert rc == 1 and [e for e in rep["errors"] if str(e["error"]).startswith("KF_LEAD_FACE_UNVERIFIED")]


# -------------------------------------------------------------------------------------------- spec(video) wiring
def _video_project(tmp_path: Path, monkeypatch, faces):
    proj = _make_project(tmp_path)
    _image(proj / "assets" / "keyframes" / "S001.png")
    _image(proj / "assets" / "anchors" / "CHAR_ANDRE.png")
    mp = proj / "shots_manifest.json"
    manifest = json.loads(mp.read_text(encoding="utf-8"))
    manifest["shots"][0]["characters_present"] = ["ANDRE"]
    mp.write_text(json.dumps(manifest), encoding="utf-8")
    real = K.check_shots
    monkeypatch.setattr(K, "check_shots", lambda *a, **k: real(*a, faces_fn=lambda p: faces,
                                                                refs_fn=lambda paths: {"ANDRE": [GOOD]}, **k))
    return proj


def _spec(proj, kind="video", **over):
    kw = dict(kind=kind, ids=["S001"], film_root=proj.parent / "afp_film", wave_id="w01", account_id="acctdry",
              lease_key="dry-lease", epoch=1, muse_tag="studio-rt-20261123-7")
    kw.update(over)
    return lp.spec(proj, **kw)


def test_spec_video_no_strict_face_reports_face_warnings_but_still_builds(tmp_path, monkeypatch):
    proj = _video_project(tmp_path, monkeypatch, [_face(0.04)])
    out = _spec(proj, strict_face=False)
    assert out["ok"] and out["broker_children"] == ["S001_v1_t1=1@S001:v1"]
    assert len(out["face_warnings"]) == 1 and out["face_warnings"][0].startswith("KF_LEAD_FACE_WEAK [S001]")
    assert out["face_check"] == {"checked": 1, "weak": 1, "skipped": None, "unmeasured": [], "not_required": []}


def test_spec_video_strict_face_follows_the_bible_legacy_film_warns(tmp_path, monkeypatch):
    proj = _video_project(tmp_path, monkeypatch, [_face(0.04)])
    out = _spec(proj)                                   # T2 review H3: legacy film (no face_gate block): WARN
    assert out["ok"] and len(out["face_warnings"]) == 1
    _set_face_gate(proj, {"strict": True})
    with pytest.raises(lp.LanePlanError) as e:
        _spec(proj)
    assert e.value.code == "KF_LEAD_FACE_WEAK"


def test_spec_video_strict_face_refuses(tmp_path, monkeypatch):
    proj = _video_project(tmp_path, monkeypatch, [_face(0.04)])
    with pytest.raises(lp.LanePlanError) as e:
        _spec(proj, strict_face=True)
    assert e.value.code == "KF_LEAD_FACE_WEAK" and "S001" in e.value.reason
    assert lp.main_json("spec", proj, kind="video", ids=["S001"], film_root=proj.parent / "afp_film", wave_id="w01",
                        account_id="a", lease_key="k", epoch=1, muse_tag="t", strict_face=True)["code"] == "KF_LEAD_FACE_WEAK"


def test_spec_video_strict_face_passes_a_good_face_and_stills_are_untouched(tmp_path, monkeypatch):
    proj = _video_project(tmp_path, monkeypatch, [_face(0.2)])
    out = _spec(proj, strict_face=True)
    assert out["ok"] and out["face_warnings"] == [] and out["face_check"]["weak"] == 0


def test_spec_video_strict_face_refuses_when_unverified(tmp_path, monkeypatch):
    import studio_face.backend as be
    proj = _make_project(tmp_path)
    _image(proj / "assets" / "keyframes" / "S001.png")
    monkeypatch.setattr(be, "models_available", lambda: False)
    mp = proj / "shots_manifest.json"
    manifest = json.loads(mp.read_text(encoding="utf-8"))
    manifest["shots"][0]["characters_present"] = ["ANDRE"]
    mp.write_text(json.dumps(manifest), encoding="utf-8")
    out = _spec(proj, strict_face=False)                        # opt-out: a skipped check is reported, send allowed
    assert out["face_check"]["skipped"] == "MODELS_MISSING"
    assert _spec(proj)["face_check"]["skipped"] == "MODELS_MISSING"   # legacy film: reported, send allowed
    _set_face_gate(proj, {"strict": True})
    with pytest.raises(lp.LanePlanError) as e:
        _spec(proj)                                             # strict film refuses
    assert e.value.code == "KF_LEAD_FACE_UNVERIFIED"


# -------------------------------------------------------------------------------------------- L69a face-away fixes
@pytest.mark.parametrize("text", ["He does not look away.", "she never once looks away", "He doesn't look away from Bryce",
                                  "lit from behind by the barn lamp", "steps out from behind the door",
                                  "looks down the road toward the town", "gazes down a long corridor"])
def test_face_away_false_positives_are_gone(text):
    assert S.face_away_phrase(text) == ""


@pytest.mark.parametrize("text", ["looks down at his hands", "head bowed over the table", "seen from behind at the window",
                                  "Face is down, shoulders shaking", "gaze averted", "he looks away", "turned away from camera",
                                  "He does not speak; looks away"])
def test_face_away_real_cases_still_match(text):
    assert S.face_away_phrase(text)


def test_check_records_an_opening_state_exemption_instead_of_a_weak_lead(tmp_path):
    """S2b: a lead the shot's own opening_state turns back-to-camera is UNVERIFIED_BY_DESIGN: not WEAK, not unmeasured."""
    _image(tmp_path / "a.png")
    shots = [_shot("S1", tmp_path / "a.png", opening_state="Lead seen from behind, head lifted."),
             _shot("S2", tmp_path / "a.png", opening_state="Lead studies the gate.")]
    found, summary = _run(tmp_path, shots, {"a.png": []})
    assert [f["shot_id"] for f in found] == ["S2"]                       # S2 still has no face: still weak
    rows = {r["shot_id"]: r for r in summary["rows"]}
    assert rows["S1"]["status"] == "UNVERIFIED_BY_DESIGN" and "seen from behind" in rows["S1"]["reason"]
    assert summary["unverified_by_design"] == ["S1"] and summary["checked"] == 1 and summary["weak"] == 1
    assert not K.unverified(summary)                                    # never blocks --strict-face as "unmeasured"


def test_preflight_report_keeps_the_unverified_by_design_shots(tmp_path, monkeypatch, capsys):
    """S2b: the exemption reaches preflight_report.json (not dropped by the summary projection)."""
    proj = _preflight_project(tmp_path, monkeypatch, weak=False)
    mp = proj / "shots_manifest.json"
    manifest = json.loads(mp.read_text(encoding="utf-8"))
    manifest["shots"][0]["opening_state"] = "Lead is seen from behind, head lifted."
    mp.write_text(json.dumps(manifest), encoding="utf-8")
    rc, rep, _ = _pre(proj, capsys, "--no-strict-face")
    assert rep["kf_face_check"].get("unverified_by_design") == [manifest["shots"][0]["shot_id"]]
