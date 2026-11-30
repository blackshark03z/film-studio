"""WP SO1 (inrun_handoff_v1), Muse side: the per-shot hand-off patch equals a full compile with the cached opening,
the one writer keeps concurrent keys, the dispatch pin refuses a moved design, and compile refuses to overwrite a
hand-off written while it ran. Fakes only: no model, no Muse send."""
from __future__ import annotations

import copy
import json
import threading
from pathlib import Path

import pytest
from PIL import Image

from muse_studio.core import shot_design as sd
from muse_studio.core import take_chaining as tc

BIBLE = {"world_rules": {sd.FLAG: True, sd.HANDOFF_FLAG: True},
         "characters": [{"id": "ANDRE", "name": "Andre Quinn", "age": 44, "gender": "male"}]}

SHAPES = {
    # "Opening state:" anchor before "One continuous action:"
    "anchor": ("Wide shot of the yard. Opening state: Andre stands by the gate, planned. One continuous action: Andre "
               "walks to the well. [0-5s] Andre lifts the bucket."),
    # "Hold the exact opening state of image 1:" anchor followed by a timeline
    "hold_timeline": ("Image 1 is the exact first frame of the shot. [0-0.5s] Hold the exact opening state of image 1: "
                      "Andre stands by the door. [0.5-9.5s] Andre turns."),
    # dialogue opener without an anchor and without a timeline: the opening is inserted (appended)
    "anchorless": "Medium shot of Andre at the kitchen table. Andre says the rent is due tomorrow.",
}
TEXT = {1: "Andre stands at the gate with both hands empty, facing the well, mouth closed",
        2: "Andre crouches beside the bucket with one hand on the rope, eyes down, mouth closed"}
COLOR = {1: (10, 20, 30), 2: (200, 10, 10)}
CONT = tc.continuity_sentence({"light": "low dusk light", "weather": "dry"})


def _frame(project: Path, n: int) -> Path:
    path = project / "KF_S1.png"
    Image.new("RGB", (32, 18), COLOR[n]).save(path)
    return path


def _raw(project: Path, shape: str) -> dict:
    return {"shot_id": "S1", "characters_present": ["ANDRE"], "first_frame_path": str(project / "KF_S1.png"),
            "compiled_prompt": SHAPES[shape]}


def _compile(project: Path, raw: dict, cont: bool) -> dict:
    """What a full recompile writes for the shot: ``apply`` (cache as on disk) then annotate's continuity sentence."""
    m = {"shots": [copy.deepcopy(raw)]}
    sd.apply(project, sd_bible(), m)
    shot = m["shots"][0]
    if cont:
        prompt = shot["compiled_prompt"]
        new = tc._insert_sentence(prompt, CONT)
        shot["continuity"] = {"light": "low dusk light", "sentence": CONT if new != prompt else None}
        shot["compiled_prompt"] = new
    return shot


def sd_bible() -> dict:
    return copy.deepcopy(BIBLE)


def _write_manifest(project: Path, shots) -> None:
    (project / "shots_manifest.json").write_text(json.dumps({"shots": shots}, indent=2), encoding="utf-8")


def _shot(project: Path) -> dict:
    return json.loads((project / "shots_manifest.json").read_text(encoding="utf-8"))["shots"][0]


@pytest.mark.parametrize("cont", [False, True])
@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_handoff_patch_equals_a_full_compile_for_two_stills(tmp_path, shape, cont):
    (tmp_path / "story_bible.json").write_text(json.dumps(BIBLE), encoding="utf-8")
    _frame(tmp_path, 1)
    raw = _raw(tmp_path, shape)
    _write_manifest(tmp_path, [_compile(tmp_path, raw, cont)])        # compiled before any description: planned
    assert _shot(tmp_path)["shot_design"]["opening_source"] == "planned"
    for n in (1, 2):
        sha = sd._sha256(_frame(tmp_path, n))
        res = sd.handoff_apply(tmp_path, "S1", sha, TEXT[n])
        assert res["ok"] and res["code"] == "BOUND", res
        got = _shot(tmp_path)
        want = _compile(tmp_path, raw, cont)          # the cache row the hand-off merged is what a recompile reads
        assert got == want, (shape, cont, n)
        assert got["shot_design"]["frame_sha256"] == sha and got["shot_design"]["opening_text"] == TEXT[n]
        assert got["compiled_prompt"].count("opening state") <= 1
        # idempotent: the same call writes nothing
        again = sd.handoff_apply(tmp_path, "S1", sha, TEXT[n])
        assert again["ok"] and again["written"] is False and _shot(tmp_path) == got


