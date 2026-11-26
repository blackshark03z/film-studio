"""Blocking & coverage v2: the v1 GAPS (size drift, two-shot bridge, reverse plate, 3-character refs, side-crop KF
check, predated-still retirement). All behind ``world_rules.blocking_v1``; flag-off goldens stay in test_blocking_v1."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from muse_studio.core import blocking

ON = {"world_rules": {"blocking_v1": True}}


# ---------------------------------------------------------------------------------------------- item 1: size drift
@pytest.mark.parametrize("framing,step", [
    ("Wide Establishing Shot", 1.0), ("Wide Shot", 1.0), ("Medium Wide Shot", 2.0), ("Medium Shot", 3.0),
    ("Medium Close-up", 4.0), ("Close-up", 5.0), ("Extreme Close-up", 6.0), ("Medium Two-Shot", 3.0),
    ("Close Two-shot", 4.0), ("Over-the-shoulder Medium Shot", 3.5), ("Insert Shot", None), ("", None),
])
def test_planned_step(framing, step):
    assert blocking.planned_step(framing) == step


def test_measured_step_hits_the_centres_and_is_monotonic():
    for i, c in enumerate(blocking.SIZE_HR_CENTRES):
        assert blocking.measured_step(c) == pytest.approx(i)
    xs = [blocking.measured_step(h / 100) for h in range(1, 80)]
    assert xs == sorted(xs)


@pytest.mark.parametrize("framing,hr,want", [
    ("Wide Shot", 0.066, None),             # drawn as planned
    ("Wide Shot", 0.148, ("MS", "tighter")),   # AP1 S505__dp_arrival1: the wide came back a medium
    ("Medium Shot", 0.266, ("MCU", "tighter")),
    ("Medium Shot", 0.175, None),
    ("Medium Close-up", 0.30, None),         # within one rung of MCU
    ("Close-up", 0.17, ("MS", "wider")),
    ("Medium Two-Shot", 0.148, None),
    ("Insert Shot", 0.5, None),
])
def test_size_drift(framing, hr, want):
    w = blocking.size_drift(framing, [{"hr": hr, "cx": 0.5}, {"hr": hr / 2, "cx": 0.2}])
    if want is None:
        assert w is None
    else:
        assert (w["code"], w["measured_class"], w["direction"]) == ("BLOCKING_SIZE_DRIFT", *want)
        assert w["face_hr"] == round(hr, 3)


def test_size_drift_needs_faces():
    assert blocking.size_drift("Wide Shot", []) is None
    assert blocking.size_drift("Wide Shot", [{"cx": 0.5}]) is None


def _drift_project(tmp_path: Path, *, flag: bool) -> tuple[Path, Path]:
    proj, film = tmp_path / "proj", tmp_path / "film"
    proj.mkdir()
    (proj / "story_bible.json").write_text(json.dumps(ON if flag else {"world_rules": {}}), encoding="utf-8")
    (proj / "shots_manifest.json").write_text(json.dumps({"shots": [
        {"shot_id": "S1", "framing": "Wide Shot"}, {"shot_id": "S2", "framing": "Medium Shot"},
        {"shot_id": "S3", "framing": "Insert Shot"}]}), encoding="utf-8")
    for job, at, hr1 in (("j1", "2026-11-20T00:00:00", 0.07), ("j2", "2026-11-21T00:00:00", 0.20)):
        d = film / "takes" / "jobs" / job
        d.mkdir(parents=True)
        (d / "kf_check.json").write_text(json.dumps({"checked_at": at, "results": [
            {"shot_id": "KF_S1", "path": f"{job}.png", "faces": [{"hr": hr1}]},
            {"shot_id": "KF_S2", "path": f"{job}.png", "faces": [{"hr": 0.16}]},
            {"shot_id": "KF_S3", "path": f"{job}.png", "faces": [{"hr": 0.6}]}]}), encoding="utf-8")
    return proj, film


def test_drift_report_reads_the_latest_check_per_shot(tmp_path):
    proj, film = _drift_project(tmp_path, flag=True)
    rep = blocking.drift_report(proj, film)
    assert rep["enabled"] and rep["checked"] == 3
    assert [(w["shot_id"], w["measured_class"], w["path"]) for w in rep["warnings"]] == [("S1", "MCU", "j2.png")]


def test_drift_report_flag_off_is_empty(tmp_path):
    proj, film = _drift_project(tmp_path, flag=False)
    assert blocking.drift_report(proj, film) == {"flag": "blocking_v1", "enabled": False, "checked": 0,
                                                 "warnings": []}


def test_drift_cli(tmp_path, capsys):
    proj, film = _drift_project(tmp_path, flag=True)
    assert blocking._main(["drift", str(proj), "--film", str(film)]) == 0
    assert json.loads(capsys.readouterr().out)["warnings"][0]["code"] == "BLOCKING_SIZE_DRIFT"


# -------------------------------------------------------------------------------------- item 2: two-shot bridge
from muse_studio.core.director_pass import DirectorPassConfig, run_director_pass  # noqa: E402


def _dp_bible(flag: bool):
    return {
        "characters": [{"id": "CHAR_ANDRE", "name": "Andre Quinn", "axis_gaze": "screen-left"},
                       {"id": "CHAR_BRYCE", "name": "Bryce Holden", "axis_gaze": "screen-right"}],
        "locations": [{"id": "LOC_YARD", "name": "Farmyard", "look_verbatim": "A dusty farmyard with a fence."}],
        "world_rules": {"blocking_v1": True} if flag else {},
    }


def _dp_beats(first_framing="Medium Close-up", first_cast=("CHAR_BRYCE",)):
    base = {"chapter_id": "CH01", "location": "LOC_YARD"}
    return [
        {**base, "beat_id": "B1", "shot_id": "S1", "characters_present": list(first_cast), "speaker": "Bryce Holden",
         "dialogue": "You sold the north field.", "framing": first_framing,
         "action_summary": "Bryce plants his boots in the gravel and folds his arms."},
        {**base, "beat_id": "B2", "shot_id": "S2", "characters_present": ["CHAR_ANDRE"], "speaker": "Andre Quinn",
         "dialogue": "I had to.", "framing": "Medium Close-up",
         "action_summary": "Andre wipes his hands on a rag and does not look up."},
        {**base, "beat_id": "B3", "shot_id": "S3", "characters_present": ["CHAR_BRYCE"], "speaker": "Bryce Holden",
         "dialogue": "Nobody has to.", "framing": "Medium Close-up",
         "action_summary": "Bryce steps closer and points at the barn."},
    ]


def _bridges(rep):
    return [a for a in rep["added"] if a["class"] == "bridge"]


def test_bridge_two_shot_before_crossing_singles_flag_on():
    rep = run_director_pass(_dp_beats(), _dp_bible(True), DirectorPassConfig(adjust_framing=False, max_fill_ratio=1.0))
    br = _bridges(rep)
    assert len(br) == 1 and br[0]["anchor_beat_id"] == "B2" and br[0]["framing"] == "Medium Two-Shot"
    beat = next(b for b in rep["beats"] if b["beat_id"] == br[0]["beat_id"])
    # Bryce (gaze screen-right) stands left, Andre right; the bridge sits at the cut, after Andre's arrival fill
    assert beat["characters_present"] == ["CHAR_BRYCE", "CHAR_ANDRE"]
    assert "Bryce on screen-left and Andre on screen-right" in beat["action_summary"]
    ids = [b["beat_id"] for b in rep["beats"]]
    assert ids[ids.index("B1") + 1:ids.index("B2")] == ["B2__dp_arrival1", beat["beat_id"]]
    assert beat["director_pass"]["class"] == "bridge" and beat["dialogue"] is None


def test_no_bridge_with_flag_off():
    rep = run_director_pass(_dp_beats(), _dp_bible(False), DirectorPassConfig(adjust_framing=False, max_fill_ratio=1.0))
    assert not _bridges(rep)
    assert all(b["director_pass"]["class"] != "bridge" for b in rep["beats"] if b.get("director_pass"))


def test_no_bridge_when_a_two_shot_already_shows_both():
    beats = _dp_beats(first_framing="Medium Two-Shot", first_cast=("CHAR_BRYCE", "CHAR_ANDRE"))
    rep = run_director_pass(beats, _dp_bible(True), DirectorPassConfig(adjust_framing=False, max_fill_ratio=1.0))
    assert not _bridges(rep)


def test_no_bridge_when_the_other_speaker_is_not_in_the_scene_yet():
    beats = _dp_beats()[:1] + [dict(_dp_beats()[1], blocking={"enters": []})]
    beats[0]["blocking"] = {"exits": ["CHAR_BRYCE"]}   # Bryce leaves before Andre's line
    rep = run_director_pass(beats, _dp_bible(True), DirectorPassConfig(adjust_framing=False, max_fill_ratio=1.0))
    assert not _bridges(rep)


def test_bridge_reads_sides_at_the_cut_not_at_the_start_of_the_first_line():
    beats = _dp_beats()
    beats[0]["blocking"] = {"moves": {"CHAR_BRYCE": {"side": "right"}}}   # Bryce crosses to Andre's side during B1
    rep = run_director_pass(beats, _dp_bible(True), DirectorPassConfig(adjust_framing=False, max_fill_ratio=1.0))
    assert not _bridges(rep)   # both screen-right at the cut: no line is crossed there


def test_a_pair_with_geography_does_not_hide_a_later_pair_without_it():
    bible = _dp_bible(True)
    bible["characters"].append({"id": "CHAR_DEB", "name": "Deb Hale", "axis_gaze": "screen-right"})
    base = {"chapter_id": "CH01", "location": "LOC_YARD"}
    beats = [{**base, "beat_id": "B0", "shot_id": "S0", "characters_present": ["CHAR_BRYCE", "CHAR_ANDRE"],
              "framing": "Medium Two-Shot", "action_summary": "Bryce and Andre stand by the fence."}]
    beats += _dp_beats()[:2] + [
        {**base, "beat_id": "B4", "shot_id": "S4", "characters_present": ["CHAR_DEB"], "speaker": "Deb Hale",
         "dialogue": "Both of you, stop.", "framing": "Medium Close-up",
         "action_summary": "Deb walks up from the gate and raises a hand."}]
    beats[1]["characters_present"] = ["CHAR_BRYCE"]
    rep = run_director_pass(beats, bible, DirectorPassConfig(adjust_framing=False, max_fill_ratio=1.0))
    br = _bridges(rep)
    # Bryce/Andre were seen together in B0; the Andre (right) -> Deb (left) cut was never shown together
    beats_by_id = {b["beat_id"]: b for b in rep["beats"]}
    assert [(b["anchor_beat_id"], beats_by_id[b["beat_id"]]["characters_present"]) for b in br] == [
        ("B4", ["CHAR_DEB", "CHAR_ANDRE"])]


def test_no_bridge_for_a_phone_line():
    beats = _dp_beats()
    beats[1]["contract"] = {"mode": "on the phone"}
    rep = run_director_pass(beats, _dp_bible(True), DirectorPassConfig(adjust_framing=False, max_fill_ratio=1.0))
    assert not _bridges(rep)


# ----------------------------------------------------------------------------------------- item 3: reverse plate
import blocking_fixture as fx  # noqa: E402
from muse_studio.core import plate_gate  # noqa: E402


def _setups(tmp_path: Path, reverse: str | None) -> Path:
    setups = tmp_path / "setups"
    fx._noise_png(setups / "LOC_YARD__master_plate.png", 1)
    rev = setups / "LOC_YARD__reverse_plate.png"
    if reverse == "real":
        fx._noise_png(rev, 77)
    elif reverse == "mirror":
        fx._noise_png(rev, 0, mirror_of=setups / "LOC_YARD__master_plate.png")
    elif reverse == "stub":
        rev.write_bytes(b"\x89PNG stub")
    return setups


@pytest.mark.parametrize("reverse,ok,reason", [
    ("real", True, ""), (None, False, "missing"), ("stub", False, "missing"), ("mirror", False, "mirror_of_master"),
])
def test_reverse_plate_status(tmp_path, reverse, ok, reason):
    r = plate_gate.reverse_plate(_setups(tmp_path, reverse), "LOC_YARD")
    assert (r["ok"], r["reason"]) == (ok, reason)
    assert (r["path"] is not None) == ok


def test_blocking_plate_uses_a_real_reverse_plate(tmp_path):
    setups = _setups(tmp_path, "real")
    got, w = plate_gate.blocking_plate(setups, "LOC_YARD", "reverse", fallback="side_right")
    assert got == setups / "LOC_YARD__reverse_plate.png" and w is None


@pytest.mark.parametrize("reverse", [None, "mirror"])
def test_blocking_plate_falls_back_to_the_side_crop_with_a_warning(tmp_path, reverse):
    setups = _setups(tmp_path, reverse)
    got, w = plate_gate.blocking_plate(setups, "LOC_YARD", "reverse", fallback="side_right")
    assert got is not None and got.name.startswith("LOC_YARD__side_right_")
    assert w["code"] == "BLOCKING_REVERSE_PLATE_MISSING" and w["fallback"] == "side_right"
    got, w = plate_gate.blocking_plate(setups, "LOC_YARD", "reverse")   # no fallback: master
    assert got == setups / "LOC_YARD__master_plate.png" and w["fallback"] == "master"


def test_blocking_plate_non_reverse_matches_v1(tmp_path):
    setups = _setups(tmp_path, None)
    assert plate_gate.blocking_plate(setups, "LOC_YARD", "master") == (setups / "LOC_YARD__master_plate.png", None)
    assert plate_gate.blocking_plate(setups, "LOC_YARD", "detail") == (setups / "LOC_YARD__master_plate.png", None)
    side, w = plate_gate.blocking_plate(setups, "LOC_YARD", "side_left")
    assert side.name.startswith("LOC_YARD__side_left_") and w is None
    assert plate_gate.blocking_plate(setups, None, "master") == (None, None)


def test_reverse_plate_warnings_per_shot(tmp_path):
    manifest = {"shots": [
        {"shot_id": "S1", "location": "LOC_YARD", "blocking": {"plate": "reverse", "fallback_plate": "side_left"}},
        {"shot_id": "S2", "location": "LOC_YARD", "blocking": {"plate": "side_left"}},
        {"shot_id": "S3", "location": "LOC_YARD"}]}
    rows = plate_gate.reverse_plate_warnings(manifest, _setups(tmp_path, "mirror"))
    assert [(r["shot_id"], r["reason"], r["fallback"]) for r in rows] == [("S1", "mirror_of_master", "side_left")]
    assert plate_gate.reverse_plate_warnings(manifest, _setups(tmp_path / "ok", "real")) == []


def test_fallback_provenance_flags_a_stale_reverse_still(tmp_path):
    kf_dir = tmp_path / "kf"
    shot = {"shot_id": "S1", "keyframe_key": "KF_REV", "location": "LOC_YARD",
            "blocking": {"plate": "reverse", "fallback_plate": "side_left"}}
    miss = {"code": plate_gate.REVERSE_PLATE_MISSING, "fallback": "side_left", "reason": "missing"}
    plate_gate.note_reverse_fallback(kf_dir, "KF_REV", "S1", miss)
    # reverse plate still missing: the fallback still is what the shot can have, nothing stale
    assert plate_gate.reverse_still_stale(kf_dir, _setups(tmp_path / "none", None), shot, "s.png") is None
    real = _setups(tmp_path / "ok", "real")
    w = plate_gate.reverse_still_stale(kf_dir, real, shot, "s.png")
    assert (w["code"], w["shot_id"], w["kf_id"], w["drawn_on"]) == (plate_gate.REVERSE_STILL_STALE, "S1", "KF_REV",
                                                                     "side_left")
    assert plate_gate.reverse_still_stale(kf_dir, real, {**shot, "blocking": {"plate": "side_left"}}, "s.png") is None
    # replanned on the reverse plate while an older still is still bound by shot id: the entry stays for that one
    plate_gate.note_reverse_fallback(kf_dir, "KF_REV", "S1", None, bound_by_shot_id=True)
    assert plate_gate.reverse_still_stale(kf_dir, real, shot, "s.png") is None              # the key's still: reverse
    w = plate_gate.reverse_still_stale(kf_dir, real, shot, "old.png", bound_by="shot_id")
    assert (w["still"], w["bound_by"]) == ("old.png", "shot_id")
    plate_gate.note_reverse_fallback(kf_dir, "KF_REV", "S1", None)   # binding gone: cleared
    assert plate_gate.reverse_still_stale(kf_dir, real, shot, "old.png", bound_by="shot_id") is None
    assert json.loads((kf_dir / plate_gate.REVERSE_FALLBACK_RECORD).read_text(encoding="utf-8")) == {}


def test_reverse_cli(tmp_path, capsys):
    setups = _setups(tmp_path, None)
    assert plate_gate._main(["reverse", str(setups), "LOC_YARD"]) == 0
    assert json.loads(capsys.readouterr().out) == {"path": None, "ok": False, "reason": "missing"}


# ---------------------------------------------------------------------------------------- item 4: 3-character refs
from muse_studio.core import ref_pack  # noqa: E402

THREE = ["CHAR_A", "CHAR_B", "CHAR_C"]


def _shot(tier, in_frame, cast=None):
    return {"characters_present": list(cast or in_frame), "blocking": {"tier": tier, "in_frame": list(in_frame)}}


def test_group_wide_with_three_in_frame_gets_three_refs():
    shot = _shot("wide", THREE)
    assert ref_pack.still_ref_ids(ON, shot, THREE) == (THREE, [], 3)


def test_three_refs_include_in_frame_people_outside_the_beat_cast():
    shot = _shot("wide", ["CHAR_A", "CHAR_B", "CHAR_C", "CHAR_D"], cast=["CHAR_B"])
    kept, dropped, cap = ref_pack.still_ref_ids(ON, shot, ["CHAR_B"])
    assert (kept, dropped, cap) == (["CHAR_B", "CHAR_A", "CHAR_C"], [], 3)


@pytest.mark.parametrize("bible,shot,route", [
    ({"world_rules": {}}, _shot("wide", THREE), 4),           # flag off: legacy cap
    (ON, _shot("two", THREE), 4),                             # the pair prompt describes 2 people
    (ON, _shot("wide", THREE[:2], cast=THREE), 4),            # fewer than 3 in frame
    (ON, _shot("wide", THREE), 3),                            # route cannot fit 3 characters + the plate
    (ON, {"characters_present": THREE}, 4),                   # no blocking block
])
def test_legacy_cap_of_two(bible, shot, route):
    assert ref_pack.still_ref_ids(bible, shot, THREE, route_limit=route) == (THREE[:2], THREE[2:], 2)


def test_three_refs_plus_plate_fit_the_muse_still_route():
    assert ref_pack.GROUP_STILL_CHARACTERS + 1 <= ref_pack.MAX_STILL_REFS


# ------------------------------------------------------------------------- item 5: KF check on side-crop singles
from PIL import Image, ImageDraw  # noqa: E402


@pytest.mark.parametrize("framing,size", [
    (None, "wide"), ("", "wide"), ("Wide Establishing Shot", "wide"), ("Medium Wide Shot", "wide"),
    ("Medium Shot", "medium"), ("Medium Two-shot", "medium"), ("Over-the-shoulder Medium Shot", "medium"),
    ("Medium Close-up", "tight"), ("Medium Close-up over-the-shoulder", "tight"), ("Close-up", "tight"),
    ("Close-up (top-down insert)", "tight"), ("Insert Shot", "tight"), ("Extreme Close-up", "tight"),
])
def test_kf_size_class(framing, size):
    assert plate_gate.kf_size_class(framing) == size


@pytest.mark.parametrize("own,other,framing,verdict", [
    (0.50, 0.42, None, "match"),     # v1: no framing, 0.05 margin (unchanged)
    (0.42, 0.50, None, "mismatch"),
    (0.42, 0.50, "Medium Shot", "unsure"),       # farmer25 S333-like: -0.08 is noise at medium size
    (0.437, 0.531, "Medium Shot", "unsure"),     # S333 (false mismatch in r2)
    (0.467, 0.596, "Medium Shot", "mismatch"),   # agy S402 (true mismatch)
    (0.008, 0.511, "Close-up", "unsure"),        # S507 (false mismatch in r2, delta -0.50)
    (0.255, 0.547, "Close-up", "unsure"),        # agy S409: close sizes abstain
    (0.90, 0.30, "Wide Shot", "match"),
])
def test_kf_plate_check_margins(monkeypatch, own, other, framing, verdict):
    vals = iter([own, other])
    monkeypatch.setattr(plate_gate, "similarity", lambda *a, **k: next(vals))
    r = plate_gate.kf_plate_check("kf", "own", "other", framing=framing)
    assert r["verdict"] == verdict
    assert ("size" in r) == (framing is not None)
    assert (r.get("reason") == "close_frame") == (plate_gate.kf_size_class(framing) == "tight")


def test_kf_plate_check_explicit_margin_still_wins(monkeypatch):
    vals = iter([0.0, 0.5])
    monkeypatch.setattr(plate_gate, "similarity", lambda *a, **k: next(vals))
    assert plate_gate.kf_plate_check("kf", "o", "x", margin=0.05, framing="Close-up")["verdict"] == "mismatch"


def _single_on(plate: Path, out: Path, *, box: tuple[float, float, float, float]) -> Path:
    """A side single drawn on ``plate``: a person-sized block (profile / three-quarter body) over the set."""
    im = Image.open(plate).convert("RGB")
    w, h = im.size
    ImageDraw.Draw(im).rectangle([int(box[0] * w), int(box[1] * h), int(box[2] * w), int(box[3] * h)],
                                 fill=(182, 140, 120))
    im.save(out)
    return out


def test_side_crop_single_matches_its_own_side_plate(tmp_path):
    setups = tmp_path / "setups"
    fx._noise_png(setups / "LOC_X__master_plate.png", 5)
    left = plate_gate.ensure_side_plate(setups, "LOC_X", "left")
    right = plate_gate.ensure_side_plate(setups, "LOC_X", "right")
    # medium profile single on the left crop: the set still shows around the person
    ms = _single_on(left, tmp_path / "ms.png", box=(0.55, 0.25, 0.80, 1.0))
    r = plate_gate.kf_plate_check(ms, left, right, framing="Medium Shot")
    assert r["verdict"] in ("match", "unsure") and r["delta"] > 0
    # the same single checked against the wrong side is never a confident match
    assert plate_gate.kf_plate_check(ms, right, left, framing="Medium Shot")["verdict"] != "match"
    # three-quarter close-up: the person fills the frame -> abstain instead of a false mismatch
    cu = _single_on(right, tmp_path / "cu.png", box=(0.15, 0.05, 0.85, 1.0))
    r = plate_gate.kf_plate_check(cu, left, right, framing="Close-up")
    assert (r["verdict"], r["reason"]) == ("unsure", "close_frame")


# ---------------------------------------------------------------------------- item 6: retire predated stills tool
import importlib.util  # noqa: E402

from muse_studio.core.screenplay_compiler import ScreenplayCompiler  # noqa: E402


def _retire_tool():
    path = Path(__file__).resolve().parents[3] / "tools" / "retire_predated_stills.py"
    spec = importlib.util.spec_from_file_location("retire_predated_stills", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _predated_project(tmp_path):
    project = fx.make_project(tmp_path / "p", blocking=True)
    _, _, manifest = ScreenplayCompiler.compile_project_dir(project)
    sid = next(s["shot_id"] for s in manifest["shots"] if s["beat_id"] == "B3")
    kf_dir = project / "assets" / "keyframes"
    old = kf_dir / "old_still.png"
    fx._noise_png(old, 9)
    index = {sid: str(old)}
    (kf_dir / "keyframes_index.json").write_text(json.dumps(index), encoding="utf-8")
    _, _, manifest = ScreenplayCompiler.compile_project_dir(project)
    (project / "shots_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return project, sid, old, index


def test_retire_dry_run_lists_and_writes_nothing(tmp_path, capsys):
    tool = _retire_tool()
    project, sid, old, index = _predated_project(tmp_path)
    before = (project / "assets" / "keyframes" / "keyframes_index.json").read_bytes()
    assert tool.main([str(project)]) == 0
    rep = json.loads(capsys.readouterr().out)
    assert rep["flag_on"] and not rep["applied"]
    assert [(r["shot_id"], r["still"]) for r in rep["predated"]] == [(sid, str(old))]
    assert (project / "assets" / "keyframes" / "keyframes_index.json").read_bytes() == before
    assert not (project / "assets" / "keyframes" / tool.RECORD).exists()


def test_retire_apply_unbinds_records_and_keeps_the_file(tmp_path, capsys):
    tool = _retire_tool()
    project, sid, old, _ = _predated_project(tmp_path)
    assert tool.main([str(project), "--apply"]) == 0
    rep = json.loads(capsys.readouterr().out)
    assert rep["retired"] == [sid]
    kf_dir = project / "assets" / "keyframes"
    assert sid not in json.loads((kf_dir / "keyframes_index.json").read_text(encoding="utf-8"))
    rec = json.loads((kf_dir / tool.RECORD).read_text(encoding="utf-8"))["retired"]
    assert [(r["shot_id"], r["still"], r["action"]) for r in rec] == [(sid, str(old), "unbound_shot_id")]
    assert old.exists()                                    # never deletes
    _, _, manifest = ScreenplayCompiler.compile_project_dir(project)
    shot = next(s for s in manifest["shots"] if s["shot_id"] == sid)
    assert "BLOCKING_STILL_PREDATES" not in shot["blocking"]["warnings"]
    # a second apply finds nothing to do
    assert tool.main([str(project), "--apply"]) == 0
    assert json.loads(capsys.readouterr().out)["predated"] == []


def test_retire_reports_a_stale_manifest_entry(tmp_path):
    tool = _retire_tool()
    project, sid, _, _ = _predated_project(tmp_path)
    manifest = (project / "shots_manifest.json").read_text(encoding="utf-8")
    tool.retire(project, tool.find_predated(project)["predated"])
    (project / "shots_manifest.json").write_text(manifest, encoding="utf-8")   # manifest not recompiled yet
    rep = tool.find_predated(project)
    assert rep["predated"] == [] and rep["stale"] == [sid]


def test_retire_skips_a_binding_changed_since_the_scan(tmp_path):
    tool = _retire_tool()
    project, sid, old, _ = _predated_project(tmp_path)
    rows = tool.find_predated(project)["predated"]
    idx_path = project / "assets" / "keyframes" / "keyframes_index.json"
    idx_path.write_text(json.dumps({sid: "new_still.png"}), encoding="utf-8")
    assert tool.retire(project, rows) == {"retired": [], "record": None}
    assert json.loads(idx_path.read_text(encoding="utf-8")) == {sid: "new_still.png"}
