"""T2 framing gate: lead framings the face gate cannot verify are settled from the beat TEXT before any still.

Owner 2026-11-25: never push shots to MCU/CU; only face-needed shots (dialogue single, emotion) are restaged (camera
only, the shot size is never changed); wides, back/OTS shots and inserts keep their framing and get
lead_face_required: false.
Review 2026-11-25 (H1-H3, M1-M3, L1): compiler/staging shots are never findings; beats with a bound still are frozen;
a bible without ``face_gate`` is legacy (WARN) until the first apply before stills; not-required lead shots run the face
gate advisory; this gate's own marks are re-assessed. Codex re-review (T2b H2): the gate never tightens a wide, not even
for a dialogue single (size kept, advice for T5; a declared true on a wide is UNRESOLVED).
Everything runs under tmp_path; no face model, no provider."""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
from pathlib import Path

import pytest

from muse_studio import cli
from muse_studio.core import framing_gate as fg
from muse_studio.core import kf_face_check as K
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
STRICT = {**BIBLE, "face_gate": {"strict": True}}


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
    ("B02", fg.NOT_REQUIRED, fg.C_WIDE),          # T2b H2: a wide dialogue single keeps its size
    ("B03", fg.NOT_REQUIRED, fg.C_WIDE),          # M3: an emotion read on a wide is not restaged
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


@pytest.mark.parametrize("text,present,blocked", [
    ("Andre faces the lens; Jaylen seen from behind.", (LEAD, "CHAR_JAYLEN"), False),
    ("Andre watches Jaylen seen from behind.", (LEAD, "CHAR_JAYLEN"), False),
    ("Jaylen seen from behind while Andre faces the lens.", (LEAD, "CHAR_JAYLEN"), False),
    ("Jaylen faces Andre, with his back to the camera.", (LEAD, "CHAR_JAYLEN"), False),
    ("Andre faces the lens, Jaylen stands with his back to the camera.", (LEAD, "CHAR_JAYLEN"), False),
    ("Jaylen faces the lens; Andre seen from behind.", (LEAD, "CHAR_JAYLEN"), True),
    ("Andre, with his back to the camera, watches Jaylen.", (LEAD, "CHAR_JAYLEN"), True),
    ("Seen from behind, Andre faces the fence while Jaylen faces the lens.", (LEAD, "CHAR_JAYLEN"), True),
    ("Andre stands with his back to the camera.", (LEAD,), True),
    ("Seen from behind, standing by the fence.", (LEAD,), True),
    ("Seen from behind, standing by the fence.", (LEAD, "CHAR_JAYLEN"), False),
])
def test_back_to_camera_is_attributed_to_its_subject(text, present, blocked):
    bible = {**BIBLE, "characters": [*BIBLE["characters"], {"id": "CHAR_JAYLEN", "name": "Jaylen"}]}
    beat = _beat("BACK", present=present, opening_state=text, lead_face_required=True)
    a = fg.assess(beat, LEAD, bible["characters"])
    assert (fg.C_BACK in a["classes"]) is blocked, a
    findings, _ = fg.check([beat], bible, strict=True)
    assert any(f["severity"] == "HARD" and fg.C_BACK in f["classes"] for f in findings) is blocked


def test_restage_is_camera_only_and_never_changes_the_shot_size():
    b09 = _a("B09")["patch"]
    assert set(b09) == {"camera_angle"} and fg.FACE_READABLE in b09["camera_angle"] and "Andre" in b09["camera_angle"]
    assert all("framing" not in _a(b["beat_id"])["patch"] for b in BEATS)
    # not-required verdicts carry no patch: the shot-size mix of the scene is kept
    assert all(_a(b)["patch"] == {} for b in ("B01", "B02", "B03", "B04", "B05", "B06", "B10"))
    b02 = _a("B02")                                     # the face-needed wide: size kept, advice left for T5
    assert "dialogue single" in b02["face_needed"] and b02["advice"] == fg.ADVICE_WIDE
    assert "advice" not in _a("B01")


def test_declared_flags_win():
    lead, chars = fg._lead_of(BEATS, BIBLE)
    off = fg.assess(_beat("X", "Medium Shot", lead_face_required=False), lead, chars)
    assert off["verdict"] == fg.NOT_REQUIRED and off["classes"] == [fg.C_DECLARED]
    insist = fg.assess(_beat("X", "Insert close-up", action_summary="Andre's hands grip the rope.",
                             lead_face_required=True), lead, chars)
    assert insist["verdict"] == fg.UNRESOLVED
    wide_needed = fg.assess(_beat("X", "Wide Shot", lead_face_required=True), lead, chars)
    assert wide_needed["verdict"] == fg.UNRESOLVED and wide_needed["patch"] == {}   # never tightened