def test_handoff_keeps_a_first_frame_chain_block_restorable(tmp_path):
    (tmp_path / "story_bible.json").write_text(json.dumps(BIBLE), encoding="utf-8")
    _frame(tmp_path, 1)
    raw = _raw(tmp_path, "anchor")
    base = _compile(tmp_path, raw, True)
    chained = copy.deepcopy(base)
    chained["chain"] = {"decision": "CHAIN", "prev_shot_id": "S0", "applied": None}
    chained["chain"]["applied"] = tc._apply_first_frame(chained, "chain/S0_last.png", 4.9, "c" * 64, "raw_last",
                                                        "f" * 64, "Andre stands at the well, both hands on the rope",
                                                        "model")
    _write_manifest(tmp_path, [chained])
    sha = sd._sha256(tmp_path / "KF_S1.png")
    res = sd.handoff_apply(tmp_path, "S1", sha, TEXT[1])
    assert res["code"] == "BOUND", res
    got = _shot(tmp_path)
    applied = got["chain"]["applied"]
    assert got["first_frame_path"] == "chain/S0_last.png" and applied["frame_sha256"] == "f" * 64
    assert applied["opening_old"] == f"Opening state: {TEXT[1]}."
    want = _compile(tmp_path, raw, True)
    stripped = tc._strip_chain(got)
    assert {k: v for k, v in stripped.items() if k != "chain"} == want


def test_handoff_refuses_before_any_write(tmp_path):
    (tmp_path / "story_bible.json").write_text(json.dumps(BIBLE), encoding="utf-8")
    _frame(tmp_path, 1)
    _write_manifest(tmp_path, [_compile(tmp_path, _raw(tmp_path, "anchor"), False)])
    before = (tmp_path / "shots_manifest.json").read_bytes()
    assert sd.handoff_apply(tmp_path, "S1", "0" * 64, TEXT[1])["code"] == "SHA_MISMATCH"
    sha = sd._sha256(tmp_path / "KF_S1.png")
    assert sd.handoff_apply(tmp_path, "S1", sha, None)["code"] == "NO_TEXT"
    assert sd.handoff_apply(tmp_path, "S9", sha, TEXT[1])["code"] == "SHOT_UNKNOWN"
    job = tmp_path / "jobs" / "j1"
    job.mkdir(parents=True)
    (job / "batch_request.json").write_text(json.dumps({"slots": [{"shot_id": "S1"}]}), encoding="utf-8")
    assert sd.handoff_apply(tmp_path, "S1", sha, TEXT[1])["code"] == "IN_FLIGHT"
    assert (tmp_path / "shots_manifest.json").read_bytes() == before
    assert not (tmp_path / sd.OPENINGS_FILE).exists()


def test_handoff_without_characters_binds_the_frame_only(tmp_path):
    (tmp_path / "story_bible.json").write_text(json.dumps(BIBLE), encoding="utf-8")
    _frame(tmp_path, 1)
    raw = dict(_raw(tmp_path, "anchor"), characters_present=[])
    _write_manifest(tmp_path, [_compile(tmp_path, raw, False)])
    sha = sd._sha256(tmp_path / "KF_S1.png")
    d = sd.handoff_describe(tmp_path, "S1", sha, describer=lambda *a: pytest.fail("no model call"))
    assert d["code"] == "NO_OPENING" and d["text"] is None
    res = sd.handoff_apply(tmp_path, "S1", sha, None)
    assert res["code"] == "NO_OPENING" and res["written"] is False
    assert _shot(tmp_path) == _compile(tmp_path, raw, False)
    assert not (tmp_path / sd.OPENINGS_FILE).exists()


