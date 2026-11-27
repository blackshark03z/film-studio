"""P1 onboarding: design stills (anchors / turnarounds / plates) as AFP stills-lane slots (`core/lane_plan.py`,
`core/design_stills.py`, the design-item merge in `design_check.load_shots` and `job_dir._stage`).

Scratch data only: every film project lives under pytest's tmp_path. Nothing is sent, no browser, no provider.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from muse_studio.core import job_dir as jd
from muse_studio.core import lane_plan as lp
from muse_studio.core.design_check import load_shots, render_fingerprint
from muse_studio.core.design_stills import DESIGN_STILLS_NAME, load_design_items

SRC = Path(__file__).resolve().parents[2]  # <repo>/src
BATCH_ID = "d1d2d3d4d5d6"
TAG = "studio-rt-20261123-7"


def _write(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _image(path: Path, seed: int = 1) -> Path:
    """A 16:9 image that passes ``verify_keyframe_image`` (mid-grey noise: no flat, letterbox or hardsub flags)."""
    rng = np.random.default_rng(seed)
    arr = rng.integers(60, 200, size=(360, 640, 3), dtype=np.uint8)
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(arr, "RGB").save(path, "PNG")
    return path


def _make_project(root: Path, extra_shot_ids=()) -> Path:
    proj = root / "p1"
    bible = {
        "world_rules": {"visual_style": "illustrated storybook style"},
        "characters": [{"id": "ANDRE", "name": "Andre","anchor_image": "CHAR_ANDRE.png", "look_verbatim": "a tall farmer in overalls"}],
        "locations": [{"id": "LOC_FARM", "name": "Farm", "look_verbatim": "a red barn and a muddy yard"}],
    }
    _write(proj / "story_bible.json", json.dumps(bible, indent=2).encode("utf-8"))
    shots = [{"shot_id": sid, "compiled_prompt": f"prompt {sid}", "duration_s": 6.0, "audio_mode": "NATIVE_DIALOGUE",
              "characters_present": ["ANDRE"], "location": "LOC_FARM",
              "dialogue": "", "speaker": "", "first_frame_path": f"assets/keyframes/{sid}.png", "extra_refs": []}
             for sid in ("S001", *extra_shot_ids)]
    _write(proj / "assets" / "keyframes" / "S001.png", b"\x89PNG-frame-1")
    manifest = {"project_title": "P1", "audio_mode": "NATIVE_DIALOGUE", "total_shots": len(shots),
                "target_duration_s": 6.0, "bible_warnings": [], "coverage_warnings": [], "staging_review": [],
                "shots": shots}
    _write(proj / "shots_manifest.json", json.dumps(manifest, indent=2).encode("utf-8"))
    return proj


@pytest.fixture()
def proj(tmp_path):
    return _make_project(tmp_path)


def _spec(proj: Path, kind: str, ids, **over):
    kw = dict(kind=kind, ids=ids, film_root=proj.parent / "afp_film", wave_id="w01", account_id="acctdry",
              lease_key="dry-lease", epoch=1, muse_tag=TAG)
    kw.update(over)
    return lp.spec(proj, **kw)


def _batch_request(spec: dict) -> dict:
    """The batch request AFP writes from a prepared spec (contract afp-muse-lane/1)."""
    slots = []
    for i, s in enumerate(spec["slots"], start=1):
        slot = {"slot_id": s["slot_id"], "child_key": s["child_key"], "shot_id": s["shot_id"],
                "shot_version": s["shot_version"], "take_index": s["take_index"], "input_digest": s["input_digest"],
                "request_id": f"rid{i}", "depends_on": [], "rebind_of": None}
        if spec["kind"] == "stills":
            import hashlib
            refs = [{"role": "ref", "path": inp["path"],
                     "sha256": hashlib.sha256(Path(inp["path"]).read_bytes()).hexdigest()} for inp in s["inputs"]]
            slot["still"] = {"prompt": s["prompt_text"], "aspect_ratio": s["aspect_ratio"], "refs": refs}
        slots.append(slot)
    return {"contract": "afp-muse-lane/1", "film_id": "p1_farmer_demo", "wave_id": spec["wave_id"],
            "batch_id": BATCH_ID, "kind": spec["kind"], "account_id": spec["account_id"],
            "lease": {"lease_key": spec["lease_key"], "epoch": spec["epoch"]}, "muse_tag": spec["muse_tag"],
            "quality": spec["quality"], "slots": slots}


def _req_file(tmp_path: Path, req: dict, name="req/batch_request.json") -> Path:
    p = tmp_path / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(req, indent=2) + "\n", encoding="utf-8")
    return p


def _code(fn, *a, **kw) -> str:
    with pytest.raises(lp.LanePlanError) as ei:
        fn(*a, **kw)
    return ei.value.code


# ---- plan ------------------------------------------------------------------------------------------------------------

def test_plan_lists_anchors_and_plates_with_planner_prompts(proj):
    out = lp.plan(proj)
    assert out["ok"] and out["planned"] == ["CHAR_ANDRE", "LOC_FARM__master_plate"]
    items = load_design_items(proj)
    andre, plate = items["CHAR_ANDRE"], items["LOC_FARM__master_plate"]
    assert andre["design_kind"] == "anchor" and andre["design_target"] == "assets/anchors/CHAR_ANDRE.png"
    assert "a tall farmer in overalls" in andre["compiled_prompt"] and "illustrated storybook style" in andre["compiled_prompt"]
    assert plate["design_kind"] == "plate" and plate["design_target"] == "assets/setups/LOC_FARM__master_plate.png"
    assert "a red barn and a muddy yard" in plate["compiled_prompt"]
    # no turnaround before the anchor exists (the planner's own rule)
    assert not any(i["design_kind"] == "turnaround" for i in items.values())
    # re-planning is stable
    before = (proj / DESIGN_STILLS_NAME).read_bytes()
    assert lp.plan(proj)["items_total"] == 2
    assert (proj / DESIGN_STILLS_NAME).read_bytes() == before


def test_turnarounds_come_after_the_anchor(proj):
    lp.plan(proj)
    _image(proj / "assets" / "anchors" / "CHAR_ANDRE.png")
    out = lp.plan(proj, ["anchors", "turnarounds"])
    assert out["planned"] and all(p.startswith("CHAR_ANDRE__") for p in out["planned"])
    items = load_design_items(proj)
    for sid in out["planned"]:
        assert items[sid]["design_kind"] == "turnaround"
        assert items[sid]["extra_refs"] == ["assets/anchors/CHAR_ANDRE.png"]
        assert items[sid]["design_target"] == f"assets/anchors/{sid}.png"
    assert out["items_total"] == 2 + len(out["planned"])   # the anchor item is kept


def test_plan_limits_designs_to_excerpt_and_prunes_unused_items(proj):
    bp, mp = proj / "story_bible.json", proj / "shots_manifest.json"
    bible = json.loads(bp.read_text(encoding="utf-8"))
    bible["characters"] += [{"id": cid, "name": cid.title(), "anchor_image": f"CHAR_{cid}.png"}
                             for cid in ("BRYCE", "UNUSED")]
    bible["locations"].append({"id": "LOC_UNUSED", "name": "Unused room"})
    bp.write_text(json.dumps(bible), encoding="utf-8")
    manifest = json.loads(mp.read_text(encoding="utf-8"))
    shot = manifest["shots"][0]
    shot.update(cast=["ANDRE", "UNUSED"], characters_present=["BRYCE"], location="LOC_UNUSED")
    mp.write_text(json.dumps(manifest), encoding="utf-8")
    lp.plan(proj, ["anchors", "plates"])
    _image(proj / "assets/anchors/CHAR_UNUSED.png")
    lp.plan(proj, ["turnarounds"])
    assert any(s.startswith("CHAR_UNUSED__") for s in load_design_items(proj))
    shot.update(cast=["ANDRE"], location="LOC_FARM")
    mp.write_text(json.dumps(manifest), encoding="utf-8")
    out = lp.plan(proj, ["anchors", "plates", "turnarounds"])
    assert set(load_design_items(proj)) == {"CHAR_ANDRE", "CHAR_BRYCE", "LOC_FARM__master_plate"}
    assert out["items_total"] == 3
    assert (proj / "assets/anchors/CHAR_UNUSED.png").exists()
    _image(proj / "assets/anchors/CHAR_ANDRE.png")
    out = lp.plan(proj, ["turnarounds"])
    assert out["planned"] and all(s.startswith("CHAR_ANDRE__") for s in out["planned"])
    assert out["items_total"] == 3 + len(out["planned"])


def test_plan_with_empty_manifest_does_not_plan_bible_designs(proj):
    lp.plan(proj)
    (proj / "shots_manifest.json").write_text(json.dumps({"shots": []}), encoding="utf-8")
    assert lp.plan(proj)["items_total"] == 0


def test_pruning_an_outstanding_design_preserves_the_wave_guard(proj):
    lp.plan(proj)
    sid = "CHAR_ANDRE"
    fingerprint = render_fingerprint(load_shots(proj)[sid], False)
    ledger = proj / "jobs/job1/unconfirmed_submissions.json"
    _write(ledger, json.dumps({"entries": [{"status": "UNCONFIRMED", "slot_id": sid,
                                            "shot_id": sid, "fingerprint": fingerprint}]}).encode("utf-8"))
    (proj / "shots_manifest.json").write_text(json.dumps({"shots": []}), encoding="utf-8")
    before = (proj / DESIGN_STILLS_NAME).read_bytes()
    assert _code(lp.plan, proj) == "WAVE_IN_FLIGHT"
    assert (proj / DESIGN_STILLS_NAME).read_bytes() == before


def test_pruning_keeps_completed_turnarounds_with_shortened_v2_names(proj):
    from studio_face.characters import view_stem

    bp = proj / "story_bible.json"
    bible = json.loads(bp.read_text(encoding="utf-8"))
    stem = "CHAR_ANDRE_" + "LONG_NAME_" * 6
    bible["characters"][0]["anchor_image"] = stem + ".png"
    bp.write_text(json.dumps(bible), encoding="utf-8")
    sid = view_stem(stem, "front_neutral") + "__front_neutral"
    item = {"shot_id": sid, "design_kind": "turnaround", "kf_id": sid, "compiled_prompt": "p",
            "aspect_ratio": "16:9", "extra_refs": [], "design_target": f"assets/anchors/{sid}.png"}
    _write(proj / DESIGN_STILLS_NAME, json.dumps({"version": 1, "items": [item]}).encode("utf-8"))
    _image(proj / item["design_target"])
    assert lp.plan(proj, ["plates"])["items_total"] == 2
    assert sid in load_design_items(proj)


def test_plan_refuses_a_design_id_that_is_a_manifest_shot(tmp_path):
    proj = _make_project(tmp_path, extra_shot_ids=("CHAR_ANDRE",))
    assert _code(lp.plan, proj) == "DESIGN_ID_CONFLICT"
    assert not (proj / DESIGN_STILLS_NAME).exists()


def test_main_json_reports_refusals(tmp_path):
    proj = _make_project(tmp_path, extra_shot_ids=("CHAR_ANDRE",))
    assert lp.main_json("plan", proj) == {"ok": False, "code": "DESIGN_ID_CONFLICT",
                                          "reason": "CHAR_ANDRE is also a manifest shot id"}
    assert lp.main_json("nope", proj)["code"] == "USAGE"


# ---- design_stills.json / load_shots ---------------------------------------------------------------------------------

def test_load_shots_includes_design_items_and_refuses_a_collision(proj):
    lp.plan(proj)
    shots = load_shots(proj)
    assert {"S001", "CHAR_ANDRE", "LOC_FARM__master_plate"} <= set(shots)
    manifest = json.loads((proj / "shots_manifest.json").read_text(encoding="utf-8"))
    manifest["shots"].append({**manifest["shots"][0], "shot_id": "CHAR_ANDRE"})
    (proj / "shots_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="collide"):
        load_shots(proj)


@pytest.mark.parametrize("doc", [
    {"version": 2, "items": []},
    {"version": 1, "items": [{"shot_id": "X"}]},
    {"version": 1, "items": [{"shot_id": "X", "design_kind": "anchor", "kf_id": "X", "compiled_prompt": "p",
                              "aspect_ratio": "16:9", "extra_refs": ["../outside.png"],
                              "design_target": "assets/anchors/X.png"}]},
    {"version": 1, "items": [{"shot_id": "X", "design_kind": "anchor", "kf_id": "X", "compiled_prompt": "p",
                              "aspect_ratio": "16:9", "extra_refs": [], "design_target": "assets/keyframes/X.png"}]},
])
def test_malformed_design_stills_fail_closed(proj, doc):
    (proj / DESIGN_STILLS_NAME).write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(ValueError):
        load_design_items(proj)
    assert _code(_spec, proj, "video", ["S001"]) == "DESIGN_STILLS_INVALID"
    assert _code(lp.plan, proj) == "DESIGN_STILLS_INVALID"


# ---- spec ------------------------------------------------------------------------------------------------------------

def test_spec_stills_matches_the_lane_shape(proj):
    lp.plan(proj)
    out = _spec(proj, "stills", ["CHAR_ANDRE", "LOC_FARM__master_plate"])
    spec = out["spec"]
    assert spec["kind"] == "stills" and spec["muse_film"] == str(proj.resolve()) and spec["quality"] == "max"
    shots = load_shots(proj)
    for slot in spec["slots"]:
        assert slot["inputs"] == [] and slot["aspect_ratio"] == "16:9"
        assert slot["prompt_text"] == shots[slot["shot_id"]]["compiled_prompt"]
        assert slot["input_digest"] == render_fingerprint(shots[slot["shot_id"]], False)
    assert out["broker_children"] == ["CHAR_ANDRE_v1_t1=1@CHAR_ANDRE:v1",
                                      "LOC_FARM__master_plate_v1_t1=1@LOC_FARM__master_plate:v1"]


def test_spec_video_uses_the_first_frame(proj):
    out = _spec(proj, "video", ["S001"])
    slot = out["spec"]["slots"][0]
    assert slot["inputs"] == [{"role": "first_frame", "path": str(proj.resolve() / "assets" / "keyframes" / "S001.png")}]
    assert "aspect_ratio" not in slot
    assert out["broker_children"] == ["S001_v1_t1=1@S001:v1"]


def test_spec_parallel_take_marks_the_child_key_and_the_broker_shot_key(proj):
    """D25: the opt-in is explicit; without it the spec is exactly what it was."""
    plain = _spec(proj, "video", ["S001"], take_index=2)
    assert plain["broker_children"] == ["S001_v1_t2=1@S001:v1"]
    assert plain["spec"]["slots"][0]["child_key"] == "S001_v1_t2"
    par = _spec(proj, "video", ["S001"], take_index=2, parallel=True)
    assert par["spec"]["slots"][0]["child_key"] == "S001_v1_t2_par" and par["spec"]["slots"][0]["take_index"] == 2
    assert par["broker_children"] == ["S001_v1_t2_par=1@S001:v1#t2"]
    assert lp.PARALLEL_TAKE_SUFFIX == "_par"


def test_spec_refusals(proj):
    lp.plan(proj)
    assert _code(_spec, proj, "stills", ["S001"]) == "DESIGN_STILL_UNKNOWN"
    assert _code(_spec, proj, "video", ["CHAR_ANDRE"]) == "SHOT_NOT_IN_MANIFEST"
    assert _code(_spec, proj, "video", ["NOPE"]) == "SHOT_NOT_IN_MANIFEST"
    assert _code(_spec, proj, "stills", ["CHAR_ANDRE", "CHAR_ANDRE"]) == "USAGE"
    assert _code(_spec, proj, "audio", ["S001"]) == "USAGE"
    assert _code(_spec, proj, "stills", ["a", "b", "c", "d", "e"]) == "USAGE"
    # turnaround whose anchor reference is gone: the planner no longer lists it (checked before the ref check)
    _image(proj / "assets" / "anchors" / "CHAR_ANDRE.png")
    turn = lp.plan(proj, ["turnarounds"])["planned"][0]
    (proj / "assets" / "anchors" / "CHAR_ANDRE.png").unlink()
    assert _code(_spec, proj, "stills", [turn]) == "DESIGN_STALE"
    (proj / "assets" / "keyframes" / "S001.png").unlink()
    assert _code(_spec, proj, "video", ["S001"]) == "FIRST_FRAME_MISSING"


# ---- job_dir ---------------------------------------------------------------------------------------------------------

def test_job_dir_builds_a_stills_job_for_design_items(tmp_path, proj):
    lp.plan(proj)
    _image(proj / "assets" / "anchors" / "CHAR_ANDRE.png")
    turn = lp.plan(proj, ["turnarounds"])["planned"][0]
    # the anchor file exists now, so the planner no longer lists the anchor (spec would say DESIGN_STALE)
    spec = _spec(proj, "stills", ["LOC_FARM__master_plate", turn])["spec"]
    out = jd.build_job_dir(proj, _req_file(tmp_path, _batch_request(spec)))
    assert out["status"] == "created"


def test_job_dir_digest_goes_stale_when_the_design_prompt_changes(tmp_path, proj):
    lp.plan(proj)
    spec = _spec(proj, "stills", ["CHAR_ANDRE"])["spec"]
    doc = json.loads((proj / DESIGN_STILLS_NAME).read_text(encoding="utf-8"))
    for item in doc["items"]:
        item["compiled_prompt"] += " changed"
    (proj / DESIGN_STILLS_NAME).write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(jd.JobDirError) as ei:
        jd.build_job_dir(proj, _req_file(tmp_path, _batch_request(spec)))
    assert ei.value.code == "STALE_INPUT"


def test_job_dir_video_never_sees_design_items(tmp_path, proj):
    lp.plan(proj)
    spec = _spec(proj, "stills", ["CHAR_ANDRE"])["spec"]
    req = _batch_request(spec)
    req["kind"] = "video"
    for slot in req["slots"]:
        slot.pop("still")
    with pytest.raises(jd.JobDirError) as ei:
        jd.build_job_dir(proj, _req_file(tmp_path, req))
    assert ei.value.code == "SHOT_NOT_IN_MANIFEST"


def test_job_dir_malformed_design_stills_is_manifest_invalid(tmp_path, proj):
    lp.plan(proj)
    spec = _spec(proj, "stills", ["CHAR_ANDRE"])["spec"]
    (proj / DESIGN_STILLS_NAME).write_text(json.dumps({"version": 9, "items": []}), encoding="utf-8")
    with pytest.raises(jd.JobDirError) as ei:
        jd.build_job_dir(proj, _req_file(tmp_path, _batch_request(spec)))
    assert ei.value.code == "MANIFEST_INVALID"


# ---- promote ---------------------------------------------------------------------------------------------------------

def test_promote_writes_once_and_never_replaces(tmp_path, proj):
    lp.plan(proj)
    take = _image(tmp_path / "takes" / "andre.png", seed=1)
    out = lp.promote(proj, "CHAR_ANDRE", take)
    assert out["status"] == "PROMOTED"
    dest = proj / "assets" / "anchors" / "CHAR_ANDRE.png"
    assert dest.read_bytes() == take.read_bytes()
    assert lp.promote(proj, "CHAR_ANDRE", take)["status"] == "ALREADY_PROMOTED"
    other = _image(tmp_path / "takes" / "andre2.png", seed=2)
    assert _code(lp.promote, proj, "CHAR_ANDRE", other) == "DESIGN_STILL_CONFLICT"
    assert dest.read_bytes() == take.read_bytes()


def test_promote_replace_archives_the_old_image_and_rekeys(tmp_path, proj):
    # WP1 item 3 (agy S407): a deliberate re-key replaces the design image instead of DESIGN_STILL_CONFLICT
    lp.plan(proj)
    take = _image(tmp_path / "takes" / "andre.png", seed=1)
    lp.promote(proj, "CHAR_ANDRE", take)
    dest = proj / "assets" / "anchors" / "CHAR_ANDRE.png"
    assert lp.promote(proj, "CHAR_ANDRE", take, replace=True)["status"] == "ALREADY_PROMOTED"   # same bytes: no-op
    assert not (proj / "_archive").exists()
    other = _image(tmp_path / "takes" / "andre2.png", seed=2)
    out = lp.promote(proj, "CHAR_ANDRE", other, replace=True)
    assert out["status"] == "REPLACED" and out["ok"] is True
    assert dest.read_bytes() == other.read_bytes()
    arc = Path(out["archived"])
    assert arc.parent == proj / "_archive" / "design_replaced" and arc.read_bytes() == take.read_bytes()
    assert out["previous_sha256"] == lp._sha(take.read_bytes()) and out["sha256"] == lp._sha(other.read_bytes())
    assert not list(dest.parent.glob("*.promote.tmp"))
    # without --replace the refusal names the way out
    third = _image(tmp_path / "takes" / "andre3.png", seed=3)
    with pytest.raises(lp.LanePlanError) as ei:
        lp.promote(proj, "CHAR_ANDRE", third)
    assert ei.value.code == "DESIGN_STILL_CONFLICT" and "--replace" in ei.value.reason
    assert dest.read_bytes() == other.read_bytes()
    assert lp.main_json("promote", proj, shot_id="CHAR_ANDRE", take=third, replace=True)["status"] == "REPLACED"
    assert len(list((proj / "_archive" / "design_replaced").iterdir())) == 2


def test_promote_replace_keeps_the_old_image_when_the_archive_refuses(tmp_path, proj, monkeypatch):
    lp.plan(proj)
    take = _image(tmp_path / "takes" / "andre.png", seed=1)
    lp.promote(proj, "CHAR_ANDRE", take)
    monkeypatch.setattr(lp.time, "strftime", lambda *a: "20261126T000000Z")
    folder = proj / "_archive" / "design_replaced"
    folder.mkdir(parents=True)
    (folder / f"CHAR_ANDRE.20261126T000000Z.{lp._sha(take.read_bytes())[:12]}.png").write_bytes(b"x")
    other = _image(tmp_path / "takes" / "andre2.png", seed=2)
    assert _code(lp.promote, proj, "CHAR_ANDRE", other, replace=True) == "DESIGN_ARCHIVE_EXISTS"
    assert (proj / "assets" / "anchors" / "CHAR_ANDRE.png").read_bytes() == take.read_bytes()


def test_promote_refusals(tmp_path, proj):
    lp.plan(proj)
    assert _code(lp.promote, proj, "S001", tmp_path / "x.png") == "DESIGN_STILL_UNKNOWN"
    assert _code(lp.promote, proj, "CHAR_ANDRE", tmp_path / "missing.png") == "TAKE_MISSING"
    tiny = _write(tmp_path / "tiny.png", b"\x89PNG tiny")
    assert _code(lp.promote, proj, "CHAR_ANDRE", tiny) == "TAKE_REJECTED"
    assert not (proj / "assets" / "anchors" / "CHAR_ANDRE.png").exists()


def test_promote_turnaround_updates_the_bible(tmp_path, proj):
    lp.plan(proj)
    lp.promote(proj, "CHAR_ANDRE", _image(tmp_path / "takes" / "andre.png", seed=1))
    turn = lp.plan(proj, ["turnarounds"])["planned"][0]
    angle = turn.split("__", 1)[1]
    assert lp.promote(proj, turn, _image(tmp_path / "takes" / "turn.png", seed=3))["status"] == "PROMOTED"
    bible = json.loads((proj / "story_bible.json").read_text(encoding="utf-8"))
    assert bible["characters"][0]["turnaround_images"][angle] == f"{turn}.png"
    # the planner no longer lists it
    assert turn not in lp.plan(proj, ["turnarounds"])["planned"]


def test_promote_concurrent_takes_write_exactly_one(tmp_path, proj):
    import threading
    lp.plan(proj)
    takes = [_image(tmp_path / "takes" / f"andre{i}.png", seed=10 + i) for i in range(4)]
    results = []

    def run(take):
        try:
            results.append(lp.promote(proj, "CHAR_ANDRE", take)["status"])
        except lp.LanePlanError as exc:
            results.append(exc.code)

    threads = [threading.Thread(target=run, args=(t,)) for t in takes]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results) == ["DESIGN_STILL_CONFLICT"] * 3 + ["PROMOTED"]
    dest = (proj / "assets" / "anchors" / "CHAR_ANDRE.png").read_bytes()
    assert sum(dest == t.read_bytes() for t in takes) == 1


def test_promote_refuses_a_design_id_that_became_a_manifest_shot(tmp_path, proj):
    lp.plan(proj)
    manifest = json.loads((proj / "shots_manifest.json").read_text(encoding="utf-8"))
    manifest["shots"].append({**manifest["shots"][0], "shot_id": "CHAR_ANDRE"})
    (proj / "shots_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    assert _code(lp.promote, proj, "CHAR_ANDRE", _image(tmp_path / "t.png")) == "DESIGN_ID_CONFLICT"
    assert not (proj / "assets" / "anchors" / "CHAR_ANDRE.png").exists()


@pytest.mark.skipif(sys.platform != "win32", reason="NTFS junction")
def test_promote_refuses_a_target_behind_a_junction(tmp_path, proj):
    lp.plan(proj)
    outside = tmp_path / "outside"
    outside.mkdir()
    anchors = proj / "assets" / "anchors"
    anchors.rmdir()
    subprocess.run(["cmd", "/c", "mklink", "/J", str(anchors), str(outside)], check=True, capture_output=True)
    try:
        assert _code(lp.promote, proj, "CHAR_ANDRE", _image(tmp_path / "t.png")) == "DESIGN_PATH_OUTSIDE"
        assert list(outside.iterdir()) == []
    finally:
        os.rmdir(anchors)  # remove the junction itself, never through it


def test_plan_refuses_two_design_stills_with_one_id(tmp_path):
    proj = _make_project(tmp_path)
    bible = json.loads((proj / "story_bible.json").read_text(encoding="utf-8"))
    bible["characters"][0]["anchor_image"] = "LOC_FARM__master_plate.png"
    (proj / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    assert _code(lp.plan, proj) == "DESIGN_ID_CONFLICT"
    assert not (proj / DESIGN_STILLS_NAME).exists()
    # the same collision across two plan calls
    assert lp.plan(proj, ["anchors"])["ok"]
    before = (proj / DESIGN_STILLS_NAME).read_bytes()
    assert _code(lp.plan, proj, ["plates"]) == "DESIGN_ID_CONFLICT"
    assert (proj / DESIGN_STILLS_NAME).read_bytes() == before


def test_design_still_fingerprint_covers_the_aspect_ratio(proj):
    lp.plan(proj)
    shots = load_shots(proj)
    andre = shots["CHAR_ANDRE"]
    assert render_fingerprint(andre, False) != render_fingerprint({**andre, "aspect_ratio": "9:16"}, False)
    s001 = shots["S001"]  # manifest shots keep their digest (no in-flight job goes stale)
    assert render_fingerprint(s001, False) == render_fingerprint({**s001, "aspect_ratio": "9:16"}, False)


# ---- CLI -------------------------------------------------------------------------------------------------------------

def test_cli_lane_design_plan_and_spec(tmp_path, proj):
    scratch = tmp_path / "scratch"
    env = {**os.environ, "PYTHONPATH": str(SRC), "MUSE_DATA_DIR": str(scratch / "muse-data"),
           "AFP_STATE_DIR": str(scratch / "afp"), "MUSE_HALT_FILE": str(scratch / "muse_halt.json"),
           "PYTHONIOENCODING": "utf-8"}

    def run(*args):
        done = subprocess.run([sys.executable, "-m", "muse_studio.cli", "lane-design", str(proj), *args],
                              env=env, capture_output=True, text=True, timeout=120)
        return done.returncode, json.loads(done.stdout)

    rc, out = run("plan", "--group", "anchors")
    assert rc == 0 and out["planned"] == ["CHAR_ANDRE"]
    spec_path = tmp_path / "spec.json"
    rc, out = run("spec", "--kind", "stills", "--ids", "CHAR_ANDRE", "--film-root", str(tmp_path / "afp_film"),
                  "--wave-id", "w01", "--account-id", "acctdry", "--lease-key", "dry-lease", "--epoch", "1",
                  "--muse-tag", TAG, "--out", str(spec_path))
    assert rc == 0 and out["broker_children"] == ["CHAR_ANDRE_v1_t1=1@CHAR_ANDRE:v1"]
    assert json.loads(spec_path.read_text(encoding="utf-8"))["slots"][0]["shot_id"] == "CHAR_ANDRE"
    rc, out = run("spec", "--kind", "stills", "--ids", "S001", "--film-root", str(tmp_path / "afp_film"),
                  "--wave-id", "w01", "--account-id", "acctdry", "--lease-key", "dry-lease", "--epoch", "1",
                  "--muse-tag", TAG)
    assert rc == 1 and out["code"] == "DESIGN_STILL_UNKNOWN"


# ---- scene keyframes group + stale design check (L45) ----------------------------------------------------------------

def _scene_project(tmp_path: Path) -> Path:
    """The fixture project whose manifest shots S001 / S002 share one scene keyframe key (planned as KF_S001)."""
    proj = _make_project(tmp_path, extra_shot_ids=("S002",))
    mpath = proj / "shots_manifest.json"
    manifest = json.loads(mpath.read_text(encoding="utf-8"))
    for shot in manifest["shots"]:
        shot.update({"keyframe_key": "KEY_FARM_A", "location": "LOC_FARM", "characters_present": ["ANDRE"],
                     "primary_character_id": "ANDRE", "framing": "Medium Shot"})
    mpath.write_text(json.dumps(manifest), encoding="utf-8")
    return proj


def _bible_edit(proj: Path, fn) -> None:
    path = proj / "story_bible.json"
    bible = json.loads(path.read_text(encoding="utf-8"))
    fn(bible)
    path.write_text(json.dumps(bible, indent=2), encoding="utf-8")


def test_plan_scenes_group_names_the_item_after_the_first_shot_of_the_key(tmp_path):
    proj = _scene_project(tmp_path)
    out = lp.plan(proj, ["scenes"])
    assert out["planned"] == ["KF_S001"]
    item = load_design_items(proj)["KF_S001"]
    assert item["design_kind"] == "plate" and item["kf_id"] == "KEY_FARM_A"
    assert item["design_target"] == "assets/setups/KF_S001.png"
    bible = json.loads((proj / "story_bible.json").read_text(encoding="utf-8"))
    manifest = json.loads((proj / "shots_manifest.json").read_text(encoding="utf-8"))
    (kf,) = lp.KeyframeComposer.plan_missing_scene_keyframes(bible, manifest, proj)
    assert item["compiled_prompt"] == kf.prompt and item["aspect_ratio"] == kf.aspect_ratio
    assert "a red barn and a muddy yard" in item["compiled_prompt"]
    # the default groups include the scenes group
    assert "KF_S001" in lp.plan(proj)["planned"]


def test_spec_stills_passes_after_plan_and_goes_stale_when_the_bible_changes(tmp_path):
    proj = _scene_project(tmp_path)
    lp.plan(proj)
    ids = ["CHAR_ANDRE", "LOC_FARM__master_plate", "KF_S001"]
    assert [s["slot_id"] for s in _spec(proj, "stills", ids)["spec"]["slots"]] == ids
    # a location look changes (plate + scene prompts) without re-planning
    _bible_edit(proj, lambda b: b["locations"][0].update(look_verbatim="a blue silo and a dry field"))
    for sid in ("LOC_FARM__master_plate", "KF_S001"):
        with pytest.raises(lp.LanePlanError) as ei:
            _spec(proj, "stills", [sid])
        assert ei.value.code == "DESIGN_STALE" and "compiled_prompt" in ei.value.reason
    assert _spec(proj, "stills", ["CHAR_ANDRE"])["ok"]  # an unchanged design still is still fine
    lp.plan(proj)
    assert _spec(proj, "stills", ids)["ok"]
    # a character look changes: the anchor goes stale too
    _bible_edit(proj, lambda b: b["characters"][0].update(look_verbatim="a short farmer in a hat"))
    assert _code(_spec, proj, "stills", ["CHAR_ANDRE"]) == "DESIGN_STALE"
    lp.plan(proj)
    assert _spec(proj, "stills", ["CHAR_ANDRE"])["ok"]


def test_spec_stills_refuses_a_design_the_planner_no_longer_lists(tmp_path):
    proj = _scene_project(tmp_path)
    lp.plan(proj)
    mpath = proj / "shots_manifest.json"
    manifest = json.loads(mpath.read_text(encoding="utf-8"))
    for shot in manifest["shots"]:
        shot.pop("keyframe_key")
    mpath.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(lp.LanePlanError) as ei:
        _spec(proj, "stills", ["KF_S001"])
    assert ei.value.code == "DESIGN_STALE" and "not planned any more" in ei.value.reason


def test_cli_accepts_the_scenes_group(tmp_path):
    proj = _scene_project(tmp_path)
    env = {**os.environ, "PYTHONPATH": str(SRC), "MUSE_DATA_DIR": str(tmp_path / "muse-data"),
           "AFP_STATE_DIR": str(tmp_path / "afp"), "MUSE_HALT_FILE": str(tmp_path / "muse_halt.json"),
           "PYTHONIOENCODING": "utf-8"}
    done = subprocess.run([sys.executable, "-m", "muse_studio.cli", "lane-design", str(proj), "plan", "--group", "scenes"],
                          env=env, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0 and json.loads(done.stdout)["planned"] == ["KF_S001"]


# ---- corrections for an automatic keyframe resend --------------------------------------------------------------------
def test_spec_stills_corrections_extend_the_prompt_but_not_the_digest(proj):
    lp.plan(proj)
    ids = ["CHAR_ANDRE", "LOC_FARM__master_plate"]
    plain = _spec(proj, "stills", ids)["spec"]["slots"]
    text = "Correction: Each person appears exactly once in the frame.  "
    fixed = _spec(proj, "stills", ids, corrections={"CHAR_ANDRE": text})
    a, b = fixed["spec"]["slots"]
    assert a["prompt_text"] == plain[0]["prompt_text"].rstrip() + " " + text.strip()
    assert b["prompt_text"] == plain[1]["prompt_text"]
    assert [s["input_digest"] for s in (a, b)] == [s["input_digest"] for s in plain]
    assert [set(s) for s in (a, b)] == [set(s) for s in plain]
    assert fixed["broker_children"] == _spec(proj, "stills", ids)["broker_children"]


def test_spec_corrections_refusals(proj):
    lp.plan(proj)
    assert _code(_spec, proj, "video", ["S001"], corrections={"S002": "x"}) == "USAGE"
    assert _code(_spec, proj, "stills", ["CHAR_ANDRE"], corrections={"LOC_FARM__master_plate": "x"}) == "USAGE"


def test_spec_video_corrections_reach_the_prompt_but_not_the_digest(proj):
    """A retried take is never sent with an unchanged prompt: the slot carries the sentence the lane appends."""
    plain = _spec(proj, "video", ["S001"])
    text = "Hold the camera still for the whole take: no zoom, no push-in."
    fixed = _spec(proj, "video", ["S001"], corrections={"S001": "  " + text + "  "})
    (a,), (b,) = plain["spec"]["slots"], fixed["spec"]["slots"]
    assert b["prompt_suffix"] == text and "prompt_suffix" not in a
    assert b["prompt_text"] == a["prompt_text"].rstrip() + " " + text
    assert {k: v for k, v in b.items() if k not in ("prompt_text", "prompt_suffix")} ==         {k: v for k, v in a.items() if k != "prompt_text"}
    assert fixed["broker_children"] == plain["broker_children"]


def test_cli_lane_design_spec_corrections(tmp_path, proj):
    scratch = tmp_path / "scratch"
    env = {**os.environ, "PYTHONPATH": str(SRC), "MUSE_DATA_DIR": str(scratch / "muse-data"),
           "AFP_STATE_DIR": str(scratch / "afp"), "MUSE_HALT_FILE": str(scratch / "muse_halt.json"),
           "PYTHONIOENCODING": "utf-8"}

    def run(*args):
        done = subprocess.run([sys.executable, "-m", "muse_studio.cli", "lane-design", str(proj), *args],
                              env=env, capture_output=True, text=True, timeout=120)
        return done.returncode, json.loads(done.stdout)

    assert run("plan", "--group", "anchors")[0] == 0
    base = ["spec", "--kind", "stills", "--ids", "CHAR_ANDRE", "--film-root", str(tmp_path / "afp_film"),
            "--wave-id", "w01", "--account-id", "acctdry", "--lease-key", "dry-lease", "--epoch", "1",
            "--muse-tag", TAG]
    good = tmp_path / "corr.json"
    good.write_text(json.dumps({"CHAR_ANDRE": "Correction: one person only."}), encoding="utf-8")
    rc, out = run(*base, "--take-index", "2", "--corrections", str(good))
    assert rc == 0 and out["spec"]["slots"][0]["prompt_text"].endswith(" Correction: one person only.")
    assert out["broker_children"] == ["CHAR_ANDRE_v1_t2=1@CHAR_ANDRE:v1"]
    for name, body in (("missing.json", None), ("list.json", "[1]"), ("junk.json", "{nope")):
        path = tmp_path / name
        if body is not None:
            path.write_text(body, encoding="utf-8")
        rc, out = run(*base, "--corrections", str(path))
        assert rc == 1 and out["code"] == "USAGE"


def test_cli_lane_design_promote_replace_flag(tmp_path, proj, monkeypatch, capsys):
    from muse_studio import cli
    lp.plan(proj)
    take = _image(tmp_path / "takes" / "andre.png", seed=1)
    other = _image(tmp_path / "takes" / "andre2.png", seed=2)
    args = ["lane-design", str(proj), "promote", "--shot-id", "CHAR_ANDRE", "--take"]
    assert cli.main(args + [str(take)]) == 0
    capsys.readouterr()
    assert cli.main(args + [str(other)]) == 1
    assert json.loads(capsys.readouterr().out)["code"] == "DESIGN_STILL_CONFLICT"
    assert cli.main(args + [str(other), "--replace"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "REPLACED"