def test_check_is_hard_under_strict_and_warn_when_opted_out():
    found, summary = fg.check(BEATS, BIBLE)
    codes = {f["beat_id"]: (f["class"], f["severity"]) for f in found}
    assert codes == {"B01": ("FRAMING_GATE_MARK", "HARD"), "B02": ("FRAMING_GATE_MARK", "HARD"),
                     "B03": ("FRAMING_GATE_MARK", "HARD"), "B04": ("FRAMING_GATE_MARK", "HARD"),
                     "B05": ("FRAMING_GATE_MARK", "HARD"), "B06": ("FRAMING_GATE_MARK", "HARD"),
                     "B09": ("FRAMING_GATE_RESTAGE", "HARD"), "B10": ("FRAMING_GATE_MARK", "HARD")}
    assert summary["counts"] == {"NOT_REQUIRED": 7, "RESTAGE": 1, "NOT_LEAD": 1, "OK": 1}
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
    assert rep["written"] and sorted(r["id"] for r in rep["restaged"]) == ["B09"]
    assert sorted(r["id"] for r in rep["marked"]) == ["B01", "B02", "B03", "B04", "B05", "B06", "B10"]
    assert rep["strict_face"] == "enabled" and rep["frozen"] == []      # H3: legacy film opted in before any still
    bible = json.loads((proj / "story_bible.json").read_text(encoding="utf-8"))
    assert bible["face_gate"]["strict"] is True and bible["characters"] == BIBLE["characters"]
    data = json.loads((proj / "beats.json").read_text(encoding="utf-8"))
    assert data["meta"] == {"keep": 1}                                   # container shape kept
    by = {b["beat_id"]: b for b in data["beats"]}
    orig = {b["beat_id"]: b for b in BEATS}
    for bid in ("B01", "B02", "B03", "B04", "B05", "B06", "B10"):        # framing kept, flag set
        assert by[bid]["lead_face_required"] is False and by[bid]["framing"] == orig[bid]["framing"]
        assert by[bid]["framing_gate"]["action"] == "NOT_REQUIRED"
    assert by["B02"]["framing_gate"]["advice"] == fg.ADVICE_WIDE and "dialogue" in by["B02"]["framing_gate"]["face_needed"]
    assert fg.FACE_READABLE in by["B09"]["camera_angle"] and by["B09"]["framing"] == "Medium Shot"
    for bid, b in by.items():                                            # the story text is never touched
        for k in ("action_summary", "opening_state", "dialogue", "speaker", "characters_present"):
            assert b[k] == orig[bid][k]
    assert by["B07"] == orig["B07"] and by["B08"] == orig["B08"]         # no-lead and fine shots unchanged
    again = fg.apply_project(proj)
    assert again["changed"] is False and not again["restaged"] and not again["marked"] and not again["unmarked"]
    assert again["strict_face"] == "explicit"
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


def test_preflight_legacy_film_warns_strict_blocks_and_apply_opts_in(tmp_path, capsys):
    beats = [_beat("B01", "Wide Shot"), _beat("B02", "Wide Shot", speaker=LEAD, dialogue="We hold the line."),
             _beat("B03", "Wide Shot", present=(OTHER,), action_summary="Bryce shadowboxes.")]
    proj = _compiled(tmp_path, beats)                                    # legacy bible: no face_gate block
    rep, out = _pre(proj, capsys)
    assert rep["strict_face"] is False                                   # H3: legacy -> WARN, never a surprise HARD
    assert _fg_errors(rep) == [] and rep["framing_gate_warnings"] and "[FRAMING_GATE_WARN]" in out
    rep, _ = _pre(proj, capsys, "--strict-face")
    assert rep["strict_face"] is True
    assert sorted(e["shot_id"] for e in _fg_errors(rep)) == sorted(
        s["shot_id"] for s in json.loads((proj / "shots_manifest.json").read_text(encoding="utf-8"))["shots"]
        if s.get("beat_id") in ("B01", "B02"))                           # the no-lead shot is not flagged
    assert all(e["severity"] == "HARD" for e in _fg_errors(rep))
    assert cli.main(["framing-gate", str(proj), "--apply"]) == 0         # first apply before stills: strict on
    capsys.readouterr()
    assert json.loads((proj / "story_bible.json").read_text(encoding="utf-8"))["face_gate"]["strict"] is True
    assert cli.main(["compile", str(proj)]) == 0
    capsys.readouterr()
    rep, _ = _pre(proj, capsys)
    assert rep["strict_face"] is True
    assert _fg_errors(rep) == [] and rep["framing_gate"]["counts"].get("RESTAGE", 0) == 0
    shots = json.loads((proj / "shots_manifest.json").read_text(encoding="utf-8"))["shots"]
    frames = {s["beat_id"]: s.get("framing") for s in shots}
    assert frames == {"B01": "Wide Shot", "B02": "Wide Shot", "B03": "Wide Shot"}   # T2b H2: no wide tightened