def test_describe_is_read_only_and_cache_aware(tmp_path):
    (tmp_path / "story_bible.json").write_text(json.dumps(BIBLE), encoding="utf-8")
    _frame(tmp_path, 1)
    _write_manifest(tmp_path, [_compile(tmp_path, _raw(tmp_path, "anchor"), False)])
    sha = sd._sha256(tmp_path / "KF_S1.png")
    calls = []
    desc = lambda f, s, n: calls.append(1) or TEXT[1]  # noqa: E731
    before = (tmp_path / "shots_manifest.json").read_bytes()
    d = sd.handoff_describe(tmp_path, "S1", sha, describer=desc)
    assert d["code"] == "DESCRIBED" and d["source"] == "model" and d["text"] == TEXT[1]
    assert (tmp_path / "shots_manifest.json").read_bytes() == before and not (tmp_path / sd.OPENINGS_FILE).exists()
    assert sd.handoff_describe(tmp_path, "S1", "1" * 64, describer=desc)["code"] == "SHA_MISMATCH"
    sd.handoff_apply(tmp_path, "S1", sha, d["text"])
    d2 = sd.handoff_describe(tmp_path, "S1", sha, describer=desc)
    assert d2["source"] == "cache" and len(calls) == 1
    bad = sd.handoff_describe(tmp_path, "S1", sha, describer=lambda *a: "[0-1s] no")
    assert bad["code"] == "DESCRIBED"   # cache row wins over the describer
    (tmp_path / sd.OPENINGS_FILE).unlink()
    assert sd.handoff_describe(tmp_path, "S1", sha, describer=lambda *a: "x")["code"] == "DESCRIBE_FAILED"


def test_two_concurrent_handoffs_keep_both_openings_keys(tmp_path):
    (tmp_path / "story_bible.json").write_text(json.dumps(BIBLE), encoding="utf-8")
    shots = []
    for i, sid in enumerate(("S1", "S2")):
        path = tmp_path / f"KF_{sid}.png"
        Image.new("RGB", (32, 18), (10 + 100 * i, 20, 30)).save(path)
        shots.append({"shot_id": sid, "characters_present": ["ANDRE"], "first_frame_path": str(path),
                      "compiled_prompt": SHAPES["anchor"]})
    m = {"shots": copy.deepcopy(shots)}
    sd.apply(tmp_path, BIBLE, m)
    _write_manifest(tmp_path, m["shots"])
    barrier = threading.Barrier(2)
    results = {}

    def go(sid, text):
        barrier.wait()
        results[sid] = sd.handoff_apply(tmp_path, sid, sd._sha256(tmp_path / f"KF_{sid}.png"), text)

    ts = [threading.Thread(target=go, args=(sid, TEXT[n])) for sid, n in (("S1", 1), ("S2", 2))]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert all(r["code"] in ("BOUND", "LOCK_BUSY") for r in results.values()), results
    for sid, n in (("S1", 1), ("S2", 2)):   # a busy lock is retried by the caller
        if results[sid]["code"] == "LOCK_BUSY":
            assert sd.handoff_apply(tmp_path, sid, sd._sha256(tmp_path / f"KF_{sid}.png"), TEXT[n])["code"] == "BOUND"
    rows = json.loads((tmp_path / sd.OPENINGS_FILE).read_text(encoding="utf-8"))["shots"]
    assert set(rows) == {"S1", "S2"}
    doc = json.loads((tmp_path / "shots_manifest.json").read_text(encoding="utf-8"))
    assert [s["shot_design"]["opening_text"] for s in doc["shots"]] == [TEXT[1], TEXT[2]]


