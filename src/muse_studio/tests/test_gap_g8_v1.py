"""WP G8 (``world_rules.gap_g8_v1``): catch at STILL review the defects farmer25_s3 only showed at master time.

* item 1 (L87 / L91 / L92): who is in the still vs ``characters_present`` (``core/still_presence.py``).
* item 2 (L90): the scene-row review on the approved stills, recorded before video (``scene_row_review.still_row_*``).
* item 3 (L93 / L94): the S027 back-of-head OTS case is already held by G4 (``UNVERIFIED_PROFILE``); pinned here.

The s3 cases are REAL: ``fixtures/gap_g8/s3_presence.json`` holds the YuNet / SFace output of the real s3 stills (embeddings
rounded to 4 decimals) and the real shot cards; ``s027_take.json`` the per-frame faces of the real S027 take. No models,
no network, no sends: the detector is injected. Flag OFF: byte-identical (the last tests)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from muse_studio import cli
from muse_studio.core import lane_plan as lp
from muse_studio.core import scene_row_review as SR
from muse_studio.core import still_presence as SP
from muse_studio.tests.test_p1_lane_design import _image, _make_project
from studio_face import face_identity as fi

np = pytest.importorskip("numpy")
Image = pytest.importorskip("PIL.Image")

FIXDIR = Path(__file__).parent / "fixtures" / "gap_g8"
FIX = json.loads((FIXDIR / "s3_presence.json").read_text(encoding="utf-8"))
SHOTS = {s["shot_id"]: s for s in FIX["shots"]}
CHARS = FIX["characters"]
ON = {"world_rules": {"gap_g8_v1": True}, "characters": CHARS}


def _judge(sid):
    return SP.judge(SHOTS[sid], FIX["faces"][sid], FIX["refs"], CHARS)


def _classes(rep):
    return sorted(f["class"] for f in rep["findings"])


# ------------------------------------------------------------------------------------------ item 1: the real s3 stills
def test_s012_same_person_twice_is_hard():
    """L87: the card makes Andre the foreground shoulder / back of head, yet his face is also measured in the frame."""
    rep = _judge("S012")
    assert rep["status"] == SP.HARD and _classes(rep) == [SP.BACK_TWICE]
    assert "CHAR_ANDRE" in rep["findings"][0]["finding"]


def test_s054_extra_unlisted_person_is_hard():
    """L91: a large face that matches nobody, with every listed character already identified."""
    rep = _judge("S054")
    assert rep["status"] == SP.HARD and _classes(rep) == [SP.EXTRA] and rep["unmatched_large"] == 1


def test_s029_unlisted_edge_person_is_hard():
    rep = _judge("S029")
    assert rep["status"] == SP.HARD and _classes(rep) == [SP.EXTRA]


def test_s032_identified_but_unlisted_character_is_hard():
    rep = _judge("S032")
    assert rep["status"] == SP.HARD and _classes(rep) == [SP.UNLISTED]
    assert "CHAR_BRYCE_HOLDEN" in rep["findings"][0]["finding"]


def test_s014_listener_with_unlisted_foreground_boy_is_hard():
    rep = _judge("S014__dp_listener1")
    assert rep["status"] == SP.HARD and _classes(rep) == [SP.EXTRA]


@pytest.mark.parametrize("sid", ["S011__dp_arrival1", "S030"])
def test_clean_real_stills_are_not_flagged(sid):
    """No false positive: one listed person / both listed people, each matched once, nobody else."""
    rep = _judge(sid)
    assert rep["status"] == SP.OK and rep["findings"] == [] and rep["unknown"] == []


def test_s011_extras_exist_only_in_the_take_not_in_the_still():
    """L92: the still of S011 shows ONE identified face and no extra face. The extra people appear only in the take,
    so the still check cannot (and must not claim to) catch them: it is UNKNOWN for the listed person it cannot see."""
    rep = _judge("S011")
    assert rep["status"] == SP.UNKNOWN and rep["findings"] == []
    assert any("no identified face" in u for u in rep["unknown"])


def test_s027_back_of_head_is_unknown_never_ok_never_hard():
    """L93: Andre is the back of the head (no face): his presence is UNKNOWN for the reviewer, not PASS, not a false HARD."""
    rep = _judge("S027")
    assert rep["status"] == SP.UNKNOWN and rep["findings"] == []
    assert any("CHAR_ANDRE" in u for u in rep["unknown"])


def _stills(tmp_path, ids):
    out = {}
    for i, sid in enumerate(ids):
        out[sid] = _image(tmp_path / "stills" / f"{sid}.png", seed=i + 1)
    return out


def test_check_shots_reads_each_still_through_the_injected_detector(tmp_path):
    ids = ["S012", "S054", "S030", "S027"]
    paths = _stills(tmp_path, ids)
    shots = [{**SHOTS[i], "first_frame_path": str(paths[i])} for i in ids]
    shots.append({**SHOTS["S011"], "shot_id": "S_NOSTILL", "first_frame_path": str(tmp_path / "gone.png")})
    findings, summary = SP.check_shots(shots, ON, tmp_path, faces_fn=lambda p: FIX["faces"][p.stem],
                                       refs_fn=lambda paths_: FIX["refs"])
    assert sorted((f["shot_id"], f["class"]) for f in findings) == [("S012", SP.BACK_TWICE), ("S054", SP.EXTRA)]
    assert all(f["severity"] == "HARD" and f["source"] == "still_presence" and f["fix"] for f in findings)
    rows = summary["rows"]
    assert rows["S030"]["status"] == SP.OK and rows["S027"]["status"] == SP.UNKNOWN
    assert rows["S_NOSTILL"]["status"] == SP.UNKNOWN and rows["S_NOSTILL"]["reason"] == "NO_STILL"   # a missing still is never OK
    assert summary["hard"] == 2 and summary["unknown"] == 2 and summary["checked"] == 4


def test_check_shots_without_models_is_unknown_for_every_still_never_ok(tmp_path, monkeypatch):
    import studio_face.backend as be
    monkeypatch.setattr(be, "models_available", lambda: False)
    shots = [{**SHOTS["S054"], "first_frame_path": str(_stills(tmp_path, ["S054"])["S054"])}]
    findings, summary = SP.check_shots(shots, ON, tmp_path)
    assert findings == [] and summary["skipped"] == "MODELS_MISSING"
    assert summary["rows"]["S054"]["status"] == SP.UNKNOWN


def test_judge_rules_on_synthetic_faces():
    """The rule table on hand-made faces (anchors: A=[1,0], B=[0,1])."""
    chars = [{"id": "A", "name": "Ann"}, {"id": "B", "name": "Bob"}, {"id": "X", "name": "Crowd", "kind": "extra"}]
    refs = {"A": [[1.0, 0.0]], "B": [[0.0, 1.0]]}

    def face(emb, hr=0.2):
        return {"hr": hr, "score": 0.95, "emb": emb, "box": (50.0, 50.0, 40.0)}
    one = {"characters_present": ["A"]}
    two = {"characters_present": ["A", "B"]}
    assert SP.judge(one, [face([1, 0])], refs, chars)["status"] == SP.OK
    assert _classes(SP.judge(one, [face([1, 0]), face([1, 0], 0.15)], refs, chars)) == [SP.DUPLICATE]
    assert _classes(SP.judge(one, [face([1, 0]), face([0, 1])], refs, chars)) == [SP.UNLISTED]
    assert _classes(SP.judge(one, [face([1, 0]), face([0.2, -0.9])], refs, chars)) == [SP.EXTRA]
    # a listed person turned away + one unknown large face may be that person: UNKNOWN, not HARD
    assert SP.judge(two, [face([1, 0]), face([0.2, -0.9])], refs, chars)["status"] == SP.UNKNOWN
    # an extra-type listed character is a crowd: more faces than named people is not a count error
    assert SP.judge({"characters_present": ["A", "X"]}, [face([1, 0]), face([0.2, -0.9])], refs, chars)["status"] == SP.UNKNOWN
    # a small unmatched face is background, UNKNOWN for the reviewer
    assert SP.judge(one, [face([1, 0]), face([0.2, -0.9], 0.07)], refs, chars)["status"] == SP.UNKNOWN
    # no face at all: nothing measured -> UNKNOWN, never OK
    assert SP.judge(one, [], refs, chars)["status"] == SP.UNKNOWN


# ------------------------------------------------------------------------------------- item 2: posture on the real cards
def test_authored_posture_is_read_only_from_a_name_next_to_a_posture_verb():
    assert SR.authored_posture(SHOTS["S028"], CHARS) == {"CHAR_BRYCE_HOLDEN": "seated", "CHAR_ANDRE": "standing"}
    assert SR.authored_posture(SHOTS["S029"], CHARS) == {}          # no posture authored: unknown, never guessed
    mug = {"opening_state": "Andre, the steaming coffee mug she brought standing on the bench boards by his hand"}
    assert SR.authored_posture(mug, CHARS) == {}                     # an object's posture is not a person's


def _row_world(tmp_path, ids=("S028", "S029", "S030")):
    proj = tmp_path / "film"
    proj.mkdir()
    shots = []
    for i, sid in enumerate(ids):
        sh = json.loads(json.dumps(SHOTS[sid]))
        sh["first_frame_path"] = str(_image(proj / "assets" / "keyframes" / f"{sid}.png", seed=i + 3))
        shots.append(sh)
    return proj, {"shots": shots}


def _tile(people, **chars):
    return {"people": people, "characters": {c: {"side": s, "posture": p} for c, (s, p) in chars.items()}}


def _good_tiles(proj_manifest):
    rec_tiles = {}
    for sh in proj_manifest["shots"]:
        sid = sh["shot_id"]
        frame = sh["blocking"]["in_frame"]
        rec_tiles[sid] = _tile(len(frame), **{c: (sh["blocking"]["marks"].get(c, {}).get("side", "left"),
                                                  "seated" if c == "CHAR_BRYCE_HOLDEN" else "standing") for c in frame})
    return rec_tiles


def test_still_row_posture_expectation_is_carried_along_the_row(tmp_path):
    """S028 authors Bryce seated / Andre standing; S029 / S030 author nothing, so the expectation is CARRIED."""
    proj, manifest = _row_world(tmp_path)
    data = SR.still_row_build(proj, manifest, ON)
    (key, rec), = data["scenes"].items()
    assert rec["shots"] == ["S028", "S029", "S030"] and rec["verdict"] if "verdict" in rec else True
    assert rec["tiles"]["S028"]["expected_posture"]["CHAR_ANDRE"] == {"posture": "standing", "source": "authored"}
    assert rec["tiles"]["S030"]["expected_posture"]["CHAR_BRYCE_HOLDEN"] == {"posture": "seated", "source": "carried from S028"}
    assert [p["posture"] for p in rec["pairs"]] == ["same", "same"]
    assert (proj / rec["sheet"]).is_file() and Image.open(proj / rec["sheet"]).size[0] <= SR.MAX_SHEET_W


def test_l90_a_posture_jump_between_stills_cannot_be_passed_silently(tmp_path):
    """The s3 defect: a person who sat in the first still stands in a later one. The master showed it; the still row now
    refuses a PASS that records the jump without an explanation, and a PASS needs a complete tile per still."""
    proj, manifest = _row_world(tmp_path)
    (key,) = SR.still_row_build(proj, manifest, ON)["scenes"]
    assert SR.still_row_check(proj, manifest, ON)[key]["status"] == "PENDING"
    assert SR.still_row_blocking(SR.still_row_check(proj, manifest, ON))        # holds the video
    tiles = _good_tiles(manifest)
    tiles["S030"]["characters"]["CHAR_BRYCE_HOLDEN"]["posture"] = "standing"     # Bryce sat in S028, stands in S030
    with pytest.raises(ValueError, match="CHAR_BRYCE_HOLDEN is standing .* cards say seated"):
        SR.still_row_record(proj, manifest, ON, key, "PASS", "sheet S030", "agent:t", tiles)
    tiles["S030"]["note"] = "Bryce stood up between S029 and S030, motivated by the challenge line"
    assert SR.still_row_record(proj, manifest, ON, key, "PASS", "sheet S030", "agent:t", tiles)["verdict"] == "PASS"


def test_still_row_pass_needs_a_tile_per_still_and_a_people_count(tmp_path):
    proj, manifest = _row_world(tmp_path)
    (key,) = SR.still_row_build(proj, manifest, ON)["scenes"]
    tiles = _good_tiles(manifest)
    del tiles["S029"]
    with pytest.raises(ValueError, match="S029: no reviewer tile"):
        SR.still_row_record(proj, manifest, ON, key, "PASS", "sheet", "agent:t", tiles)
    tiles = _good_tiles(manifest)
    tiles["S028"]["people"] = 3                                                  # the card lists 2: unexplained
    with pytest.raises(ValueError, match="you count 3 people, the card lists 2"):
        SR.still_row_record(proj, manifest, ON, key, "PASS", "sheet", "agent:t", tiles)
    tiles = _good_tiles(manifest)
    tiles["S028"]["characters"]["CHAR_ANDRE"]["posture"] = "dancing"
    with pytest.raises(ValueError, match="posture must be one of"):
        SR.still_row_record(proj, manifest, ON, key, "PASS", "sheet", "agent:t", tiles)
    with pytest.raises(ValueError, match="evidence is required"):
        SR.still_row_record(proj, manifest, ON, key, "RESTAGE", " ", "agent:t", {})
    with pytest.raises(ValueError, match="reviewer is one token"):
        SR.still_row_record(proj, manifest, ON, key, "RESTAGE", "x", "two words", {})


def test_still_row_restage_blocks_pass_settles_and_a_changed_still_makes_it_stale(tmp_path):
    proj, manifest = _row_world(tmp_path)
    (key,) = SR.still_row_build(proj, manifest, ON)["scenes"]
    SR.still_row_record(proj, manifest, ON, key, "RESTAGE", "S030 Bryce standing", "agent:t", {})
    st = SR.still_row_check(proj, manifest, ON)
    assert st[key]["status"] == "RESTAGE" and SR.still_row_blocking(st)
    SR.still_row_record(proj, manifest, ON, key, "PASS", "sheet", "agent:t", _good_tiles(manifest))
    st = SR.still_row_check(proj, manifest, ON)
    assert st[key]["status"] == "PASS" and not SR.still_row_blocking(st)
    _image(Path(manifest["shots"][1]["first_frame_path"]), seed=99)              # S029 was re-keyed after the review
    st = SR.still_row_check(proj, manifest, ON)
    assert st[key]["status"] == "STALE" and SR.still_row_blocking(st)
    rec = SR.still_row_build(proj, manifest, ON, sheets=False)["scenes"][key]
    assert "verdict" not in rec and rec["stale_verdict"]["verdict"] == "PASS"     # kept for the record, not valid


def test_still_row_with_one_approved_still_has_no_cut_to_review(tmp_path):
    proj, manifest = _row_world(tmp_path, ids=("S028",))
    (key,) = SR.still_row_build(proj, manifest, ON)["scenes"]
    st = SR.still_row_check(proj, manifest, ON)
    assert st[key]["status"] == "NOT_REQUIRED" and not SR.still_row_blocking(st)
    # a second still appears later: the row is now a cut and needs its review
    sh = json.loads(json.dumps(SHOTS["S029"]))
    sh["first_frame_path"] = str(_image(proj / "assets" / "keyframes" / "S029.png", seed=7))
    manifest["shots"].append(sh)
    assert SR.still_row_check(proj, manifest, ON)[key]["status"] == "PENDING"


def test_still_row_presence_unknowns_are_shown_to_the_reviewer(tmp_path):
    proj, manifest = _row_world(tmp_path)
    presence = {"S029": {"status": "UNKNOWN", "unknown": ["CHAR_BRYCE_HOLDEN: no identified face"], "identified": {"CHAR_ANDRE": 1}}}
    rec = list(SR.still_row_build(proj, manifest, ON, presence=presence)["scenes"].values())[0]
    assert rec["tiles"]["S029"]["presence"]["unknown"] == ["CHAR_BRYCE_HOLDEN: no identified face"]


# --------------------------------------------------------------- item 3: S027 back of head, routed by G4 (no G8 change)
def _s027_gate(g4):
    d = json.loads((FIXDIR / "s027_take.json").read_text(encoding="utf-8"))
    frames = [(f["t"], i) for i, f in enumerate(d["frames"])]
    ctx = dict(d["ctx"])
    if not g4:
        ctx.pop("gap_g4_v1"), ctx.pop("profile_anchors")
    return fi.run_gate(Path("S027.mp4"), ctx, needed_s=d["needed_s"], refs=d["refs"],
                       profile_refs=d["profile_refs"] if g4 else None, frames_fn=lambda clip, step: frames,
                       faces_fn=lambda i: d["frames"][i]["faces"])


def test_s027_back_of_head_ots_is_held_for_a_human_with_g4_on_and_rejected_without():
    off, on = _s027_gate(False), _s027_gate(True)
    assert off["status"] == "REJECT" and off["characters"]["CHAR_ANDRE"]["reason"] == "median_below_min"
    assert on["status"] == "UNVERIFIED_PROFILE" and on["status"] not in ("PASS", "REJECT")   # a hold, never a pass
    assert on["characters"]["CHAR_ANDRE"]["status"] == "ADVISORY"                              # lead_face_required false
    assert on["characters"]["CHAR_BRYCE_HOLDEN"]["reason"] == "NO_PROFILE_REFERENCE"           # Bryce has no profile anchor


# ------------------------------------------------------------------------------------------- wiring: video spec, preflight
def _video_project(tmp_path, g8=True):
    proj = _make_project(tmp_path, extra_shot_ids=("S002",))
    _image(proj / "assets" / "keyframes" / "S001.png", seed=1)
    _image(proj / "assets" / "keyframes" / "S002.png", seed=2)
    _image(proj / "assets" / "anchors" / "CHAR_ANDRE.png", seed=3)
    bp = proj / "story_bible.json"
    bible = json.loads(bp.read_text(encoding="utf-8"))
    if g8:
        bible["world_rules"]["gap_g8_v1"] = True
    bp.write_text(json.dumps(bible), encoding="utf-8")
    return proj


def _spec(proj, ids=("S001",)):
    return lp.spec(proj, kind="video", ids=list(ids), film_root=proj.parent / "afp_film", wave_id="w01",
                   account_id="acctdry", lease_key="dry-lease", epoch=1, muse_tag="studio-rt-20261123-7", strict_face=False)


def _fake_presence(monkeypatch, hard=False):
    def check(shots, bible, project, **kw):
        rows = {str(s["shot_id"]): {"status": SP.OK, "findings": [], "unknown": []} for s in shots}
        findings = []
        if hard:
            rows["S001"] = {"status": SP.HARD, "unknown": [], "findings": [{"class": SP.EXTRA, "finding": "an extra face"}]}
            findings = [{"class": SP.EXTRA, "severity": "HARD", "shot_id": "S001", "finding": "an extra face", "fix": SP.FIX}]
        return findings, {"checked": len(rows), "hard": int(hard), "unknown": 0, "skipped": None, "rows": rows}
    monkeypatch.setattr(SP, "check_shots", check)


def test_spec_video_refuses_a_measured_presence_mismatch_when_g8_is_on(tmp_path, monkeypatch):
    proj = _video_project(tmp_path)
    _fake_presence(monkeypatch, hard=True)
    with pytest.raises(lp.LanePlanError) as e:
        _spec(proj)
    assert e.value.code == "STILL_PRESENCE_MISMATCH" and "S001" in e.value.reason


def test_spec_video_needs_a_recorded_still_row_verdict_when_g8_is_on(tmp_path, monkeypatch):
    proj = _video_project(tmp_path)
    _fake_presence(monkeypatch)
    with pytest.raises(lp.LanePlanError) as e:
        _spec(proj)
    assert e.value.code == "STILL_ROW_UNREVIEWED" and "still-row" in e.value.reason
    manifest, bible = cli._load_manifest_and_bible(proj)
    (key,) = SR.still_row_build(proj, manifest, bible)["scenes"]
    tiles = {sid: {"people": 1, "characters": {"ANDRE": {"side": "left", "posture": "standing"}}} for sid in ("S001", "S002")}
    SR.still_row_record(proj, manifest, bible, key, "PASS", "sheet", "agent:t", tiles)
    out = _spec(proj)
    assert out["ok"] and out["gap_g8"]["still_rows"] == {key: "PASS"} and out["gap_g8"]["presence"]["hard"] == 0
    _image(proj / "assets" / "keyframes" / "S002.png", seed=50)                  # a still re-keyed after the review
    with pytest.raises(lp.LanePlanError) as e2:
        _spec(proj)
    assert e2.value.code == "STILL_ROW_UNREVIEWED"


def test_preflight_blocks_a_measured_presence_mismatch_and_reports_unknown(tmp_path, monkeypatch, capsys):
    proj = _video_project(tmp_path)
    _fake_presence(monkeypatch, hard=True)
    rc = cli.main(["preflight", str(proj), "--no-srt-gate"])
    capsys.readouterr()
    rep = json.loads((proj / "preflight_report.json").read_text(encoding="utf-8"))
    assert rc == 1 and any(str(e["error"]).startswith(SP.EXTRA) for e in rep["errors"])
    assert rep["still_presence"]["hard"] == 1


def test_still_row_cli_builds_checks_and_records(tmp_path, monkeypatch, capsys):
    proj = _video_project(tmp_path)
    _fake_presence(monkeypatch)
    assert cli.main(["still-row", str(proj), "build"]) == 0
    built = json.loads(capsys.readouterr().out)
    (key,) = built["scenes"]
    assert built["scenes"][key]["shots"] == 2 and (proj / SR.STILL_SHEET_DIR).is_dir()
    assert cli.main(["still-row", str(proj), "check"]) == 1                       # PENDING holds
    capsys.readouterr()
    tiles = {sid: {"people": 1, "characters": {"ANDRE": {"side": "left", "posture": "standing"}}} for sid in ("S001", "S002")}
    tp = tmp_path / "tiles.json"
    tp.write_text(json.dumps(tiles), encoding="utf-8")
    assert cli.main(["still-row", str(proj), "record", "--scene", key, "--verdict", "PASS", "--evidence", "sheet cell 1-2",
                     "--reviewer", "agent:t", "--tiles", str(tp)]) == 0
    capsys.readouterr()
    assert cli.main(["still-row", str(proj), "check"]) == 0
    capsys.readouterr()


# ----------------------------------------------------------------------------------------- flag OFF: byte-identical
@pytest.mark.parametrize("flag", [None, False, "true", 1, {}])
def test_flag_off_spec_and_preflight_are_untouched(tmp_path, monkeypatch, capsys, flag):
    proj = _video_project(tmp_path, g8=False)
    if flag is not None:
        bp = proj / "story_bible.json"
        bible = json.loads(bp.read_text(encoding="utf-8"))
        bible["world_rules"]["gap_g8_v1"] = flag
        bp.write_text(json.dumps(bible), encoding="utf-8")
    assert not SR.g8_enabled(json.loads((proj / "story_bible.json").read_text(encoding="utf-8")))

    def boom(*a, **k):
        raise AssertionError("G8 code ran with the flag off")
    monkeypatch.setattr(SP, "check_shots", boom)
    monkeypatch.setattr(SR, "still_row_check", boom)
    out = _spec(proj, ids=("S001", "S002"))
    assert "gap_g8" not in out and out["ok"]
    rc = cli.main(["preflight", str(proj), "--no-srt-gate"])
    capsys.readouterr()
    rep = json.loads((proj / "preflight_report.json").read_text(encoding="utf-8"))
    assert "still_presence" not in rep
    assert cli.main(["still-row", str(proj), "check"]) == 2                       # the command is refused while off
    assert json.loads(capsys.readouterr().out)["error"] == "GAP_G8_OFF"
    assert not (proj / SR.STILL_VERDICT_FILE).exists() and not (proj / SR.STILL_SHEET_DIR).exists()
    assert rc in (0, 1)


def test_flag_off_clip_sheet_is_byte_identical(tmp_path):
    """``build_sheet`` gained optional ``loader`` / ``label_fn``; the defaults must draw the exact same sheet."""
    cv2 = pytest.importorskip("cv2")
    clip = tmp_path / "c.mp4"
    w = cv2.VideoWriter(str(clip), cv2.VideoWriter_fourcc(*"mp4v"), 6, (160, 90))
    for i in range(6):
        frame = np.full((90, 160, 3), (30, 60, 90), np.uint8)
        frame[:, : 10 + 10 * i] = (200, 150, 100)
        w.write(frame)
    w.release()
    shots = [{"shot_id": "S1", "framing": "Medium", "blocking": {"in_frame": ["CHAR_A"], "marks": {"CHAR_A": {"side": "left"}}}}]
    a = SR.build_sheet(shots, {"S1": clip}, tmp_path / "a.jpg")
    b = SR.build_sheet(shots, {"S1": clip}, tmp_path / "b.jpg", loader=SR._mid_frame, label_fn=SR._tile_label)
    assert a.read_bytes() == b.read_bytes()