def test_preflight_opt_out_reports_only(tmp_path, capsys):
    proj = _project(tmp_path, beats=[_beat("B01", "Wide Shot")], bible=STRICT)
    assert cli.main(["compile", str(proj)]) == 0
    rep, _ = _pre(proj, capsys)
    assert [e["severity"] for e in _fg_errors(rep)] == ["HARD"]
    rep, out = _pre(proj, capsys, "--no-strict-face")                    # per-film opt-out: reported only
    assert _fg_errors(rep) == [] and rep["framing_gate_warnings"] and "[FRAMING_GATE_WARN]" in out


# ------------------------------------------------------------------------------------------------- lane plan (stills)
def test_lane_plan_refuses_scene_stills_until_the_wide_lead_is_settled(tmp_path):
    proj = _project(tmp_path, beats=[_beat("B01", "Wide Shot")], bible=STRICT)
    assert cli.main(["compile", str(proj)]) == 0
    assert [f["class"] for f in lp.staging_gate(proj)] == ["FRAMING_GATE_MARK"]
    with pytest.raises(lp.LanePlanError) as e:
        lp.plan(proj, ["scenes"])
    assert e.value.code == "KF_STAGING_BLOCKED" and "FRAMING_GATE_MARK" in e.value.reason
    fg.apply_project(proj)                                               # beats.json flag is read back by beat_id
    assert lp.staging_gate(proj) == []


def test_lane_plan_legacy_film_and_opt_out_skip_the_framing_gate(tmp_path):
    legacy = _compiled(tmp_path / "legacy", [_beat("B01", "Wide Shot")])
    assert lp.staging_gate(legacy) == []                                 # H3: legacy film, not strict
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


UNRESOLVED_BEATS = [_beat("B01", "Wide Shot"),
                    _beat("B02", "Insert close-up", action_summary="Andre's hands grip the rope.", lead_face_required=True)]


def test_orchestrator_settles_beats_before_compile_and_blocks_unresolved(tmp_path):
    proj = _project(tmp_path, beats=UNRESOLVED_BEATS)                    # legacy bible, no still yet
    state = _orchestrate(tmp_path, proj)
    assert state["status"] == "BLOCKED_FRAMING" and state["stage"] == "STAGE_1_5_FRAMING_GATE"
    fgs = state["framing_gate"]
    assert fgs["marked"] == ["B01"] and [u["id"] for u in fgs["unresolved"]] == ["B02"]
    assert fgs["report_only"] is False and fgs["written"] is True and fgs["strict_face"] == "enabled"
    by = {b["beat_id"]: b for b in json.loads((proj / "beats.json").read_text(encoding="utf-8"))}
    assert by["B01"]["lead_face_required"] is False and by["B01"]["framing"] == "Wide Shot"
    assert not (proj / "shots_manifest.json").exists()                  # stopped before compile / any still


def _bind_stills(proj: Path, beats, bound: dict) -> None:
    """A compiled manifest (one shot per beat, S<n>) and a keyframes index binding ``{shot_id: still}``."""
    shots = [{**b, "shot_id": f"S{i}"} for i, b in enumerate(beats, 1)]
    (proj / "shots_manifest.json").write_text(json.dumps({"shots": shots}), encoding="utf-8")
    kd = proj / "assets" / "keyframes"
    for still in bound.values():
        _make_clean_16_9_png(kd / still)
    (kd / "keyframes_index.json").write_text(json.dumps(bound), encoding="utf-8")


def test_orchestrator_resume_with_stills_only_reports(tmp_path):
    proj = _project(tmp_path, beats=UNRESOLVED_BEATS, bible=STRICT)
    _bind_stills(proj, UNRESOLVED_BEATS, {"S1": "S1.png"})              # H2: a still exists (resume), bound to B01
    before = (proj / "beats.json").read_bytes()
    state = _orchestrate(tmp_path, proj)
    fgs = state["framing_gate"]
    assert state["status"] == "BLOCKED_FRAMING"                          # B02 has no still: still a blocker
    assert fgs["report_only"] is True and fgs["written"] is False and fgs["frozen"] == ["B01"]
    assert [u["id"] for u in fgs["unresolved"]] == ["B02"]
    assert (proj / "beats.json").read_bytes() == before