def test_describe_openings_merges_only_under_the_handoff_flag(tmp_path):
    (tmp_path / "story_bible.json").write_text(json.dumps(BIBLE), encoding="utf-8")
    _frame(tmp_path, 1)
    m = {"shots": [_raw(tmp_path, "anchor")]}
    _write_manifest(tmp_path, m["shots"])

    def desc(f, s, n):   # a hand-off lands while the manual describe runs
        rows = {"S7": {"frame": "x", "frame_sha256": "7" * 64, "text": TEXT[2], "source": "model"}}
        (tmp_path / sd.OPENINGS_FILE).write_text(json.dumps({"version": sd.VERSION, "shots": rows}), encoding="utf-8")
        return TEXT[1]

    sd.describe_openings(tmp_path, m, BIBLE, describer=desc, workers=1)
    rows = json.loads((tmp_path / sd.OPENINGS_FILE).read_text(encoding="utf-8"))["shots"]
    assert set(rows) == {"S1", "S7"}
    off = dict(BIBLE, world_rules={sd.FLAG: True})
    (tmp_path / sd.OPENINGS_FILE).unlink()
    sd.describe_openings(tmp_path, m, off, describer=desc, workers=1)
    rows = json.loads((tmp_path / sd.OPENINGS_FILE).read_text(encoding="utf-8"))["shots"]
    assert set(rows) == {"S1"}   # flag OFF: today's snapshot rewrite, unchanged


def _shots(project: Path) -> dict:
    return {s["shot_id"]: s for s in json.loads((project / "shots_manifest.json").read_text(encoding="utf-8"))["shots"]}


def _bind_pin(project: Path, ids, **extra) -> dict:
    """Bind each id to the still on disk (a hand-off), then the pin the autopilot writes at dispatch."""
    from muse_studio.core.design_check import render_fingerprint, resolve_paths

    sha = sd._sha256(project / "KF_S1.png")
    for sid in ids:
        assert sd.handoff_apply(project, sid, sha, TEXT[1])["code"] == "BOUND"
    live = _shots(project)
    return {sid: {"base_sha256": sha, "render_fingerprint": render_fingerprint(resolve_paths(project, live[sid]), False),
                  **extra} for sid in ids}


def test_pin_check_names_only_moved_shots(tmp_path):
    (tmp_path / "story_bible.json").write_text(json.dumps(BIBLE), encoding="utf-8")
    _frame(tmp_path, 1)
    s1 = _compile(tmp_path, _raw(tmp_path, "anchor"), False)
    s2 = dict(copy.deepcopy(s1), shot_id="S2")
    _write_manifest(tmp_path, [s1, s2])
    pin = _bind_pin(tmp_path, ["S1", "S2"])
    assert sd.handoff_pin_check(tmp_path, ["S1", "S2"], pin) == []
    _frame(tmp_path, 2)      # the still both shots point at was replaced after dispatch
    bad = sd.handoff_pin_check(tmp_path, ["S1", "S2"], pin)
    assert [b.split(":")[0] for b in bad] == ["S1", "S2"] and all(sd.PIN_STALE in b for b in bad)
    # r2 H4: an id without a pin entry is refused (fail closed), never waved through
    assert [b.split(":")[0] for b in sd.handoff_pin_check(tmp_path, ["S3"], pin)] == ["S3"]


def test_pin_check_fails_closed_on_an_empty_or_unbound_pin(tmp_path):
    # r2 H1/H4: `{}`, a pin without the base still sha, or a planned (unbound) opening are all stale
    (tmp_path / "story_bible.json").write_text(json.dumps(BIBLE), encoding="utf-8")
    _frame(tmp_path, 1)
    _write_manifest(tmp_path, [_compile(tmp_path, _raw(tmp_path, "anchor"), False)])
    from muse_studio.core.design_check import render_fingerprint, resolve_paths

    fp = render_fingerprint(resolve_paths(tmp_path, _shot(tmp_path)), False)
    sha = sd._sha256(tmp_path / "KF_S1.png")
    assert "no entry" in sd.handoff_pin_check(tmp_path, ["S1"], {})[0]
    assert "no entry" in sd.handoff_pin_check(tmp_path, ["S1"], {"S1": {"render_fingerprint": fp}})[0]
    planned = sd.handoff_pin_check(tmp_path, ["S1"], {"S1": {"base_sha256": sha, "render_fingerprint": fp}})
    assert len(planned) == 1 and "no model opening" in planned[0]   # only planned: no hand-off bound it
    pin = _bind_pin(tmp_path, ["S1"])
    assert sd.handoff_pin_check(tmp_path, ["S1"], pin) == []
    other = {"S1": dict(pin["S1"], base_sha256="0" * 64)}     # the pin names a still other than the live one
    assert "promoted still changed" in sd.handoff_pin_check(tmp_path, ["S1"], other)[0]


