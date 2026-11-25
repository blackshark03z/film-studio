"""T2 framing gate: lead framings the face gate cannot verify are settled from the beat TEXT before any still.

Owner 2026-11-25: never push shots to MCU/CU; only face-needed shots (dialogue single, emotion) are restaged (camera
only, at most Medium Shot); wides, back/OTS shots and inserts keep their framing and get lead_face_required: false.
Everything runs under tmp_path; no face model, no provider."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from muse_studio import cli
from muse_studio.core import framing_gate as fg
from muse_studio.core import kf_face_check as K
from muse_studio.core import kf_staging
from muse_studio.core import lane_plan as lp
from muse_studio.tests.test_parallel_pool_nx6 import _make_clean_16_9_png

LEAD, OTHER = "CHAR_ANDRE", "CHAR_BRYCE"
BIBLE = {
    "project_title": "T2 fixture",
    "characters": [
        {"id": LEAD, "name": "Andre Quinn", "role": "lead", "look_verbatim": "tall farmer in a denim jacket",
         "anchor_image": "andre.png", "axis_gaze": "looking screen-right"},
        {"id": OTHER, "name": "Bryce", "look_verbatim": "young boxer in a red hoodie", "anchor_image": "bryce.png",
         "axis_gaze": "looking screen-left"},
    ],
    "locations": [{"id": "LOC_FARM", "name": "Farm", "look_verbatim": "a red barn and a muddy yard",
                   "set_facts": ["barn door left"]}],
}


def _beat(bid, framing="Medium Shot", present=(LEAD,), **over):
    b = {"beat_id": bid, "chapter_id": "CH01", "location": "LOC_FARM", "characters_present": list(present),
         "framing": framing, "camera_angle": "eye level", "action_summary": "Andre stands by the fence.",
         "opening_state": "Andre stands by the fence.", "speaker": None, "dialogue": None, "narration": None}
    b.update(over)
    return b


BEATS = [
    _beat("B01", "Wide Shot"),                                                          # wide, no face needed
    _beat("B02", "Wide Shot", speaker=LEAD, dialogue="We hold the line."),               # wide dialogue single
    _beat("B03", "Full shot", action_summary="Andre reads the letter; his eyes well up."),  # wide emotion beat
    _beat("B04", "Insert close-up", action_summary="Andre's hands grip the rope."),      # insert
    _beat("B05", opening_state="Andre seen from behind, facing the field."),             # back, no face needed
    _beat("B06", present=(LEAD, OTHER), speaker=OTHER, dialogue="You ready?",            # OTS onto Bryce
          camera_angle="over Andre's shoulder onto Bryce"),
    _beat("B07", "Wide Shot", present=(OTHER,), action_summary="Bryce shadowboxes."),    # no lead
    _beat("B08", speaker=LEAD, dialogue="Morning."),                                     # medium dialogue: fine
    _beat("B09", opening_state="Andre stands with his back to the camera.",              # back + dialogue single
          speaker=LEAD, dialogue="Not today."),
    _beat("B10", "Wide establishing shot", action_summary="Andre walks across the yard."),  # establishing / travel
]


def _a(bid):
    lead, chars = fg._lead_of(BEATS, BIBLE)
    return fg.assess(next(b for b in BEATS if b["beat_id"] == bid), lead, chars)


# ------------------------------------------------------------------------------------------------- per-shot rules
@pytest.mark.parametrize("bid,verdict,cls", [
    ("B01", fg.NOT_REQUIRED, fg.C_WIDE),
    ("B02", fg.RESTAGE, fg.C_WIDE),
    ("B03", fg.RESTAGE, fg.C_WIDE),
    ("B04", fg.NOT_REQUIRED, fg.C_INSERT),
    ("B05", fg.NOT_REQUIRED, fg.C_BACK),
    ("B06", fg.NOT_REQUIRED, fg.C_SECONDARY),
    ("B07", fg.NOT_LEAD, None),
    ("B08", fg.OK, None),
    ("B09", fg.RESTAGE, fg.C_BACK),
    ("B10", fg.NOT_REQUIRED, fg.C_ESTABLISH),
])
def test_assess_verdicts(bid, verdict, cls):
    a = _a(bid)
    assert a["verdict"] == verdict, a
    assert (cls in a["classes"]) if cls else a["classes"] == []


def test_lead_is_the_bible_role_lead():
    assert fg._lead_of(BEATS, BIBLE)[0] == LEAD


def test_restage_is_camera_only_and_never_tighter_than_a_medium_shot():
    assert _a("B02")["patch"] == {"framing": "Medium Shot"} and "dialogue single" in _a("B02")["face_needed"]
    assert _a("B03")["patch"] == {"framing": "Medium Shot"} and _a("B03")["face_needed"].startswith("emotion")
    b09 = _a("B09")["patch"]
    assert set(b09) == {"camera_angle"} and fg.FACE_READABLE in b09["camera_angle"] and "Andre" in b09["camera_angle"]
    for bid in ("B02", "B03", "B09"):
        f = _a(bid)["patch"].get("framing")
        assert f is None or kf_staging.framing_tier(f) not in ("mcu", "close")
    # not-required verdicts carry no patch: the shot-size mix of the scene is kept
    assert all(_a(b)["patch"] == {} for b in ("B01", "B04", "B05", "B06", "B10"))


def test_declared_flags_win():
    lead, chars = fg._lead_of(BEATS, BIBLE)
    off = fg.assess(_beat("X", "Medium Shot", lead_face_required=False), lead, chars)
    assert off["verdict"] == fg.NOT_REQUIRED and off["classes"] == [fg.C_DECLARED]
    insist = fg.assess(_beat("X", "Insert close-up", action_summary="Andre's hands grip the rope.",
                             lead_face_required=True), lead, chars)
    assert insist["verdict"] == fg.UNRESOLVED
    wide_needed = fg.assess(_beat("X", "Wide Shot", lead_face_required=True), lead, chars)
    assert wide_needed["verdict"] == fg.RESTAGE and wide_needed["patch"] == {"framing": "Medium Shot"}


def test_check_is_hard_under_strict_and_warn_when_opted_out():
    found, summary = fg.check(BEATS, BIBLE)
    codes = {f["beat_id"]: (f["class"], f["severity"]) for f in found}
    assert codes == {"B01": ("FRAMING_GATE_MARK", "HARD"), "B02": ("FRAMING_GATE_RESTAGE", "HARD"),
                     "B03": ("FRAMING_GATE_RESTAGE", "HARD"), "B04": ("FRAMING_GATE_MARK", "HARD"),
                     "B05": ("FRAMING_GATE_MARK", "HARD"), "B06": ("FRAMING_GATE_MARK", "HARD"),
                     "B09": ("FRAMING_GATE_RESTAGE", "HARD"), "B10": ("FRAMING_GATE_MARK", "HARD")}
    assert summary["counts"] == {"NOT_REQUIRED": 5, "RESTAGE": 3, "NOT_LEAD": 1, "OK": 1}
    assert all(f["severity"] == "WARN" for f in fg.check(BEATS, BIBLE, strict=False)[0])


def test_look_head_down_is_a_film_level_warn():
    bible = json.loads(json.dumps(BIBLE))
    bible["characters"][0]["look_verbatim"] = "tall farmer, head kept low, denim jacket"
    found, _ = fg.check(BEATS, bible)
    assert [f["severity"] for f in found if f["class"] == "FRAMING_GATE_LEAD_LOOK_HEAD_DOWN"] == ["WARN"]


# ------------------------------------------------------------------------------------------------ apply / beats.json
def _project(tmp_path: Path, beats=BEATS, bible=BIBLE, wrap=False) -> Path:
    proj = tmp_path / "proj"
    _make_clean_16_9_png(proj / "assets" / "anchors" / "andre.png")
    _make_clean_16_9_png(proj / "assets" / "anchors" / "bryce.png", fg=(90, 160, 60))   # distinct bytes per anchor
    (proj / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    data = {"beats": beats, "meta": {"keep": 1}} if wrap else beats
    (proj / "beats.json").write_text(json.dumps(data), encoding="utf-8")
    return proj


def test_apply_project_restages_marks_keeps_the_rest_and_is_idempotent(tmp_path):
    proj = _project(tmp_path, wrap=True)
    rep = fg.apply_project(proj)
    assert rep["written"] and sorted(r["id"] for r in rep["restaged"]) == ["B02", "B03", "B09"]
    assert sorted(r["id"] for r in rep["marked"]) == ["B01", "B04", "B05", "B06", "B10"]
    data = json.loads((proj / "beats.json").read_text(encoding="utf-8"))
    assert data["meta"] == {"keep": 1}                                   # container shape kept
    by = {b["beat_id"]: b for b in data["beats"]}
    orig = {b["beat_id"]: b for b in BEATS}
    for bid in ("B01", "B04", "B05", "B06", "B10"):                     # framing kept, flag set
        assert by[bid]["lead_face_required"] is False and by[bid]["framing"] == orig[bid]["framing"]
        assert by[bid]["framing_gate"]["action"] == "NOT_REQUIRED"
    assert by["B02"]["framing"] == "Medium Shot" and by["B02"]["framing_gate"]["from"] == {"framing": "Wide Shot"}
    assert fg.FACE_READABLE in by["B09"]["camera_angle"] and by["B09"]["framing"] == "Medium Shot"
    for bid, b in by.items():                                            # the story text is never touched
        for k in ("action_summary", "opening_state", "dialogue", "speaker", "characters_present"):
            assert b[k] == orig[bid][k]
    assert by["B07"] == orig["B07"] and by["B08"] == orig["B08"]         # no-lead and fine shots unchanged
    again = fg.apply_project(proj)
    assert again["changed"] is False and not again["restaged"] and not again["marked"]
    assert fg.check(data["beats"], BIBLE)[0] == []                       # nothing left to settle


def test_cli_framing_gate_check_then_apply(tmp_path, capsys):
    proj = _project(tmp_path)
    assert cli.main(["framing-gate", str(proj)]) == 1                    # read-only: items to settle
    assert json.loads((proj / "beats.json").read_text(encoding="utf-8")) == BEATS
    assert cli.main(["framing-gate", str(proj), "--apply"]) == 0
    assert cli.main(["framing-gate", str(proj)]) == 0
    capsys.readouterr()


def test_cli_framing_gate_apply_fails_on_unresolved(tmp_path, capsys):
    proj = _project(tmp_path, beats=[_beat("B01", "Insert close-up", action_summary="Andre's hands grip the rope.",
                                           lead_face_required=True)])
    assert cli.main(["framing-gate", str(proj), "--apply"]) == 1
    capsys.readouterr()


# --------------------------------------------------------------------------------------------- preflight (before stills)
def _compiled(tmp_path: Path, beats) -> Path:
    proj = _project(tmp_path, beats=beats)
    assert cli.main(["compile", str(proj)]) == 0
    return proj


def _pre(proj, capsys, *flags):
    cli.main(["preflight", str(proj), "--no-srt-gate", *flags])
    out = capsys.readouterr().out
    return json.loads((proj / "preflight_report.json").read_text(encoding="utf-8")), out


def _fg_errors(rep):
    return [e for e in rep["errors"] if str(e.get("error", "")).startswith("FRAMING_GATE")]


def test_preflight_blocks_an_unsettled_wide_lead_before_stills_and_passes_once_applied(tmp_path, capsys):
    beats = [_beat("B01", "Wide Shot"), _beat("B02", "Wide Shot", speaker=LEAD, dialogue="We hold the line."),
             _beat("B03", "Wide Shot", present=(OTHER,), action_summary="Bryce shadowboxes.")]
    proj = _compiled(tmp_path, beats)
    rep, _ = _pre(proj, capsys)
    assert rep["strict_face"] is True
    assert sorted(e["shot_id"] for e in _fg_errors(rep)) == sorted(
        s["shot_id"] for s in json.loads((proj / "shots_manifest.json").read_text(encoding="utf-8"))["shots"]
        if s.get("beat_id") in ("B01", "B02"))                           # the no-lead shot is not flagged
    assert all(e["severity"] == "HARD" for e in _fg_errors(rep))
    rep, out = _pre(proj, capsys, "--no-strict-face")                    # per-film opt-out: reported only
    assert _fg_errors(rep) == [] and rep["framing_gate_warnings"] and "[FRAMING_GATE_WARN]" in out
    assert cli.main(["framing-gate", str(proj), "--apply"]) == 0
    capsys.readouterr()
    assert cli.main(["compile", str(proj)]) == 0
    capsys.readouterr()
    rep, _ = _pre(proj, capsys)
    assert _fg_errors(rep) == [] and rep["framing_gate"]["counts"].get("RESTAGE", 0) == 0
    shots = json.loads((proj / "shots_manifest.json").read_text(encoding="utf-8"))["shots"]
    frames = {s["beat_id"]: s.get("framing") for s in shots}
    assert frames["B01"] == "Wide Shot" and frames["B03"] == "Wide Shot" and frames["B02"] == "Medium Shot"


# ------------------------------------------------------------------------------------------------- lane plan (stills)
def test_lane_plan_refuses_scene_stills_until_the_wide_lead_is_settled(tmp_path):
    proj = _compiled(tmp_path, [_beat("B01", "Wide Shot")])
    assert [f["class"] for f in lp.staging_gate(proj)] == ["FRAMING_GATE_MARK"]
    with pytest.raises(lp.LanePlanError) as e:
        lp.plan(proj, ["scenes"])
    assert e.value.code == "KF_STAGING_BLOCKED" and "FRAMING_GATE_MARK" in e.value.reason
    fg.apply_project(proj)                                               # beats.json flag is read back by beat_id
    assert lp.staging_gate(proj) == []


def test_lane_plan_film_opt_out_skips_the_framing_gate(tmp_path):
    bible = {**BIBLE, "face_gate": {"strict": False, "why": "test"}}
    proj = _project(tmp_path, beats=[_beat("B01", "Wide Shot")], bible=bible)
    assert cli.main(["compile", str(proj)]) == 0
    assert lp.staging_gate(proj) == []


# ---------------------------------------------------------------------------------------------- orchestrator stage 1.5
def _orchestrate(tmp_path: Path, proj: Path) -> dict:
    from muse_studio.core.account_manager import AccountManager
    from muse_studio.core.autoprod_orchestrator import AutoprodOrchestrator
    mgr = AccountManager(storage_file=tmp_path / "accs.json", profiles_dir=tmp_path / "profiles")
    script = tmp_path / "script.txt"
    script.write_text("unused: bible and beats exist (resume)\n", encoding="utf-8")
    return asyncio.run(AutoprodOrchestrator(account_manager=mgr)._run_async(script, proj, simulate=True, use_llm=False))


def test_orchestrator_settles_beats_before_compile_and_blocks_unresolved(tmp_path):
    beats = [_beat("B01", "Wide Shot"),
             _beat("B02", "Insert close-up", action_summary="Andre's hands grip the rope.", lead_face_required=True)]
    proj = _project(tmp_path, beats=beats)
    state = _orchestrate(tmp_path, proj)
    assert state["status"] == "BLOCKED_FRAMING" and state["stage"] == "STAGE_1_5_FRAMING_GATE"
    assert state["framing_gate"]["marked"] == ["B01"] and [u["id"] for u in state["framing_gate"]["unresolved"]] == ["B02"]
    by = {b["beat_id"]: b for b in json.loads((proj / "beats.json").read_text(encoding="utf-8"))}
    assert by["B01"]["lead_face_required"] is False and by["B01"]["framing"] == "Wide Shot"
    assert not (proj / "shots_manifest.json").exists()                  # stopped before compile / any still


# ---------------------------------------------------------------------------------------------- face gate consumers
def test_kf_face_check_skips_not_required_shots(tmp_path):
    proj = _project(tmp_path, beats=[_beat("B01", "Wide Shot", lead_face_required=False), _beat("B02")])
    for sid in ("S1", "S2"):
        _make_clean_16_9_png(proj / "assets" / "keyframes" / f"{sid}.png")
    shots = [{"shot_id": "S1", "beat_id": "B01", "characters_present": [LEAD],
              "first_frame_path": str(proj / "assets" / "keyframes" / "S1.png")},
             {"shot_id": "S2", "beat_id": "B02", "characters_present": [LEAD],
              "first_frame_path": str(proj / "assets" / "keyframes" / "S2.png")}]
    face = {"hr": 0.2, "score": 0.95, "emb": [1.0, 0.0], "box": (100.0, 100.0, 20.0), "yaw": 0.0}
    _, summary = K.check_shots(shots, BIBLE, proj, faces_fn=lambda p: [face], refs_fn=lambda paths: {LEAD: [[1.0, 0.0]]})
    assert summary["not_required"] == ["S1"] and summary["checked"] == 1


def test_take_face_context_drops_or_spares_the_lead_when_not_required(tmp_path):
    from studio_face import face_identity as fi
    proj = _project(tmp_path)
    anchors = proj / "assets" / "anchors"
    chars = BIBLE["characters"]
    solo = fi.build_context({"characters_present": [LEAD], "lead_face_required": False}, chars, anchors, lead=LEAD)
    assert solo["anchors"] == {} and solo["lead_face_required"] is False   # -> NOT_APPLICABLE, nothing to judge
    duo = fi.build_context({"characters_present": [LEAD, OTHER], "lead_face_required": False}, chars, anchors, lead=LEAD)
    assert set(duo["anchors"]) == {LEAD, OTHER} and duo["not_judged"] == [LEAD]
    gated = fi.build_context({"characters_present": [LEAD]}, chars, anchors, lead=LEAD)
    assert set(gated["anchors"]) == {LEAD} and "not_judged" not in gated
    assert fi.run_gate(Path("missing.mp4"), solo)["status"] == fi.NOT_APPLICABLE


def test_qc_face_gate_context_reads_the_beat_flag(tmp_path):
    proj = _project(tmp_path, beats=[_beat("B01", "Wide Shot", lead_face_required=False)])
    shot = {"shot_id": "S1", "beat_id": "B01", "characters_present": [LEAD]}
    out = cli._with_face_gate(shot, proj, BIBLE["characters"], LEAD)
    assert "face_gate" not in out                                          # lead-only, not required: no gate


# ------------------------------------------------------------------------------------------------------ strict default
def test_strict_face_resolution():
    assert fg.strict_face({}) is True and fg.strict_face(None) is True
    assert fg.strict_face({"face_gate": {"strict": False}}) is False
    assert fg.strict_face({"face_gate": {"strict": False}}, True) is True
    assert fg.strict_face({}, False) is False