def test_resume_frozen_declared_true_wide_stays_frozen_not_blocked(tmp_path):
    """Codex T2c probe: strict project, a Wide beat declaring lead_face_required: true with a bound still. The new
    verdict (UNRESOLVED: a wide is never tightened) must not override the frozen protection on resume."""
    beats = [_beat("B1", "Wide Shot", lead_face_required=True)]
    proj = _project(tmp_path, beats=beats, bible=STRICT)
    _bind_stills(proj, beats, {"S1": "S1.png"})
    lead, chars = fg._lead_of(beats, STRICT)
    assert fg.assess(beats[0], lead, chars)["verdict"] == fg.UNRESOLVED
    rep = fg.apply_project(proj)
    assert rep["unresolved"] == [] and [(r["id"], r["verdict"]) for r in rep["frozen"]] == [("B1", fg.UNRESOLVED)]
    shots = json.loads((proj / "shots_manifest.json").read_text(encoding="utf-8"))["shots"]
    found, _ = fg.check_project_shots(shots, STRICT, proj, strict=True)
    assert [(f["class"], f["severity"]) for f in found] == [("FRAMING_GATE_UNRESOLVED", "WARN")]
    before = (proj / "beats.json").read_bytes()
    state = _orchestrate(tmp_path, proj)
    fgs = state["framing_gate"]
    assert state.get("status") != "BLOCKED_FRAMING", state.get("message")
    assert fgs["report_only"] is True and fgs["frozen"] == ["B1"] and fgs["unresolved"] == []
    assert json.loads((proj / "beats.json").read_bytes()) == json.loads(before)   # the beat is never rewritten


# ------------------------------------------------------------------------------- H1: compiler / staging-made shots
def test_compiler_made_shots_are_never_findings_and_never_written():
    lead, chars = fg._lead_of(BEATS, BIBLE)
    items = [
        _beat("B01__st_ab12", "Wide Shot", staging_plan={"kind": "state_insert", "generated_insert": True}),
        _beat("B02", "Macro Prop Insert", staging={"kind": "source_action"}, cutaway_type="prop_insert",
              shot_role="insert"),
        _beat("B03", "Medium Close-up", cutaway_type="reaction", shot_role="reaction",
              opening_state="Andre seen from behind, facing the field."),
    ]
    verdicts = {i["beat_id"]: fg.assess(i, lead, chars) for i in items}
    assert {k: v["verdict"] for k, v in verdicts.items()} == {"B01__st_ab12": fg.OK, "B02": fg.NOT_REQUIRED,
                                                              "B03": fg.OK}
    assert all(v["classes"] == [fg.C_GENERATED] for v in verdicts.values())
    assert [f for f in fg.check(items, BIBLE)[0] if f["class"].startswith("FRAMING_GATE_")
            and f["class"] != "FRAMING_GATE_LEAD_LOOK_HEAD_DOWN"] == []
    new, rep = fg.apply(items, BIBLE)
    assert new == items and rep["changed"] is False


def test_shot_without_an_authored_beat_is_only_a_warn():
    found, summary = fg.check([{**_beat("B09", "Wide Shot"), "shot_id": "S9"}], BIBLE, beat_ids={"B01"})
    assert [(f["class"], f["severity"]) for f in found] == [("FRAMING_GATE_MARK", "WARN")]
    assert summary["rows"][0]["not_settleable"] == "no authored beat in beats.json"


# ------------------------------------------------------------------------------------- H2: beats with a bound still
def _bound(tmp_path: Path, bible=STRICT) -> Path:
    beats = [_beat("B01", "Wide Shot"), _beat("B02", "Wide Shot", speaker=LEAD, dialogue="We hold the line."),
             _beat("B03", opening_state="Andre stands with his back to the camera.", speaker=LEAD, dialogue="Again.")]
    proj = _project(tmp_path, beats=beats, bible=bible)
    shots = [{**b, "shot_id": f"S{i}", "keyframe_key": f"farm__wide__andre__{i}"} for i, b in enumerate(beats, 1)]
    (proj / "shots_manifest.json").write_text(json.dumps({"shots": shots}), encoding="utf-8")
    kd = proj / "assets" / "keyframes"
    kd.mkdir(parents=True, exist_ok=True)
    (kd / "keyframes_index.json").write_text(json.dumps({"S1": "S1.png", "farm__wide__andre__2": "k2.png"}),
                                             encoding="utf-8")
    return proj