def test_spec_digests_refuse_a_slot_built_from_a_moved_design():
    # r2 H2: the spec re-reads the manifest after the pin check; its slot digests must be the pinned fingerprints
    pin = {"S1": {"base_sha256": "a" * 64, "render_fingerprint": "fp1"}}
    assert sd.handoff_spec_digests(pin, {"slots": [{"shot_id": "S1", "input_digest": "fp1"}]}) == []
    bad = sd.handoff_spec_digests(pin, {"slots": [{"shot_id": "S1", "input_digest": "fp2"}]})
    assert len(bad) == 1 and bad[0].startswith("S1:") and sd.PIN_STALE in bad[0]
    assert sd.handoff_spec_digests(pin, {"slots": [{"shot_id": "S9", "input_digest": "x"}]})[0].startswith("S9:")


def test_pin_check_refuses_a_replaced_parent_take(tmp_path, monkeypatch):
    (tmp_path / "story_bible.json").write_text(json.dumps(BIBLE), encoding="utf-8")
    _frame(tmp_path, 1)
    s1 = _compile(tmp_path, _raw(tmp_path, "anchor"), False)
    s1["chain"] = {"decision": "CHAIN", "prev_shot_id": "S0", "applied": None}
    _write_manifest(tmp_path, [s1])
    clip = tmp_path / "S0.mp4"
    clip.write_bytes(b"take one")
    pin = _bind_pin(tmp_path, ["S1"], chain_clip_sha256=sd._sha256(clip))
    monkeypatch.setattr(tc, "_accepted", lambda project, shots: {"S0": str(clip)})
    assert sd.handoff_pin_check(tmp_path, ["S1"], pin) == []
    clip.write_bytes(b"take two")     # the parent take was replaced between eligibility and dispatch
    bad = sd.handoff_pin_check(tmp_path, ["S1"], pin)
    assert len(bad) == 1 and "predecessor take" in bad[0]


def _first_frame_chained(project: Path, shape: str) -> dict:
    """S1 compiled, then a first-frame chain from S0's take applied (image 1 = the chain frame)."""
    shot = _compile(project, _raw(project, shape), False)
    ref = project / "chain_S1.png"
    Image.new("RGB", (32, 18), (90, 90, 90)).save(ref)
    blk = tc._apply_first_frame(shot, str(ref), 4.95, "c" * 64, "raw_last", sd._sha256(ref), None, "neutral")
    shot["chain"] = {"decision": "CHAIN", "prev_shot_id": "S0", "applied": blk}
    return shot


def test_pin_check_refuses_a_chain_frame_off_the_predecessor_window(tmp_path, monkeypatch):
    # r2 H3: a first-frame chain is re-validated against the predecessor's used window (frame time, trims)
    (tmp_path / "story_bible.json").write_text(json.dumps(BIBLE), encoding="utf-8")
    _frame(tmp_path, 1)
    s1 = _first_frame_chained(tmp_path, "anchor")
    _write_manifest(tmp_path, [s1])
    clip = tmp_path / "S0.mp4"
    clip.write_bytes(b"take one")
    from muse_studio.core.design_check import render_fingerprint, resolve_paths

    sha = sd._sha256(tmp_path / "KF_S1.png")
    doc = json.loads((tmp_path / "shots_manifest.json").read_text(encoding="utf-8"))
    doc["shots"][0]["shot_design"] = dict(doc["shots"][0]["shot_design"], frame_sha256=sha, opening_source="model")
    (tmp_path / "shots_manifest.json").write_text(json.dumps(doc), encoding="utf-8")
    (tmp_path / sd.OPENINGS_FILE).write_text(json.dumps({"version": sd.VERSION, "shots": {
        "S1": {"frame": "KF_S1.png", "frame_sha256": sha, "text": TEXT[1], "source": "model"}}}), encoding="utf-8")
    pin = {"S1": {"base_sha256": sha, "render_fingerprint": render_fingerprint(resolve_paths(tmp_path, _shot(tmp_path)),
                                                                               False)}}
    seen = []
    monkeypatch.setattr(tc, "_accepted", lambda project, shots: {"S0": str(clip)})
    monkeypatch.setattr(tc, "_replay_valid", lambda *a, **k: seen.append(a) or True)
    assert sd.handoff_pin_check(tmp_path, ["S1"], pin) == []
    assert len(seen[0]) == 5   # (project, applied, prev_clip, prev_shot, qc_entry): the window is part of the check
    monkeypatch.setattr(tc, "_replay_valid", lambda *a, **k: False)   # the predecessor's trim / frame time moved
    bad = sd.handoff_pin_check(tmp_path, ["S1"], pin)
    assert len(bad) == 1 and "used window" in bad[0]


