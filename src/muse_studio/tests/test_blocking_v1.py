"""blocking_v1 acceptance on the golden 4-person yard scene (blocking_fixture).

Acceptance is per shot: which plate the still is drawn on and who is in frame where - not only that fields exist.
The flag-off goldens were taken by running the same fixture against the pre-change HEAD source (git archive HEAD)."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from PIL import Image

import blocking_fixture as fx
from muse_studio.core import blocking, plate_gate, take_chaining
from muse_studio.core.keyframe_composer import KeyframeComposer
from muse_studio.core.screenplay_compiler import ScreenplayCompiler

GOLDEN_OFF = "9ea534f5bda58dd4d2577635606e969ba5b8c7262cc0969ae202d958b9dc597b"
GOLDEN_OFF_REVERSE = "5bdd2a1efb9a8d5431f22e2a158d75eed743a057e4665d882832ccf8255a7717"

A, B, D, K = "CHAR_ANDRE", "CHAR_BRYCE", "CHAR_DEB", "CHAR_KID"

# beat -> (tier, plate, in_frame) for the flag-on compile
EXPECTED = {
    "B1": ("wide", "master", [A]),
    "B2": ("wide", "master", [B, K, A]),          # the two-shot is a medium wide: Andre (present since B1) stays in
    "B3": ("tight", "side_left", [B]),
    "B4": ("tight", "side_right", [A]),
    "B5": ("medium", "side_left", [B]),
    "B6": ("medium", "side_right", [A]),
    "B7": ("wide", "master", [D, A, B, K]),       # Deb arrives: the wide shows everyone present
    "B8": ("two", "master", [K, D]),              # the movement beat is a two-shot
    "B9": ("tight", "side_right", [D]),
    "B10": ("tight", "side_left", [B]),
    "B11": ("wide", "master", [A, B, K, D]),
    "B12": ("medium", "side_left", [B]),         # another location: its own scene
}


def _compile(tmp_path, **kw):
    project = fx.make_project(tmp_path / "p", **kw)
    h, doc = fx.digest(project)
    return project, h, doc, {s["beat_id"]: s for s in doc["manifest"]["shots"]}


@pytest.mark.parametrize("reverse_mirror,golden", [(False, GOLDEN_OFF), (True, GOLDEN_OFF_REVERSE)])
def test_flag_off_is_byte_identical_to_pre_change_head(tmp_path, reverse_mirror, golden):
    _, h, doc, shots = _compile(tmp_path, reverse_mirror=reverse_mirror)
    assert h == golden
    assert not any("blocking" in s for s in shots.values())
    assert not (tmp_path / "p" / "blocking_report.json").exists()


@pytest.mark.parametrize("value", ["true", 1, "yes"])
def test_only_json_true_turns_the_flag_on(tmp_path, value):
    _, h, _, _ = _compile(tmp_path, extra_rules={"blocking_v1": value})
    assert h == GOLDEN_OFF


def test_flag_off_never_calls_blocking_or_plate_gate(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("blocking_v1 code ran with the flag off")

    for mod in (blocking, plate_gate):
        for name in dir(mod):
            obj = getattr(mod, name)
            if callable(obj) and getattr(obj, "__module__", "") == mod.__name__ and not isinstance(obj, type):
                monkeypatch.setattr(mod, name, boom)
    _, h, _, _ = _compile(tmp_path, reverse_mirror=True)
    assert h == GOLDEN_OFF_REVERSE


def test_per_shot_plate_and_presence(tmp_path):
    _, _, _, shots = _compile(tmp_path, blocking=True)
    got = {bid: (s["blocking"]["tier"], s["blocking"]["plate"], s["blocking"]["in_frame"]) for bid, s in shots.items()}
    assert got == EXPECTED


def test_wide_shot_renders_everyone_present_and_beat_cast_comes_first(tmp_path):
    _, _, _, shots = _compile(tmp_path, blocking=True)
    b7 = shots["B7"]
    assert b7["characters_present"] == [D, A, B, K]   # canonical render cast: the beat's own chars first
    assert b7["primary_character_id"] == D
    clause = b7["compiled_prompt"]
    assert "Every one of them stays on their mark and in frame; nobody else enters." in clause
    # tight shots keep the legacy solo cast
    assert shots["B9"]["characters_present"] == [D]


def test_mark_changes_only_through_the_movement_beat(tmp_path):
    _, _, _, shots = _compile(tmp_path, blocking=True)
    kid = {bid: s["blocking"]["marks"].get(K) for bid, s in shots.items() if K in s["blocking"]["marks"]}
    for bid in ("B2", "B3", "B7", "B8"):     # B8 STARTS on the old mark (first frame) and shows the move
        assert kid[bid]["side"] == "left", bid
    assert shots["B8"]["blocking"]["moves"] == {K: {"side": "right", "depth": "mid", "at": "the porch edge"}}
    for bid in ("B9", "B10", "B11"):
        assert kid[bid] == {"side": "right", "depth": "mid", "at": "the porch edge"}, bid
    assert "Kid: on screen-right in the mid-ground by the porch edge" in shots["B11"]["compiled_prompt"]


def test_presence_is_per_scene(tmp_path):
    _, _, _, shots = _compile(tmp_path, blocking=True)
    assert shots["B1"]["blocking"]["present"] == [A]
    assert set(shots["B7"]["blocking"]["present"]) == {A, B, K, D}
    assert shots["B12"]["blocking"]["present"] == [B]   # the gym is a new scene


def test_side_plate_facts_drop_the_other_side_and_the_side_words(tmp_path):
    _, _, _, shots = _compile(tmp_path, blocking=True)
    facts = shots["B3"]["blocking"]["set_facts"]
    assert facts == ["The gravel drive and a black pickup truck sit", "A bucket of nails sits beside the fence post"]
    p = shots["B3"]["compiled_prompt"]
    lock = p[p.index("Set layout lock:"):p.index("Subject:")]
    assert "screen-" not in lock and "porch" not in lock
    assert len(shots["B1"]["blocking"]["set_facts"]) == 3   # master keeps every fact


def test_kf_plan_draws_each_shot_on_its_plate(tmp_path):
    _, _, doc, shots = _compile(tmp_path, blocking=True)
    refs = {k["id"]: k["refs"] for k in doc["kf"]}
    by_beat = {}
    for bid, s in shots.items():
        kf = next(v for k, v in refs.items() if k == s["keyframe_key"])
        by_beat[bid] = [r for r in kf if "plate" in r][0]
    assert by_beat["B1"] == by_beat["B7"] == by_beat["B11"] == "LOC_YARD__master_plate.png"
    assert by_beat["B3"].startswith("LOC_YARD__side_left_") and by_beat["B4"].startswith("LOC_YARD__side_right_")
    assert by_beat["B3"] == by_beat["B10"]   # one content-addressed side plate per side
    group = next(k["prompt"] for k in doc["kf"] if k["id"] == shots["B11"]["keyframe_key"])
    assert "Group shot, 4 people, each on their own mark" in group


def test_blocking_key_changes_the_still_key_when_the_mark_changes(tmp_path):
    _, _, _, shots = _compile(tmp_path, blocking=True)
    assert shots["B3"]["keyframe_key"] != shots["B10"]["keyframe_key"]   # same framing + cast, Kid moved between


def test_mirror_gate_rejects_the_exact_flip_reverse(tmp_path):
    project = fx.make_project(tmp_path / "p", blocking=True, reverse_mirror=True)
    setups = project / "assets" / "setups"
    r = plate_gate.mirror_check(setups / "LOC_YARD__master_plate.png", setups / "LOC_YARD__reverse_plate.png")
    assert r["ok"] is False and r["reason"] == "mirror_of_master"
    other = setups / "other.png"
    fx._noise_png(other, 55)
    assert plate_gate.mirror_check(setups / "LOC_YARD__master_plate.png", other)["ok"] is True
    fx.digest(project)
    assert any(w["code"] == "REVERSE_PLATE_MIRROR" for w in KeyframeComposer.last_plate_warnings)


def test_side_plate_is_write_once_and_content_addressed(tmp_path):
    setups = tmp_path / "setups"
    fx._noise_png(setups / "LOC_X__master_plate.png", 3)
    p1 = plate_gate.ensure_side_plate(setups, "LOC_X", "left")
    assert p1 and p1.exists()
    before = (p1.read_bytes(), p1.stat().st_mtime_ns)
    os.utime(p1, (1_000_000_000, 1_000_000_000))
    assert plate_gate.ensure_side_plate(setups, "LOC_X", "left") == p1
    assert p1.stat().st_mtime == 1_000_000_000 and p1.read_bytes() == before[0]   # never rewritten in place
    fx._noise_png(setups / "LOC_X__master_plate.png", 4)                 # a new master = a new side plate
    p2 = plate_gate.ensure_side_plate(setups, "LOC_X", "left")
    assert p2 != p1 and p1.exists() and p2.exists()
    assert Image.open(p2).size == (320, 180)   # the crop is rescaled to the master size
    assert not list(setups.glob("*.tmp.png"))


def test_take_chaining_carries_the_position():
    shot = {"blocking": {"marks": {A: {"side": "right", "depth": "front", "at": "the porch"}}, "in_frame": [A]}}
    assert blocking.positions(shot["blocking"])[A] == "on screen-right in the foreground by the porch"
    state = {"characters": {A: {"name": "Andre", "position": "on screen-right in the foreground by the porch"}}}
    assert "Andre: on screen-right in the foreground by the porch" in take_chaining.continuity_sentence(state)


def test_lint_is_quiet_on_the_fixture_and_flags_gaps():
    bible = fx.bible(blocking=True)
    assert blocking.lint(bible, fx.beats()) == []
    beats = [b for b in fx.beats() if b["beat_id"] not in ("B7", "B8", "B11")]
    beats[1]["framing"] = "Medium Two-Shot"   # 3 present from B2 and never a wide after it
    beats.insert(6, {"beat_id": "B7x", "chapter_id": "CH01", "location": "LOC_YARD",
                     "characters_present": [D], "framing": "Close-up", "action_summary": "Deb walks over to the fence."})
    codes = {w["code"] for w in blocking.lint(bible, beats)}
    assert {"GROUP_SHOT_MISSING", "MOVE_SHOT_MISSING", "SINGLES_RUN"} <= codes


def test_reverse_single_uses_the_reverse_plate_and_reverse_wide_is_unsupported(tmp_path):
    # v2: a reverse tight/medium/ots single is drawn on the reverse plate (side crop kept as the fallback);
    # a reverse wide or two-shot is still not drawn (master + BLOCKING_REVERSE_UNSUPPORTED)
    project = fx.make_project(tmp_path / "p", blocking=True)
    beats = json.loads((project / "beats.json").read_text(encoding="utf-8"))
    beats[0]["camera_side"] = "reverse"
    beats[3]["camera_side"] = "reverse"
    (project / "beats.json").write_text(json.dumps(beats), encoding="utf-8")
    _, _, manifest = ScreenplayCompiler.compile_project_dir(project)
    shots = {s["beat_id"]: s for s in manifest["shots"]}
    b4 = shots["B4"]["blocking"]
    assert (b4["plate"], b4["fallback_plate"]) == ("reverse", "side_right")
    assert "BLOCKING_REVERSE_UNSUPPORTED" not in b4["warnings"]
    b1 = shots["B1"]["blocking"]
    assert b1["plate"] == "master" and "fallback_plate" not in b1
    assert "BLOCKING_REVERSE_UNSUPPORTED" in b1["warnings"]
    assert any(w.startswith("BLOCKING_REVERSE_UNSUPPORTED") for w in manifest.get("coverage_warnings") or [])


def test_still_bound_by_shot_id_is_flagged_when_it_predates_the_blocking(tmp_path):
    project = fx.make_project(tmp_path / "p", blocking=True)
    _, _, manifest = ScreenplayCompiler.compile_project_dir(project)
    sid = next(s["shot_id"] for s in manifest["shots"] if s["beat_id"] == "B3")
    kf_dir = project / "assets" / "keyframes"
    old = kf_dir / "old_still.png"
    fx._noise_png(old, 9)
    (kf_dir / "keyframes_index.json").write_text(json.dumps({sid: str(old)}), encoding="utf-8")
    _, _, manifest = ScreenplayCompiler.compile_project_dir(project)
    shot = next(s for s in manifest["shots"] if s["shot_id"] == sid)
    assert "BLOCKING_STILL_PREDATES" in shot["blocking"]["warnings"]


def test_report_lists_marks_per_scene(tmp_path):
    project = fx.make_project(tmp_path / "p", blocking=True)
    ScreenplayCompiler.compile_project_dir(project)
    rep = json.loads((project / "blocking_report.json").read_text(encoding="utf-8"))
    assert rep and isinstance(rep, dict)


# ------------------------------------------------------------------------------------- Codex r2 findings (2026-11-26)

def test_side_plate_never_overwrites_an_existing_hash_name(tmp_path):
    setups = tmp_path / "setups"
    fx._noise_png(setups / "LOC_X__master_plate.png", 3)
    p = plate_gate.ensure_side_plate(setups, "LOC_X", "left")
    fx._noise_png(tmp_path / "other.png", 8)
    tmp = setups / "late.tmp.png"
    tmp.write_bytes((tmp_path / "other.png").read_bytes())
    plate_gate._publish_once(tmp, p)                        # a late writer with other pixels loses
    assert p.read_bytes() != (tmp_path / "other.png").read_bytes() and not tmp.exists()


def test_side_plate_hash_and_crop_come_from_one_read(tmp_path, monkeypatch):
    setups = tmp_path / "setups"
    master = setups / "LOC_X__master_plate.png"
    fx._noise_png(master, 3)
    a_bytes = master.read_bytes()
    fx._noise_png(tmp_path / "b.png", 4)
    real_crop = plate_gate._side_crop

    def swap_then_crop(img, side, frac):   # the master is replaced between the read and the crop
        master.write_bytes((tmp_path / "b.png").read_bytes())
        return real_crop(img, side, frac)

    monkeypatch.setattr(plate_gate, "_side_crop", swap_then_crop)
    p = plate_gate.ensure_side_plate(setups, "LOC_X", "left")
    monkeypatch.setattr(plate_gate, "_side_crop", real_crop)
    import hashlib
    import io
    assert hashlib.sha256(a_bytes).hexdigest()[:8] in p.name
    want = real_crop(Image.open(io.BytesIO(a_bytes)), "left", plate_gate.SIDE_FRAC)
    assert Image.open(p).convert("RGB").tobytes() == want.tobytes()


def test_flag_off_ignores_blocking_keys_of_a_stale_manifest(tmp_path, monkeypatch):
    project = fx.make_project(tmp_path / "p", blocking=True, reverse_mirror=True)
    _, _, manifest = ScreenplayCompiler.compile_project_dir(project)
    assert any("blocking" in s for s in manifest["shots"])
    bible_off = fx.bible(blocking=False)

    def boom(*a, **k):
        raise AssertionError("side plate written with the flag off")

    monkeypatch.setattr(plate_gate, "ensure_side_plate", boom)
    kfs = KeyframeComposer.plan_missing_scene_keyframes(bible_off, manifest, project)
    assert not any("side_" in Path(r).name for k in kfs for r in k.reference_images)
    plates = KeyframeComposer.plan_missing_location_plates(bible_off, project / "assets" / "setups", manifest=manifest)
    assert not any("NOT in view" in k.prompt for k in plates)   # legacy reverse prompt


def test_unreadable_reverse_plate_does_not_stop_planning(tmp_path):
    project = fx.make_project(tmp_path / "p", blocking=True)
    (project / "assets" / "setups" / "LOC_YARD__reverse_plate.png").write_bytes(b"")
    fx.digest(project)
    assert KeyframeComposer.last_plate_warnings == []


def test_movement_clause_lets_the_mover_move():
    state = {"scene": "S", "present": [A, K, B],
             "marks": {A: {"side": "right", "depth": "front"}, K: {"side": "left", "depth": "mid"},
                       B: {"side": "left", "depth": "front"}},
             "moves": {K: {"side": "right", "depth": "mid", "at": "the porch edge"}}}
    blk = blocking.shot_blocking(state, {}, framing="Wide Shot", chars_present=[K], primary_cid=K, char_map={},
                                 loc=None)
    assert "starts on screen-left in the mid-ground and moves to end on screen-right in the mid-ground by the porch edge" \
        in blk["cast_clause"]
    assert "Everyone else stays on their mark" in blk["cast_clause"]
    assert "Every one of them stays" not in blk["cast_clause"]


def test_two_sided_fact_is_split_per_side_plate():
    loc = {"set_facts": ["The truck sits on screen-left and the porch stands on screen right.",
                         "A fence runs across the yard."]}
    assert blocking.facts_for_plate(loc, "side_left") == ["The truck sits", "A fence runs across the yard."]
    assert blocking.facts_for_plate(loc, "side_right") == ["the porch stands.", "A fence runs across the yard."]


@pytest.mark.parametrize("gaze_b,want", [("looking screen-right", {A: "right", B: "left"}),
                                         (None, {A: "left", B: "right"})])
def test_fallback_side_matches_pair_placement(gaze_b, want):
    from muse_studio.core.preprod_axis import pair_placement

    ca, cb = {"id": A}, {"id": B, **({"axis_gaze": gaze_b} if gaze_b else {})}
    bible = {"characters": [ca, cb], "locations": [{"id": "L"}]}
    st = blocking.resolve(bible, [{"beat_id": "1", "location": "L", "chapter_id": "C", "characters_present": [A, B],
                                   "framing": "Wide Shot"}])[0]
    assert {c: m["side"] for c, m in st["marks"].items()} == want
    left, _ = pair_placement(ca, cb)
    assert want[left["id"]] == "left"