def test_bound_stills_freeze_their_beats_in_check_and_apply(tmp_path):
    proj = _bound(tmp_path)
    beats = json.loads((proj / "beats.json").read_text(encoding="utf-8"))
    frozen = fg.frozen_beats(proj, beats)
    assert set(frozen) == {"B01", "B02"} and "shot id" in frozen["B01"] and "keyframe key" in frozen["B02"]
    shots = json.loads((proj / "shots_manifest.json").read_text(encoding="utf-8"))["shots"]
    found, summary = fg.check_project_shots(shots, STRICT, proj, strict=True)
    assert {f["beat_id"]: f["severity"] for f in found} == {"B01": "WARN", "B02": "WARN", "B03": "HARD"}
    assert sorted(summary["frozen"]) == ["B01", "B02"]
    rep = fg.apply_project(proj)
    assert sorted(r["id"] for r in rep["frozen"]) == ["B01", "B02"] and [r["id"] for r in rep["restaged"]] == ["B03"]
    by = {b["beat_id"]: b for b in json.loads((proj / "beats.json").read_text(encoding="utf-8"))}
    assert by["B01"] == beats[0] and by["B02"] == beats[1]              # a bound still keeps its beat untouched
    assert fg.FACE_READABLE in by["B03"]["camera_angle"] and by["B03"]["framing"] == beats[2]["framing"]


def test_stills_without_a_manifest_freeze_every_beat_and_keep_a_legacy_film_legacy(tmp_path):
    proj = _project(tmp_path, beats=[_beat("B01", "Wide Shot")])          # legacy bible
    _make_clean_16_9_png(proj / "assets" / "keyframes" / "x.png")
    before_beats, before_bible = (proj / "beats.json").read_bytes(), (proj / "story_bible.json").read_bytes()
    assert fg.has_keyframes(proj) and set(fg.frozen_beats(proj, [_beat("B01")])) == {"B01"}
    rep = fg.apply_project(proj)
    assert rep["strict_face"] == "legacy" and [r["id"] for r in rep["frozen"]] == ["B01"] and not rep["written"]
    assert (proj / "beats.json").read_bytes() == before_beats and (proj / "story_bible.json").read_bytes() == before_bible


def test_apply_project_report_only_writes_nothing(tmp_path):
    proj = _project(tmp_path)
    before_beats, before_bible = (proj / "beats.json").read_bytes(), (proj / "story_bible.json").read_bytes()
    rep = fg.apply_project(proj, write=False)
    assert rep["changed"] and rep["written"] is False and rep["strict_face"] == "legacy"
    assert (proj / "beats.json").read_bytes() == before_beats and (proj / "story_bible.json").read_bytes() == before_bible


# ------------------------------------------------------------------------ M2: this gate's own marks are re-assessed
def _machine(beat):
    return {**beat, "lead_face_required": False, "framing_gate": {"action": fg.NOT_REQUIRED, "classes": [fg.C_WIDE]}}


def test_machine_mark_is_reassessed_stale_dropped_and_restage_clears_it():
    lead, chars = fg._lead_of(BEATS, BIBLE)
    stale = _machine(_beat("B01", "Medium Shot"))                        # framing changed by hand: face framed now
    needs = _machine(_beat("B02", opening_state="Andre stands with his back to the camera.", speaker=LEAD,
                           dialogue="We hold the line."))
    still = _machine(_beat("B03", "Wide Shot"))
    author = _beat("B04", "Wide Shot", speaker=LEAD, dialogue="Hi.", lead_face_required=False)   # declared: wins
    assert fg.machine_marked(stale) and not fg.machine_marked(author)
    assert fg.assess(stale, lead, chars)["verdict"] == fg.OK
    assert fg.assess(needs, lead, chars)["verdict"] == fg.RESTAGE
    assert fg.assess(author, lead, chars)["classes"] == [fg.C_DECLARED]
    found, _ = fg.check([stale, needs, still, author], BIBLE)
    assert {f["beat_id"]: (f["class"], f["severity"]) for f in found} == {
        "B01": ("FRAMING_GATE_STALE_MARK", "WARN"), "B02": ("FRAMING_GATE_RESTAGE", "HARD")}
    new, rep = fg.apply([stale, needs, still, author], BIBLE)
    by = {b["beat_id"]: b for b in new}
    assert [r["id"] for r in rep["unmarked"]] == ["B01"] and [r["id"] for r in rep["restaged"]] == ["B02"]
    assert "lead_face_required" not in by["B01"] and "framing_gate" not in by["B01"]
    assert "lead_face_required" not in by["B02"] and fg.FACE_READABLE in by["B02"]["camera_angle"]
    assert by["B03"] == still and by["B04"] == author
    assert fg.apply(new, BIBLE)[1]["changed"] is False