def test_handoff_refuses_two_opening_clauses(tmp_path):
    # r2 M6: anchorless prompt + first-frame chain: the inserted opening would sit beside the chain's -> refused
    (tmp_path / "story_bible.json").write_text(json.dumps(BIBLE), encoding="utf-8")
    _frame(tmp_path, 1)
    _write_manifest(tmp_path, [_first_frame_chained(tmp_path, "anchorless")])
    before = (tmp_path / "shots_manifest.json").read_bytes()
    out = sd.handoff_apply(tmp_path, "S1", sd._sha256(tmp_path / "KF_S1.png"), TEXT[1])
    assert out["code"] == "PATCH_REFUSED" and "two opening-state" in out["reason"]
    assert (tmp_path / "shots_manifest.json").read_bytes() == before


def test_describe_openings_uses_the_base_still_of_a_chained_shot(tmp_path):
    # r2 M7: under the flag the opening is written from the shot's own still, never the chain frame
    (tmp_path / "story_bible.json").write_text(json.dumps(BIBLE), encoding="utf-8")
    _frame(tmp_path, 1)
    m = {"shots": [_first_frame_chained(tmp_path, "anchor")]}
    _write_manifest(tmp_path, m["shots"])
    seen = []
    sd.describe_openings(tmp_path, m, BIBLE, describer=lambda f, s, n: seen.append(Path(f).name) or TEXT[1],
                         workers=1)
    assert seen == ["KF_S1.png"]
    row = json.loads((tmp_path / sd.OPENINGS_FILE).read_text(encoding="utf-8"))["shots"]["S1"]
    assert row["frame_sha256"] == sd._sha256(tmp_path / "KF_S1.png")


def test_unreadable_openings_file_is_never_overwritten(tmp_path):
    # r2 M8: a torn / locked openings file is a transient refusal, never a rewrite that drops other shots' keys
    (tmp_path / "story_bible.json").write_text(json.dumps(BIBLE), encoding="utf-8")
    _frame(tmp_path, 1)
    m = {"shots": [_compile(tmp_path, _raw(tmp_path, "anchor"), False)]}
    _write_manifest(tmp_path, m["shots"])
    torn = '{"version": 1, "shots": {"S7": {"text": "kept'
    (tmp_path / sd.OPENINGS_FILE).write_text(torn, encoding="utf-8")
    out = sd.handoff_apply(tmp_path, "S1", sd._sha256(tmp_path / "KF_S1.png"), TEXT[1])
    assert out["code"] == "OPENINGS_UNREADABLE" and not out["ok"]
    sd.describe_openings(tmp_path, m, BIBLE, describer=lambda f, s, n: TEXT[1], workers=1)
    assert (tmp_path / sd.OPENINGS_FILE).read_text(encoding="utf-8") == torn