# --------------------------------------------------------------------------------- M3: wides keep their framing
def test_wide_keeps_its_size_even_when_the_beat_needs_the_face():
    lead, chars = fg._lead_of(BEATS, BIBLE)
    emo = _beat("X", "Wide Shot", action_summary="Andre reads the letter; his eyes well up.")
    a = fg.assess(emo, lead, chars)
    assert a["verdict"] == fg.NOT_REQUIRED and a["patch"] == {} and a["advice"] == fg.ADVICE_WIDE
    insist = fg.assess({**emo, "lead_face_required": True}, lead, chars)
    assert insist["verdict"] == fg.UNRESOLVED and insist["patch"] == {}
    med = _beat("Y", "Medium Shot", opening_state="Andre stands with his back to the camera.",
                action_summary="Andre reads the letter; his eyes well up.")
    assert fg.assess(med, lead, chars)["verdict"] == fg.RESTAGE          # a non-wide emotion beat is still restaged


# -------------------------------------------------------------------- L1: locked, atomic, preprod sha kept
def test_apply_project_writes_under_the_lock_atomically_and_keeps_preprod_sha(tmp_path, monkeypatch):
    proj = _project(tmp_path)
    old_beats, old_bible = (proj / "beats.json").read_bytes(), (proj / "story_bible.json").read_bytes()
    (proj / "preprod").mkdir()
    (proj / "preprod" / "manifest.json").write_text(json.dumps({"written": {
        "beats.json": hashlib.sha256(old_beats).hexdigest(), "story_bible.json": "not-the-file-sha"}}), encoding="utf-8")
    seen = []

    @contextlib.contextmanager
    def lock(path):
        seen.append(("enter", (proj / "beats.json").read_bytes() == old_beats))
        yield
        seen.append(("exit", None))

    monkeypatch.setattr(fg, "film_ledger_lock", lock)
    rep = fg.apply_project(proj)
    assert rep["written"] and rep["strict_face"] == "enabled"
    assert seen == [("enter", True), ("exit", None)]                     # every write inside the lock
    written = json.loads((proj / "preprod" / "manifest.json").read_text(encoding="utf-8"))["written"]
    assert written["beats.json"] == hashlib.sha256((proj / "beats.json").read_bytes()).hexdigest()
    assert written["story_bible.json"] == "not-the-file-sha"            # not preprod's file: left alone
    assert (proj / "story_bible.json").read_bytes() != old_bible
    assert list(proj.rglob("*.framing_gate.tmp")) == []


# ---------------------------------------------------------------------------------------------- face gate consumers
def _kf_project(tmp_path):
    proj = _project(tmp_path, beats=[_beat("B01", "Wide Shot", lead_face_required=False), _beat("B02")])
    for sid in ("S1", "S2"):
        _make_clean_16_9_png(proj / "assets" / "keyframes" / f"{sid}.png")
    shots = [{"shot_id": sid, "beat_id": bid, "characters_present": [LEAD],
              "first_frame_path": str(proj / "assets" / "keyframes" / f"{sid}.png")}
             for sid, bid in (("S1", "B01"), ("S2", "B02"))]
    return proj, shots


def _face(hr, emb):
    return {"hr": hr, "score": 0.95, "emb": emb, "box": (100.0, 100.0, 20.0), "yaw": 0.0}


def test_kf_face_check_runs_not_required_shots_advisory(tmp_path):
    proj, shots = _kf_project(tmp_path)
    refs = lambda paths: {LEAD: [[1.0, 0.0]]}                            # noqa: E731
    found, summary = K.check_shots(shots, BIBLE, proj, faces_fn=lambda p: [_face(0.2, [1.0, 0.0])], refs_fn=refs)
    assert summary["not_required"] == ["S1"] and summary["checked"] == 2 and found == []
    assert [r.get("advisory") for r in summary["rows"]] == [True, None]
    # a small off-identity lead face on a not-required shot: recorded, not a finding (the required S2 is one)
    found, summary = K.check_shots(shots, BIBLE, proj, faces_fn=lambda p: [_face(0.08, [0.0, 1.0])], refs_fn=refs)
    assert [f["shot_id"] for f in found] == ["S2"] and summary["rows"][0]["status"] == "ADVISORY"
    # a large wrong face is still a wrong person
    found, _ = K.check_shots(shots, BIBLE, proj, faces_fn=lambda p: [_face(0.3, [0.0, 1.0])], refs_fn=refs)
    assert sorted(f["shot_id"] for f in found) == ["S1", "S2"]
    # a missing still on a not-required shot is not "unmeasured"
    (proj / "assets" / "keyframes" / "S1.png").unlink()
    _, summary = K.check_shots(shots, BIBLE, proj, faces_fn=lambda p: [_face(0.2, [1.0, 0.0])], refs_fn=refs)
    assert summary["unmeasured"] == [] and summary["not_required"] == ["S1"]


def _track(sim, n=7):
    return [(i * 0.5, sim, None) for i in range(n)]


def _heights(hr, n=7):
    return [[i * 0.5, hr] for i in range(n)]


def test_judge_take_advisory_lead():
    from studio_face import face_identity as fi
    small = fi.judge_take({LEAD: _track(0.2)}, lead=LEAD, heights={LEAD: _heights(0.06)}, advisory=[LEAD])
    assert small["status"] == fi.NOT_APPLICABLE and small["reason"] == "LEAD_FACE_NOT_REQUIRED"
    assert small["characters"][LEAD]["status"] == fi.ADVISORY and small["characters"][LEAD]["advisory_status"] == fi.REJECT
    assert small["lead_gate"] == fi.LEAD_NOT_REQUIRED and small["lead_face_required"] is False
    large = fi.judge_take({LEAD: _track(0.2)}, lead=LEAD, heights={LEAD: _heights(0.3)}, advisory=[LEAD])
    assert large["status"] == fi.REJECT and large["characters"][LEAD]["advisory_reject"] == "LARGE_FACE_OFF_IDENTITY"
    unknown = fi.judge_take({LEAD: _track(0.2)}, lead=LEAD, advisory=[LEAD])
    assert unknown["status"] == fi.REJECT                                # size unknown: not spared
    missing = fi.judge_take({LEAD: [(i * 0.5, None, None) for i in range(7)]}, lead=LEAD, advisory=[LEAD])
    assert missing["status"] == fi.NOT_APPLICABLE                        # no lead face at all: recorded, not judged
    duo = fi.judge_take({LEAD: _track(0.2), OTHER: _track(0.8)}, lead=LEAD, heights={LEAD: _heights(0.06)},
                        advisory=[LEAD])
    assert duo["status"] == fi.PASS and duo["advised_characters"] == [LEAD]
    again = fi.rejudge(small, needed_s=None)                             # the QC engine re-judges stored results
    assert again["status"] == fi.NOT_APPLICABLE and again["lead_gate"] == fi.LEAD_NOT_REQUIRED
    assert fi.judge_take({LEAD: _track(0.2)}, lead=LEAD, heights={LEAD: _heights(0.06)})["status"] == fi.REJECT


def test_advisory_lead_large_face_window_is_judged_on_its_own():
    """Codex re-review T2b H1: 6 s take, 8 samples of a 6 % face then 4 samples of a 30 % face, similarity 0.20
    throughout. The median over all drifting samples (6 %) must not hide the sustained large wrong face."""
    from studio_face import face_identity as fi
    sims = _track(0.2, n=12)
    hs = [[i * 0.5, 0.06 if i < 8 else 0.30] for i in range(12)]
    res = fi.judge_take({LEAD: sims, OTHER: _track(0.8, n=12)}, lead=LEAD, heights={LEAD: hs}, advisory=[LEAD])
    lead = res["characters"][LEAD]
    assert res["status"] == fi.REJECT and res["reject_characters"] == [LEAD]
    assert lead["advisory_reject"] == "LARGE_FACE_OFF_IDENTITY" and lead["large_face_run_s"] == 4.0
    assert lead["large_face_run_hr"] == 0.3
    assert fi.rejudge(res, needed_s=None)["status"] == fi.REJECT        # the stored result re-judges the same
    # the large window outside the used window (trim-out at 4 s) is not judged: advisory again, the other passes
    assert fi.rejudge(res, needed_s=4.0)["status"] == fi.PASS
    # one large frame, or large frames split by a no-face gap, is not a sustained run
    one = [[i * 0.5, 0.06 if i < 11 else 0.30] for i in range(12)]
    assert fi.judge_take({LEAD: sims, OTHER: _track(0.8, n=12)}, lead=LEAD, heights={LEAD: one},
                         advisory=[LEAD])["status"] == fi.PASS
    gap = [(t, None if i == 9 else a, k) for i, (t, a, k) in enumerate(sims[:11])]
    hs_gap = [[i * 0.5, 0.06 if i < 8 else 0.30] for i in range(11)]
    assert fi.judge_take({LEAD: gap, OTHER: _track(0.8, n=11)}, lead=LEAD, heights={LEAD: hs_gap},
                         advisory=[LEAD])["status"] == fi.PASS