def test_held_shot_without_a_bound_opening_is_not_eligible(tmp_path, monkeypatch):
    # r2 M9: a take of this design exists but its opening was only planned -> HELD_UNBOUND (never sent as HELD)
    (tmp_path / "story_bible.json").write_text(json.dumps(BIBLE), encoding="utf-8")
    _frame(tmp_path, 1)
    _write_manifest(tmp_path, [_compile(tmp_path, _raw(tmp_path, "anchor"), False)])
    sha = sd._sha256(tmp_path / "KF_S1.png")
    monkeypatch.setattr(tc, "_accepted", lambda project, shots: {"S1": str(tmp_path / "S1.mp4")})
    out = sd.handoff_apply(tmp_path, "S1", sha, TEXT[1])
    assert (out["ok"], out["code"]) == (False, "HELD_UNBOUND")
    monkeypatch.setattr(tc, "_accepted", lambda project, shots: {})
    assert sd.handoff_apply(tmp_path, "S1", sha, TEXT[1])["code"] == "BOUND"
    monkeypatch.setattr(tc, "_accepted", lambda project, shots: {"S1": str(tmp_path / "S1.mp4")})
    assert sd.handoff_apply(tmp_path, "S1", sha, TEXT[1])["code"] == "HELD"   # bound to this still: held as is


def test_lane_design_spec_ignores_the_pin_when_the_flag_is_off(tmp_path, capsys):
    # r2 M11: a wave persisted while the flag was on keeps today's flag-off spec once the flag is off
    from muse_studio import cli

    (tmp_path / "story_bible.json").write_text(json.dumps({"world_rules": {sd.FLAG: True}, "characters":
                                                           BIBLE["characters"]}), encoding="utf-8")
    _frame(tmp_path, 1)
    _write_manifest(tmp_path, [_compile(tmp_path, _raw(tmp_path, "anchor"), False)])
    pin = tmp_path / "pin.json"
    pin.write_text(json.dumps({"S1": {"render_fingerprint": "not-the-live-one"}}), encoding="utf-8")
    base = ["lane-design", str(tmp_path), "spec", "--kind", "video", "--ids", "S1", "--film-root", str(tmp_path),
            "--wave-id", "w1", "--account-id", "acc", "--lease-key", "k", "--epoch", "1", "--muse-tag", "t"]
    cli.main(base)
    plain = json.loads(capsys.readouterr().out)
    cli.main(base + ["--handoff-pin", str(pin)])
    pinned = json.loads(capsys.readouterr().out)
    assert plain.get("ok") and pinned.get("ok") and pinned.get("spec") == plain.get("spec")


def test_lane_design_spec_refuses_a_design_that_moved_after_the_pin_check(tmp_path, capsys, monkeypatch):
    # r2 H2: the pin check passed, but the spec read a different design (a hand-off landed between the two reads)
    from muse_studio import cli

    (tmp_path / "story_bible.json").write_text(json.dumps(BIBLE), encoding="utf-8")
    _frame(tmp_path, 1)
    _write_manifest(tmp_path, [_compile(tmp_path, _raw(tmp_path, "anchor"), False)])
    good = _bind_pin(tmp_path, ["S1"])
    pin = tmp_path / "pin.json"
    argv = ["lane-design", str(tmp_path), "spec", "--kind", "video", "--ids", "S1", "--film-root", str(tmp_path),
            "--wave-id", "w1", "--account-id", "acc", "--lease-key", "k", "--epoch", "1", "--muse-tag", "t",
            "--handoff-pin", str(pin)]
    pin.write_text(json.dumps(good), encoding="utf-8")
    cli.main(argv)
    assert json.loads(capsys.readouterr().out).get("ok")
    pin.write_text(json.dumps({"S1": dict(good["S1"], render_fingerprint="checked-earlier")}), encoding="utf-8")
    monkeypatch.setattr(sd, "handoff_pin_check", lambda project, ids, pin: [])   # the first read saw that design
    rc = cli.main(argv)
    out = json.loads(capsys.readouterr().out)
    assert rc != 0 and out["code"] == "HANDOFF_PIN_STALE" and "while the spec was built" in out["reason"]


def test_main_cli_flag_off_is_refused(tmp_path, capsys):
    (tmp_path / "story_bible.json").write_text(json.dumps({"world_rules": {sd.FLAG: True}}), encoding="utf-8")
    _frame(tmp_path, 1)
    _write_manifest(tmp_path, [_raw(tmp_path, "anchor")])
    rc = sd.main(["handoff-apply", str(tmp_path), "--shot-id", "S1", "--expect-sha", "0" * 64, "--json"])
    assert rc == 2 and "FLAG_OFF" in capsys.readouterr().out