def test_take_face_context_keeps_the_lead_advisory_when_not_required(tmp_path):
    from studio_face import face_identity as fi
    proj = _project(tmp_path)
    anchors = proj / "assets" / "anchors"
    chars = BIBLE["characters"]
    solo = fi.build_context({"characters_present": [LEAD], "lead_face_required": False}, chars, anchors, lead=LEAD)
    assert set(solo["anchors"]) == {LEAD} and solo["advisory"] == [LEAD] and solo["lead_face_required"] is False
    duo = fi.build_context({"characters_present": [LEAD, OTHER], "lead_face_required": False}, chars, anchors, lead=LEAD)
    assert set(duo["anchors"]) == {LEAD, OTHER} and duo["advisory"] == [LEAD]
    gated = fi.build_context({"characters_present": [LEAD]}, chars, anchors, lead=LEAD)
    assert set(gated["anchors"]) == {LEAD} and "advisory" not in gated and "lead_face_required" not in gated
    res = fi.run_gate(Path("missing.mp4"), solo, refs={LEAD: [[1.0, 0.0]]},
                      frames_fn=lambda clip, step: [(i * 0.5, None) for i in range(7)],
                      faces_fn=lambda frame: [_face(0.06, [0.0, 1.0])])
    assert res["status"] == fi.NOT_APPLICABLE and res["lead_gate"] == fi.LEAD_NOT_REQUIRED   # always recorded
    res = fi.run_gate(Path("missing.mp4"), solo, refs={})
    assert res["status"] == fi.NOT_RUN and res["lead_gate"] == fi.LEAD_NOT_REQUIRED


def test_qc_face_gate_context_reads_the_beat_flag(tmp_path):
    proj = _project(tmp_path, beats=[_beat("B01", "Wide Shot", lead_face_required=False)])
    shot = {"shot_id": "S1", "beat_id": "B01", "characters_present": [LEAD]}
    out = cli._with_face_gate(shot, proj, BIBLE["characters"], LEAD)
    assert out["face_gate"]["lead_face_required"] is False and out["face_gate"]["advisory"] == [LEAD]


# ------------------------------------------------------------------------------------------------------ strict mode
def test_strict_face_resolution():
    assert fg.strict_face({}) is False and fg.strict_face(None) is False   # H3: legacy film
    assert fg.strict_face({"face_gate": {}}) is True and fg.strict_face({"face_gate": {"strict": True}}) is True
    assert fg.strict_face({"face_gate": {"strict": False}}) is False
    assert fg.strict_face({"face_gate": {"strict": False}}, True) is True
    assert fg.strict_face({}, True) is True and fg.strict_face({"face_gate": {"strict": True}}, False) is False


# ------------------------------------------------- Codex re-review T2b H2: a wide dialogue single is never tightened
@pytest.mark.parametrize("framing", ["Wide Shot", "Full shot", "Long shot", "Medium-wide shot"])
def test_wide_dialogue_single_keeps_its_size_through_apply_and_the_orchestrator(tmp_path, framing):
    lead, chars = fg._lead_of(BEATS, BIBLE)
    beat = _beat("B01", framing, speaker=LEAD, dialogue="We hold the line.",
                 opening_state="Andre stands with his back to the camera.")
    a = fg.assess(beat, lead, chars)
    assert a["verdict"] == fg.NOT_REQUIRED and a["patch"] == {} and a["advice"] == fg.ADVICE_WIDE
    proj = _project(tmp_path, beats=[beat])
    state = _orchestrate(tmp_path, proj)                                 # stage 1.5 applies before any still
    assert state["framing_gate"]["restaged"] == [] and state["framing_gate"]["marked"] == ["B01"]
    (b,) = json.loads((proj / "beats.json").read_text(encoding="utf-8"))
    assert b["framing"] == framing and b.get("camera_angle") == beat.get("camera_angle")
    assert b["lead_face_required"] is False and b["framing_gate"]["advice"] == fg.ADVICE_WIDE