def _compile_dir(tmp_path: Path, flags) -> Path:
    folder = tmp_path / "film"
    folder.mkdir()
    bible = {"world_rules": flags, "characters": [{"id": "A", "name": "Asha", "look_verbatim": "orange jacket",
                                                   "anchor_image": "a.png"}],
             "locations": [{"id": "OFFICE", "look_verbatim": "A small room with a walnut desk."}]}
    beats = [{"beat_id": f"B{i}", "chapter_id": "CH01", "scene_id": "SC1", "location_id": "OFFICE",
              "location": "OFFICE", "action_summary": f"Asha does thing {i}.", "characters_present": ["A"],
              "framing": "Wide Shot"} for i in (1, 2)]
    (folder / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    (folder / "beats.json").write_text(json.dumps(beats), encoding="utf-8")
    return folder


@pytest.mark.parametrize("handoff", [False, True])
def test_compile_refuses_to_overwrite_a_handoff_written_while_it_ran(tmp_path, monkeypatch, handoff):
    from muse_studio.core.screenplay_compiler import ScreenplayCompiler

    flags = {sd.FLAG: True, sd.HANDOFF_FLAG: True} if handoff else {sd.FLAG: True}
    folder = _compile_dir(tmp_path, flags)
    ScreenplayCompiler.compile_project_dir(folder)          # a manifest exists
    real = sd.apply

    def racing_apply(project_dir, bible, manifest, merge=None):
        out = real(project_dir, bible, manifest, merge)
        path = Path(project_dir) / "shots_manifest.json"     # a hand-off patches the manifest meanwhile
        doc = json.loads(path.read_text(encoding="utf-8"))
        doc["shots"][0]["shot_design"]["opening_text"] = "written by a hand-off"
        path.write_text(json.dumps(doc, indent=2), encoding="utf-8")
        return out

    monkeypatch.setattr(sd, "apply", racing_apply)
    if handoff:
        with pytest.raises(RuntimeError, match="MANIFEST_CHANGED"):
            ScreenplayCompiler.compile_project_dir(folder)
        doc = json.loads((folder / "shots_manifest.json").read_text(encoding="utf-8"))
        assert doc["shots"][0]["shot_design"]["opening_text"] == "written by a hand-off"
    else:   # flag OFF: unchanged behaviour, the compile writes its manifest
        ScreenplayCompiler.compile_project_dir(folder)
        doc = json.loads((folder / "shots_manifest.json").read_text(encoding="utf-8"))
        assert "opening_text" not in doc["shots"][0]["shot_design"]


def test_lane_design_spec_refuses_a_stale_pin_by_name(tmp_path, capsys):
    from muse_studio import cli

    (tmp_path / "story_bible.json").write_text(json.dumps(BIBLE), encoding="utf-8")
    _frame(tmp_path, 1)
    _write_manifest(tmp_path, [_compile(tmp_path, _raw(tmp_path, "anchor"), False)])
    pin = tmp_path / "pin.json"
    pin.write_text(json.dumps({"S1": {"render_fingerprint": "not-the-live-one"}}), encoding="utf-8")
    argv = ["lane-design", str(tmp_path), "spec", "--kind", "video", "--ids", "S1", "--film-root", str(tmp_path),
            "--wave-id", "w1", "--account-id", "acc", "--lease-key", "k", "--epoch", "1", "--muse-tag", "t",
            "--handoff-pin", str(pin)]
    rc = cli.main(argv)
    out = json.loads(capsys.readouterr().out)
    assert rc != 0 and out["code"] == "HANDOFF_PIN_STALE" and out["reason"].startswith("S1:")
    pin.write_text("[1]", encoding="utf-8")
    cli.main(argv)
    out = json.loads(capsys.readouterr().out)
    assert out["code"] == "USAGE" and "--handoff-pin" in out["reason"]
