"""WP R1 (RULE_SCOPE_AUDIT section 5): the readable insert route, ``world_rules.readable_insert_v1`` (default OFF).

A letter or sign the story needs read is planned as a full-frame insert on its host shot, drawn once as a PNG, cut in by
the assembler and counted by ``story_fact_audit`` only through the master lock's ``insert_log``. Offline: tmp_path,
fake model callables, synthetic clips, a fake Codex runner; no provider, no Muse send, no Codex call.
"""
import copy
import hashlib
import importlib.util
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from muse_studio import cli
from muse_studio.core import preprod as pp
from muse_studio.core import preprod_director as pd
from muse_studio.core import preprod_review as rv
from muse_studio.core import story_fact_audit as sfa
from muse_studio.core.master_assembler import MasterAssembler
from muse_studio.tests.test_preprod_fast import _bible, _good_beats, _write
from muse_studio.tests.test_wp_mf_preprod_carry import FACT_LINE, FACT_SRT, _load, _shots_of
from studio_face import readable_insert as ri

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
INSERT_TEXT = "$24,800 in 30 days or public auction"          # the farmer letter; 36 chars -> read 2.0 s
LONG_TEXT = "The bank gave Andre 30 days to pay $24,800, or the farm would go to public auction."  # 85 chars -> read 4.7 s
TOOL = Path(__file__).resolve().parents[3] / "tools" / "readable_insert.py"


def _tool():
    spec = importlib.util.spec_from_file_location("readable_insert_tool", TOOL)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ------------------------------------------------------------------------------------------------ fixtures
def _build(tmp_path, insert_flag=True):
    """The farmer film (FACT_SRT) through preprod; the flag rides in a flags-only seed bible like any world_rules flag."""
    P = tmp_path / "proj"
    pp.prepare(P, _write(tmp_path, FACT_SRT))
    # a flags-only seed bible in BOTH cases, so ON and OFF differ only by the flag value
    (P / "story_bible.json").write_text(json.dumps({"world_rules": {ri.FLAG: bool(insert_flag)}}), encoding="utf-8")
    segs = _load(P, "preprod/segments.json")
    man = _load(P, "preprod/manifest.json")
    chunks = {c["chunk_id"]: c for c in man["chunks"]}
    build = _good_beats(segs)

    def call(prompt):
        if "story bible for" in prompt:
            return json.dumps(_bible())
        m = re.search(r"beats for (chunk_\d+)", prompt)
        return json.dumps({"chunk_id": m.group(1), "beats": build(chunks[m.group(1)])})

    assert not pp.run_with_callable(P, call, max_workers=2)["errors"]
    code, rep = pp.finish(P, flag_overrides={pd.FLAG: True})
    assert code == 0, rep.get("error") or rep.get("validation")
    return P


def _fact_beat(P):
    return next(b for b in _load(P, "beats.json") if "30 days" in json.dumps(b) or
                any(s["text"] == FACT_LINE for s in _load(P, "preprod/segments.json")
                    if s["id"] in (b.get("narration") or [])))


def _patch(P, rnd, ops):
    pd.director_answer(P, rnd).write_text(json.dumps({"round": rnd, "ops": ops}), encoding="utf-8")
    code, rep = pp.finish(P)
    assert code == 0, rep.get("error")


def _hard(P):
    return [r for r in rv.story_fact_findings(P, blocking=True) if r["severity"] == "HARD"]


def _page(path: Path, text: str) -> Path:
    img = Image.new("RGB", (1920, 1080), (245, 240, 225))      # a bright page
    ImageDraw.Draw(img).text((120, 480), text, fill=(20, 20, 20))
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path)
    return path


def _clip(path: Path, rgb_hex="102060", secs=6) -> Path:               # a dark blue host clip
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", f"color=c=0x{rgb_hex}:s=320x180:r=24:d={secs}",
                    "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={secs}",
                    "-pix_fmt", "yuv420p", "-c:v", "libx264", "-c:a", "aac", "-shortest", str(path)], check=True)
    return path


def _approve(project: Path, sid: str, text: str):
    png = ri.asset_path(project, sid)
    ri.save_record(project, sid, {"text": text, "sha256": ri.sha256_file(png), "text_verified": True,
                                  "reviewer": "test"})


def _assemble(project: Path, bible: dict, insert=None, name="m", host_secs=6, project_dir=True):
    """One synthetic host shot through the real assembler; the master lands in <project>/MASTER_OUTPUT."""
    shot = {"shot_id": "S008", "chapter_id": "CH01", "location": "LOC_A", "lighting_mood": "flat overcast morning",
            "audio_mode": "SILENT_ACTION"}
    if insert is not None:
        shot[ri.FIELD] = insert
    clip = _clip(project / "_src" / f"{name}.mp4", secs=host_secs)
    out = project / "MASTER_OUTPUT" / f"{name}.mp4"
    res = MasterAssembler.assemble_project(
        shots_manifest={"shots": [shot]}, clip_paths_by_shot={"S008": clip}, output_mp4=out, story_bible=bible,
        enable_film_grain=False, export_stems=False, **({"project_dir": project} if project_dir else {}))
    return out, res


def _mean_rgb(mp4: Path, t: float):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t}", "-i", str(mp4), "-frames:v", "1", "-vf",
                          "scale=1:1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True, check=True).stdout
    return tuple(raw[:3])


def _norm_clip(out: Path) -> Path:
    return next((out.parent / f"_build_{out.stem}" / "normalized_clips").glob("norm_*.mp4"))


def _sha(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


BIBLE_ON = {"film_title": "Farm", "world_rules": {ri.FLAG: True}}
BIBLE_OFF = {"film_title": "Farm", "world_rules": {}}


# ------------------------------------------------------------------------------------------------ the pure module
def test_flag_is_json_true_only_and_window_rules():
    assert ri.enabled(BIBLE_ON) and not ri.enabled(BIBLE_OFF) and not ri.enabled({})
    assert not ri.enabled({"world_rules": {ri.FLAG: "true"}}) and not ri.enabled({"world_rules": {ri.FLAG: 1}})
    sp = ri.normalise({"text": "  $24,800\n in 30 days "})
    assert sp == {"text": "$24,800 in 30 days", "hold_s": 3.0, "at_s": 0.4}
    for bad in ({"text": ""}, {"text": "x" * (ri.TEXT_MAX + 1)}, {"text": "a", "hold_s": 99}, {"text": "a", "extra": 1},
                {"text": "a", "hold_s": True}, "a letter", None):
        with pytest.raises(ValueError):
            ri.normalise(bad)
    # an invalid value never plans anything
    assert ri.spec({ri.FIELD: {"text": ""}}) is None and ri.spec({}) is None
    # the planned window must be long enough to read the page
    host = {ri.FIELD: {"text": INSERT_TEXT}}
    assert ri.planned_text(host, 3.5) == INSERT_TEXT          # 3.35 - 0.4 = 2.95 s >= 2.0 s
    assert ri.planned_text(host, 2.0) is None                 # 1.45 s < 2.0 s
    assert ri.planned_text({ri.FIELD: {"text": LONG_TEXT}}, 3.5) is None     # 4.7 s needed
    assert ri.planned_text({ri.FIELD: {"text": LONG_TEXT}}, 6.0) == LONG_TEXT
    assert ri.planned_text(host, None) is None and ri.planned_text(host, True) is None


def test_insert_prompt_has_no_t8_no_text_suffix():
    """T8 by construction: the insert prompt is built outside the keyframe composer, so no "no text" line reaches it."""
    prompt = ri.insert_prompt(INSERT_TEXT)
    assert INSERT_TEXT in prompt and "no text" not in prompt.lower() and "strictly no" not in prompt.lower()
    from muse_studio.core import keyframe_composer as kc
    src = Path(kc.__file__).read_text(encoding="utf-8")
    assert "readable_insert" not in src          # the KF builder knows nothing of the insert route


# ------------------------------------------------------------------------------------------------ preprod plan_only
def test_planned_insert_clears_the_plan_only_fact_and_changes_no_prompt(tmp_path):
    P = _build(tmp_path)
    beat = _fact_beat(P)
    host = _shots_of(P, beat["beat_id"])[0]
    assert host["audio_mode"] == "SILENT_ACTION" and _hard(P)          # the letter case: a silent shot, fact uncarried
    before = {s["shot_id"]: s["compiled_prompt"] for s in _load(P, "shots_manifest.json")["shots"]}

    _patch(P, 1, [{"op": "set", "beat_id": beat["beat_id"], "fields": {ri.FIELD: {"text": INSERT_TEXT}}}])
    host = _shots_of(P, beat["beat_id"])[0]
    assert host[ri.FIELD] == {"text": INSERT_TEXT, "hold_s": 3.0, "at_s": 0.4}
    assert not _hard(P)                                                # carried by the planned insert
    shots = _load(P, "shots_manifest.json")["shots"]
    assert {s["shot_id"]: s["compiled_prompt"] for s in shots} == before   # the video prompt never changes (T1-T10)
    assert all(INSERT_TEXT not in json.dumps({k: v for k, v in s.items() if k != ri.FIELD}) for s in shots)
    rep = sfa.audit_project(P, plan_only=True)
    row = next(f for f in rep["facts"] if f["shot_id"] == host["shot_id"] and f["kind"] == "MONEY")
    assert row["status"] == "CARRIED" and {c["field"] for c in row["carriers"]} == {ri.FIELD}


def test_a_page_too_long_for_its_host_is_not_credited(tmp_path):
    P = _build(tmp_path)
    beat = _fact_beat(P)
    _patch(P, 1, [{"op": "set", "beat_id": beat["beat_id"], "fields": {ri.FIELD: {"text": LONG_TEXT}}}])
    assert _hard(P)         # 4.7 s to read, the 3.5 s host leaves 2.95 s: still MISSING_CARRIER


def test_insert_text_is_held_to_the_source_facts(tmp_path):
    P = _build(tmp_path)
    beats, bible, segs = _load(P, "beats.json"), _load(P, "story_bible.json"), _load(P, "preprod/segments.json")
    bid = _fact_beat(P)["beat_id"]
    _, _, _, errs = pd.apply_ops(bible, beats, [
        {"op": "set", "beat_id": bid, "fields": {ri.FIELD: {"text": "$99,000 due in 7 days"}}}], segs)
    assert errs and "insert fact" in errs[0] and "not in the source text" in errs[0]
    _, _, _, errs = pd.apply_ops(bible, beats, [
        {"op": "set", "beat_id": bid, "fields": {ri.FIELD: {"text": INSERT_TEXT, "hold_s": 99}}}], segs)
    assert errs and "hold_s" in errs[0]
    task = pd.write_director_task(P, 9, [], rejected=None) if hasattr(pd, "write_director_task") else None
    assert task is None or "readable_insert" in Path(task).read_text(encoding="utf-8")


def test_flag_off_the_field_is_not_settable_and_compiles_unchanged(tmp_path):
    P = _build(tmp_path, insert_flag=False)
    beat = _fact_beat(P)
    beats, bible, segs = _load(P, "beats.json"), _load(P, "story_bible.json"), _load(P, "preprod/segments.json")
    assert ri.FIELD not in pd.patch_fields(bible)
    _, _, _, errs = pd.apply_ops(bible, beats, [
        {"op": "set", "beat_id": beat["beat_id"], "fields": {ri.FIELD: {"text": INSERT_TEXT}}}], segs)
    assert errs and "not allowed" in errs[0]
    # flag ON without an insert compiles byte-identically to flag OFF (beats and shots)
    (tmp_path / "on").mkdir()
    P_on = _build(tmp_path / "on")
    for name in ("beats.json", "shots_manifest.json"):
        a, b = _load(P, name), _load(P_on, name)
        assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True), name


# ------------------------------------------------------------------------------------------------ the assembler
@needs_ffmpeg
def test_assembler_overlays_the_insert_and_the_lock_carries_it(tmp_path):
    proj = tmp_path / "proj"
    _page(ri.asset_path(proj, "S008"), INSERT_TEXT)
    _approve(proj, "S008", INSERT_TEXT)
    out, res = _assemble(proj, BIBLE_ON, {"text": INSERT_TEXT})
    lock = json.loads((out.parent / "master_lock.json").read_text(encoding="utf-8"))
    assert [(e["shot_id"], e["text"]) for e in lock["insert_log"]] == [("S008", INSERT_TEXT)]
    e = lock["insert_log"][0]
    assert e["asset_sha256"] == ri.sha256_file(ri.asset_path(proj, "S008")) and e["t1_s"] - e["t0_s"] >= 2.0
    assert lock["super_log"] == []                      # the card carrier kind is untouched
    norm = _norm_clip(out)
    host, page = _mean_rgb(norm, 0.1), _mean_rgb(norm, 2.0)
    assert page[0] > 150 and host[0] < 90               # the bright page covers the dark blue host mid-window
    assert _mean_rgb(norm, 5.9)[0] < 90                 # and is gone before the last frame
    # the insert is not a subtitle: the delivered SRT is identical to one made without it
    out2, _ = _assemble(proj, BIBLE_ON, None, name="m2")
    assert (out.parent / "m.srt").read_bytes() == (out2.parent / "m2.srt").read_bytes()
    assert INSERT_TEXT not in (out.parent / "m.srt").read_text(encoding="utf-8")
    assert "insert_log" not in json.loads((out2.parent / "master_lock.json").read_text(encoding="utf-8"))


@needs_ffmpeg
def test_unreviewed_missing_or_replaced_asset_is_not_overlaid(tmp_path):
    proj = tmp_path / "proj"
    out, _ = _assemble(proj, BIBLE_ON, {"text": INSERT_TEXT}, name="none")          # no drawn page at all
    assert "insert_log" not in json.loads((out.parent / "master_lock.json").read_text(encoding="utf-8"))
    _page(ri.asset_path(proj, "S008"), INSERT_TEXT)                                  # drawn, not reviewed
    ri.save_record(proj, "S008", {"text": INSERT_TEXT, "sha256": ri.sha256_file(ri.asset_path(proj, "S008")),
                                  "text_verified": False})
    out, _ = _assemble(proj, BIBLE_ON, {"text": INSERT_TEXT}, name="unrev")
    assert "insert_log" not in json.loads((out.parent / "master_lock.json").read_text(encoding="utf-8"))
    _approve(proj, "S008", INSERT_TEXT)
    _page(ri.asset_path(proj, "S008"), "$99,000 due in 7 days")                      # replaced after the review
    assert ri.verified_asset(proj, "S008", ri.normalise({"text": INSERT_TEXT})) is None
    _page(ri.asset_path(proj, "S008"), INSERT_TEXT)
    _approve(proj, "S008", "something else")                                         # reviewed text != planned text
    assert ri.verified_asset(proj, "S008", ri.normalise({"text": INSERT_TEXT})) is None


@needs_ffmpeg
def test_flag_off_assemble_is_byte_identical_and_ignores_the_insert(tmp_path):
    proj = tmp_path / "proj"
    _page(ri.asset_path(proj, "S008"), INSERT_TEXT)
    _approve(proj, "S008", INSERT_TEXT)
    out_a, _ = _assemble(proj, BIBLE_OFF, {"text": INSERT_TEXT}, name="a")           # field + asset present, flag OFF
    out_b, _ = _assemble(proj, BIBLE_OFF, None, name="b")                            # no field at all
    assert _sha(_norm_clip(out_a)) == _sha(_norm_clip(out_b))                        # the master's video is the same bytes
    for out in (out_a, out_b):
        assert "insert_log" not in json.loads((out.parent / "master_lock.json").read_text(encoding="utf-8"))
    # flag ON but no insert on the shot: still the same normalised clip (films with no insert keep their sha)
    out_c, _ = _assemble(proj, BIBLE_ON, None, name="c")
    assert _sha(_norm_clip(out_c)) == _sha(_norm_clip(out_b))
    assert (out_a.parent / "a.srt").read_bytes() == (out_b.parent / "b.srt").read_bytes()


# ------------------------------------------------------------------------------------------------ plan -> assemble -> audit
@needs_ffmpeg
def test_farmer_letter_flows_plan_only_to_assemble_to_story_fact_audit(tmp_path):
    P = _build(tmp_path)
    beat = _fact_beat(P)
    sid = _shots_of(P, beat["beat_id"])[0]["shot_id"]
    assert _hard(P)
    _patch(P, 1, [{"op": "set", "beat_id": beat["beat_id"], "fields": {ri.FIELD: {"text": INSERT_TEXT}}}])
    assert not _hard(P)                                                                  # 1. plan_only accepts it
    bible = _load(P, "story_bible.json")
    assert ri.enabled(bible)
    host = _shots_of(P, beat["beat_id"])[0]
    dur = float(host["target_trim_duration_s"])

    def master(name, approve):
        shot = {**host, "shot_id": sid}
        clip = _clip(P / "_src" / f"{name}.mp4", secs=int(dur) + 2)
        if approve:
            _page(ri.asset_path(P, sid), INSERT_TEXT)
            _approve(P, sid, INSERT_TEXT)
        out = P / "MASTER_OUTPUT" / f"{name}.mp4"
        MasterAssembler.assemble_project(
            shots_manifest={"shots": [shot]}, clip_paths_by_shot={sid: clip}, output_mp4=out, story_bible=bible,
            enable_film_grain=False, export_stems=False, project_dir=P)
        return out

    def row(out):
        rep = sfa.audit_project(P, master_path=out)
        return rep, next(f for f in rep["facts"] if f["shot_id"] == sid and f["kind"] == "MONEY")

    # 2a. a kept master WITHOUT the insert (page never drawn/reviewed): the manifest field alone credits nothing
    bare = master("bare", approve=False)
    rep, fact = row(bare)
    assert fact["status"] == "MISSING_CARRIER" and not rep.get("lock_error")
    # 2b. a kept master WITH it: CARRIED by the insert, and the master gate reads it as shown long enough
    out = master("kept", approve=True)
    rep, fact = row(out)
    assert fact["status"] == "CARRIED" and {c["field"] for c in fact["carriers"]} == {ri.FIELD}
    gate = cli._master_story_fact_gate(P, bible, out)
    assert not gate.get("unreadable") and not any(m.get("shot_id") == sid for m in gate["missing"])
    # 3. a lock whose insert is shown for less than the page needs fails the gate (shown 1.0 s, 2.0 s needed)
    lock_p = out.parent / "master_lock.json"
    lock = json.loads(lock_p.read_text(encoding="utf-8"))
    lock["insert_log"][0]["t1_s"] = round(lock["insert_log"][0]["t0_s"] + 1.0, 3)
    lock_p.write_text(json.dumps(lock), encoding="utf-8")
    gate = cli._master_story_fact_gate(P, bible, out)
    assert gate["ok"] is False and gate["unreadable"][0]["shot_id"] == sid and gate["unreadable"][0]["needs_s"] == 2.0
    # 4. flag OFF: the insert carrier is never read, even from a lock that has an insert_log
    off = {**bible, "world_rules": {**bible["world_rules"], ri.FLAG: False}}
    (P / "story_bible.json").write_text(json.dumps(off), encoding="utf-8")
    rep, fact = row(out)
    assert fact["status"] == "MISSING_CARRIER"


def test_a_malformed_insert_log_is_a_lock_error_not_a_credit(tmp_path):
    proj = tmp_path / "p"
    (proj / "MASTER_OUTPUT").mkdir(parents=True)
    mp4 = proj / "MASTER_OUTPUT" / "m.mp4"
    mp4.write_bytes(b"x")
    base = {"schema": 1, "master_mp4": "m.mp4", "master_abs": str(mp4), "sha256": _sha(mp4), "size_bytes": 1,
            "super_log": [],
            "shot_timeline": [{"shot_id": "S1", "duration_s": 5.0}, {"shot_id": "S2", "duration_s": 5.0}]}
    lock_p = proj / "MASTER_OUTPUT" / "master_lock.json"
    for bad in ("nope", 42, [{"shot_id": "S1"}], [{"shot_id": "", "text": "x"}], [7]):
        lock_p.write_text(json.dumps({**base, "insert_log": bad}), encoding="utf-8")
        sink = {}
        cards, err = sfa._resolve_lock_cards(proj, mp4, inserts_out=sink)
        assert cards == {} and err and "insert_log" in err, bad
    good = {"shot_id": "S1", "text": "T", "t0_s": 0.4, "t1_s": 3.4, "clip_dur_s": 5.0, "asset_sha256": "a" * 64}
    lock_p.write_text(json.dumps({**base, "insert_log": [good]}), encoding="utf-8")
    sink = {}
    assert sfa._resolve_lock_cards(proj, mp4, inserts_out=sink)[1] is None and sink == {"S1": good}
    # one bad row rejects the whole log: no partial credit survives a lock error
    for bad_log in ([good, {}], [good, {**good, "shot_id": "S2", "t0_s": 20, "t1_s": 24}],
                    [good, {**good, "shot_id": "S2", "t1_s": float("nan")}], [good, {**good, "shot_id": "S2", "asset_sha256": ""}],
                    [good, {**good, "shot_id": "S2", "t1_s": 5.5}], [good, dict(good)],
                    [good, {**good, "shot_id": "S2", "t1_s": 10 ** 400}], [good, {**good, "shot_id": "S9"}],
                    [good, {**good, "shot_id": "S2", "t0_s": 8.0, "t1_s": 10.0, "clip_dur_s": 10.0}]):  # not delivered
        lock_p.write_text(json.dumps({**base, "insert_log": bad_log}), encoding="utf-8")
        sink = {}
        cards, err = sfa._resolve_lock_cards(proj, mp4, inserts_out=sink)
        assert cards == {} and err and sink == {}, bad_log
    sink = None   # flag OFF: the key is not read at all, the return value is the pre-flag one
    cards, err = sfa._resolve_lock_cards(proj, mp4)
    assert err is None and cards == {}


# ------------------------------------------------------------------------------------------------ the draw / approve tool
def test_tool_draws_then_a_reviewer_approves_and_nothing_calls_codex(tmp_path):
    tool = _tool()
    proj = tmp_path / "proj"
    proj.mkdir()
    shots = [{"shot_id": "S1", ri.FIELD: {"text": INSERT_TEXT}}, {"shot_id": "S2"}]
    (proj / "shots_manifest.json").write_text(json.dumps({"shots": shots}), encoding="utf-8")
    (proj / "story_bible.json").write_text(json.dumps(BIBLE_OFF), encoding="utf-8")
    seen = []

    def runner(argv, stdin_text, timeout_s, cwd):
        seen.append((argv, stdin_text))
        png = _page(Path(cwd) / "drawn.png", INSERT_TEXT)
        Path(argv[argv.index("-o") + 1]).write_text(str(png), encoding="utf-8")
        return 0, "", ""

    # flag OFF: a stale manifest field draws nothing and the commands refuse
    assert tool.draw(proj, exe="codex-fake", runner=runner)["planned"] == [] and not seen
    assert tool.main(["draw", str(proj), "--dry-run"]) == 2
    (proj / "story_bible.json").write_text(json.dumps(BIBLE_ON), encoding="utf-8")
    res = tool.draw(proj, exe="codex-fake", runner=runner)
    assert res["drawn"] == ["S1"] and not res["failed"] and len(seen) == 1
    assert "-i" not in seen[0][0] and INSERT_TEXT in seen[0][1] and "no text" not in seen[0][1].lower()
    prov = ri.load_record(proj, "S1")
    assert prov["text_verified"] is False and prov["sha256"] == ri.sha256_file(ri.asset_path(proj, "S1"))
    assert ri.verified_asset(proj, "S1", ri.normalise({"text": INSERT_TEXT})) is None       # drawn is not yet credited
    assert tool.approve(proj, "S1", "agent:tech-lead", text_seen="$24,800 in 3O days or public auction")
    assert ri.verified_asset(proj, "S1", ri.normalise({"text": INSERT_TEXT})) is None       # a misread page stays out
    assert tool.approve(proj, "S1", "agent:tech-lead")                                      # a transcription is required
    shutil.copyfile(ri.asset_path(proj, "S1"), proj / "keep.png")
    _page(ri.asset_path(proj, "S1"), "another page")                                        # replaced after `draw`
    assert "changed" in tool.approve(proj, "S1", "agent:tech-lead", text_seen=INSERT_TEXT)
    shutil.copyfile(proj / "keep.png", ri.asset_path(proj, "S1"))
    assert tool.approve(proj, "S1", "agent:tech-lead", text_seen=INSERT_TEXT) == ""
    assert ri.verified_asset(proj, "S1", ri.normalise({"text": INSERT_TEXT})) is not None
    assert tool.draw(proj, exe="codex-fake", runner=runner)["planned"] == []                # a drawn page is kept
    # a usage-limit answer stops the run and is reported
    ri.asset_path(proj, "S1").unlink()
    limited = tool.draw(proj, exe="codex-fake", runner=lambda *a: (1, "", "usage limit reached"))
    assert limited["quota_out"] is True and limited["failed"] == {"S1": "RATE_LIMIT"}


# ------------------------------------------------------------------------------------------------ astra r1 findings
def test_director_answer_gate_counts_a_planned_insert_as_a_carrier(tmp_path):
    P = _build(tmp_path)
    beat = _fact_beat(P)
    beats, bible, segs = _load(P, "beats.json"), _load(P, "story_bible.json"), _load(P, "preprod/segments.json")
    nb, nbeats, _, errs = pd.apply_ops(bible, beats, [
        {"op": "set", "beat_id": beat["beat_id"], "fields": {ri.FIELD: {"text": INSERT_TEXT}}}], segs)
    assert not errs
    assert pd.carrier_gate(beats, nbeats, nb, [beat["beat_id"]]) == []
    nb_off = {**nb, "world_rules": {**nb["world_rules"], ri.FLAG: False}}       # flag OFF: the field counts for nothing
    assert pd.carrier_gate(beats, nbeats, nb_off, [beat["beat_id"]])


def test_merge_and_split_keep_one_page_on_the_head(tmp_path):
    P = _build(tmp_path)
    beats, bible = _load(P, "beats.json"), _load(P, "story_bible.json")
    page = {"text": INSERT_TEXT, "hold_s": 3.0, "at_s": 0.4}

    def merged_head(page_on):
        for i in range(len(beats) - 1):
            work = copy.deepcopy(beats)
            work[page_on + i][ri.FIELD] = dict(page)
            try:
                pd._op_merge(work, {"beat_ids": [beats[i]["beat_id"], beats[i + 1]["beat_id"]]}, bible)
            except pd.PatchError:
                continue
            return next(b for b in work if b.get("merge_of") or b["beat_id"] not in {x["beat_id"] for x in beats})
        raise AssertionError("no adjacent pair merged")
    assert merged_head(0)[ri.FIELD] == page                   # the head's page stays
    assert ri.FIELD not in merged_head(1)                     # a later member's page is dropped, the audit reports it
    # split: only the first part keeps the page
    for i, b in enumerate(beats):
        if len(b.get("segment_ids") or []) >= 2:
            work = copy.deepcopy(beats)
            work[i][ri.FIELD] = dict(page)
            segs = _load(P, "preprod/segments.json")
            sids = b["segment_ids"]
            pd._op_split(work, {"beat_id": b["beat_id"], "parts": [{"segment_ids": sids[:1]}, {"segment_ids": sids[1:]}]},
                         bible, segs)
            kids = [x for x in work if x.get("mf_split_from") == b["beat_id"]]
            assert [ri.FIELD in k for k in kids] == [True] + [False] * (len(kids) - 1)
            break


def test_a_stale_longer_qc_trim_never_widens_the_planned_window(tmp_path):
    host = {"shot_id": "S1", "audio_mode": "SILENT_ACTION", "duration_s": 2.0, "target_trim_duration_s": 2.0,
            ri.FIELD: {"text": INSERT_TEXT}}
    assert (ri.FIELD, INSERT_TEXT) not in sfa.shot_carriers(
        host, trimmed_durations={"S1": 6.0}, planned_inserts=True)
    host["target_trim_duration_s"] = 6.0
    assert (ri.FIELD, INSERT_TEXT) in sfa.shot_carriers(host, planned_inserts=True)
    assert (ri.FIELD, INSERT_TEXT) not in sfa.shot_carriers(host, trimmed_durations={"S1": 2.0}, planned_inserts=True)


@needs_ffmpeg
def test_the_overlay_keeps_the_host_clip_length_and_sits_under_the_card(tmp_path):
    proj = tmp_path / "proj"
    _page(ri.asset_path(proj, "S008"), INSERT_TEXT)
    _approve(proj, "S008", INSERT_TEXT)

    def dur(mp4):
        return float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                                     str(mp4)], capture_output=True, text=True, check=True).stdout)
    a, _ = _assemble(proj, BIBLE_ON, {"text": INSERT_TEXT, "at_s": 2.0}, name="late")
    logged = json.loads((a.parent / "master_lock.json").read_text(encoding="utf-8"))["insert_log"]
    assert logged and logged[0]["t0_s"] == 2.0
    b, _ = _assemble(proj, BIBLE_ON, None, name="plain")
    assert abs(dur(_norm_clip(a)) - dur(_norm_clip(b))) < 0.05          # no stretch, so later audio / SRT stay put
    # the card and the tag are drawn after (above) the insert in the filter graph
    from muse_studio.core import master_assembler as ma
    src = Path(ma.__file__).read_text(encoding="utf-8")
    assert src.index("[vins]") < src.index("[vtag]") < src.index("[vcard]")


def test_flag_off_gate_ignores_a_stray_insert_log_and_a_missing_lock_is_an_error(tmp_path):
    P = _build(tmp_path, insert_flag=False)
    out = P / "MASTER_OUTPUT" / "m.mp4"
    out.parent.mkdir(parents=True)
    out.write_bytes(b"x")
    bible = {**_load(P, "story_bible.json"), "world_rules": {"model_first_preprod_v1": True, ri.FLAG: False}}
    (P / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    lock = {"schema": 1, "master_mp4": "m.mp4", "sha256": _sha(out), "size_bytes": 1, "super_log": [],
            "shot_timeline": [], "insert_log": 42}
    (out.parent / "master_lock.json").write_text(json.dumps(lock), encoding="utf-8")
    gate = cli._master_story_fact_gate(P, bible, out)          # no TypeError on the stray key
    assert isinstance(gate, dict) and "lock_error" not in gate
    # flag ON: a delivered master with no lock is a lock error, never a plan-only credit
    on = {**bible, "world_rules": {**bible["world_rules"], ri.FLAG: True}}
    (P / "story_bible.json").write_text(json.dumps(on), encoding="utf-8")
    (out.parent / "master_lock.json").unlink()
    rep = sfa.audit_project(P)
    assert rep.get("lock_error") and "master_lock.json" in rep["lock_error"]


# ------------------------------------------------------------------------------------------------ astra r2 findings
def test_each_shot_has_its_own_record_so_approvals_never_overwrite_each_other(tmp_path):
    tool = _tool()
    proj = tmp_path / "proj"
    proj.mkdir()
    shots = [{"shot_id": s, ri.FIELD: {"text": INSERT_TEXT}} for s in ("S1", "S2")]
    (proj / "shots_manifest.json").write_text(json.dumps({"shots": shots}), encoding="utf-8")
    (proj / "story_bible.json").write_text(json.dumps(BIBLE_ON), encoding="utf-8")
    for s in ("S1", "S2"):
        _page(ri.asset_path(proj, s), INSERT_TEXT)
        ri.save_record(proj, s, {"text": INSERT_TEXT, "sha256": ri.sha256_file(ri.asset_path(proj, s)),
                                 "text_verified": False})
    stale_b = ri.load_record(proj, "S2")
    assert tool.approve(proj, "S1", "r", text_seen=INSERT_TEXT) == ""
    assert ri.load_record(proj, "S2") == stale_b                            # approving A never rewrites B's record
    assert tool.approve(proj, "S2", "r", text_seen=INSERT_TEXT) == ""
    assert all(ri.load_record(proj, s)["text_verified"] is True for s in ("S1", "S2"))


def test_approve_certifies_the_digest_it_checked(tmp_path, monkeypatch):
    tool = _tool()
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "shots_manifest.json").write_text(
        json.dumps({"shots": [{"shot_id": "S1", ri.FIELD: {"text": INSERT_TEXT}}]}), encoding="utf-8")
    (proj / "story_bible.json").write_text(json.dumps(BIBLE_ON), encoding="utf-8")
    png = _page(ri.asset_path(proj, "S1"), INSERT_TEXT)
    drawn = ri.sha256_file(png)
    ri.save_record(proj, "S1", {"text": INSERT_TEXT, "sha256": drawn, "text_verified": False})
    real = ri.sha256_file

    def hash_then_swap(path):                                                # the file is replaced right after a hash
        digest = real(path)
        _page(png, "$99,000 due in 7 days")
        return digest
    monkeypatch.setattr(tool.ri, "sha256_file", hash_then_swap)
    assert tool.approve(proj, "S1", "r", text_seen=INSERT_TEXT) == ""
    monkeypatch.undo()
    assert ri.load_record(proj, "S1")["sha256"] == drawn
    assert ri.verified_asset(proj, "S1", ri.normalise({"text": INSERT_TEXT})) is None


def test_an_archived_lock_never_supplies_insert_credit_for_an_unlocked_delivery(tmp_path):
    proj = tmp_path / "p"
    (proj / "MASTER_OUTPUT").mkdir(parents=True)
    (proj / "MASTER_OUTPUT" / "m.mp4").write_bytes(b"x")
    arch = proj / "archive"
    arch.mkdir()
    entry = {"shot_id": "S1", "text": "T", "t0_s": 0.4, "t1_s": 3.4, "clip_dur_s": 5.0, "asset_sha256": "a" * 64}
    lock = {"schema": 1, "master_mp4": "previous.mp4", "sha256": "b" * 64, "size_bytes": 1, "super_log": [],
            "shot_timeline": [{"shot_id": "S1", "duration_s": 5.0}], "insert_log": [entry]}
    (arch / "master_lock.json").write_text(json.dumps(lock), encoding="utf-8")
    sink = {}
    cards, err = sfa._resolve_lock_cards(proj, inserts_out=sink)
    assert cards == {} and err and sink == {}
    # next to the delivery, but locking an mp4 that is not there (or not those bytes): still no credit
    (arch / "master_lock.json").unlink()
    home = proj / "MASTER_OUTPUT" / "master_lock.json"
    for name in ("previous.mp4", "m.mp4"):
        home.write_text(json.dumps({**lock, "master_mp4": name}), encoding="utf-8")
        sink = {}
        cards, err = sfa._resolve_lock_cards(proj, inserts_out=sink)
        assert cards == {} and err and sink == {}, name
    home.write_text(json.dumps({**lock, "master_mp4": "m.mp4",
                                "sha256": _sha(proj / "MASTER_OUTPUT" / "m.mp4")}), encoding="utf-8")
    sink = {}
    assert sfa._resolve_lock_cards(proj, inserts_out=sink)[1] is None and list(sink) == ["S1"]


@needs_ffmpeg
def test_no_word_of_a_non_16_9_page_is_cropped_even_at_the_end_of_the_push_in(tmp_path):
    proj = tmp_path / "proj"
    page = ri.asset_path(proj, "S008")
    page.parent.mkdir(parents=True)
    img = Image.new("RGB", (1536, 1024), (245, 240, 225))                  # 3:2, what image_gen often returns
    draw = ImageDraw.Draw(img)
    draw.rectangle([0, 0, 1535, 39], fill=(255, 0, 0))                     # a line printed in the top margin
    draw.rectangle([0, 984, 1535, 1023], fill=(0, 255, 0))                 # and one in the bottom margin
    img.save(page)
    _approve(proj, "S008", INSERT_TEXT)
    out, _ = _assemble(proj, BIBLE_ON, {"text": INSERT_TEXT, "hold_s": 4.0})
    t1 = json.loads((out.parent / "master_lock.json").read_text(encoding="utf-8"))["insert_log"][0]["t1_s"]
    frame = tmp_path / "late.png"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{t1 - ri.FADE_S - 0.08:.2f}", "-i", str(_norm_clip(out)),
                    "-frames:v", "1", str(frame)], check=True)
    px = Image.open(frame).convert("RGB")
    column = [px.getpixel((px.width // 2, y)) for y in range(px.height)]
    red = sum(r > 150 and g < 110 and b < 110 for r, g, b in column)
    green = sum(g > 150 and r < 110 and b < 110 for r, g, b in column)
    assert red >= 25 and green >= 25, (red, green)      # both 40 px margins are on screen in full (about 40 px each)


def test_an_exact_two_second_hold_is_readable_and_a_trim_alone_gives_no_credit():
    host = {"shot_id": "S1", "audio_mode": "SILENT_ACTION", "duration_s": 5.0,
            ri.FIELD: {"text": "30 days", "at_s": 0.3, "hold_s": 2.0}}
    assert ri.planned_text(host, 5.0) == "30 days"                           # 2.3 - 0.3 < 2.0 in floating point
    bare = {k: v for k, v in host.items() if k != "duration_s"}
    assert (ri.FIELD, "30 days") not in sfa.shot_carriers(bare, trimmed_durations={"S1": 6.0}, planned_inserts=True)


def test_short_inserts_never_hide_a_later_spoken_carrier(tmp_path, monkeypatch):
    shots = [{"shot_id": f"S{i}", "audio_mode": "SILENT_ACTION", "duration_s": 5.0,
              ri.FIELD: {"text": "30 days"}} for i in range(5)]
    shots.append({"shot_id": "S9", "audio_mode": "NATIVE_DIALOGUE", "duration_s": 5.0,
                  "dialogue": "You have 30 days."})
    shots.append({"shot_id": "S10", "audio_mode": "SILENT_ACTION", "duration_s": 5.0,
                  "narration": "He had 30 days to pay."})
    rep = sfa.audit(shots, planned_inserts=True)
    fact = next(f for f in rep["facts"] if f["kind"] == "DEADLINE")
    assert "dialogue" in {c["field"] for c in fact["carriers"]} and len(fact["carriers"]) == 6
    plain = sfa.audit([{**s, ri.FIELD: None} for s in shots])                # no insert hit: the list stays capped
    assert all(len(f["carriers"]) <= 5 for f in plain["facts"])
    from muse_studio import cli
    bible = {"world_rules": {ri.FLAG: True, "model_first_preprod_v1": True}}
    (tmp_path / "master_lock.json").write_text(json.dumps({"insert_log": []}), encoding="utf-8")  # nothing shown long
    monkeypatch.setattr(sfa, "audit_project", lambda *a, **k: sfa.audit(shots, planned_inserts=True))
    gate = cli._master_story_fact_gate(tmp_path, bible, tmp_path / "m.mp4")
    assert gate["ok"] and "unreadable" not in gate, gate                     # the spoken line carries the deadline
    muted = [s for s in shots if s["shot_id"] != "S9"]
    monkeypatch.setattr(sfa, "audit_project", lambda *a, **k: sfa.audit(muted, planned_inserts=True))
    assert cli._master_story_fact_gate(tmp_path, bible, tmp_path / "m.mp4")["ok"] is False


def test_director_gate_rejects_a_page_that_can_never_show_and_keeps_a_page_only_fact(tmp_path):
    bible = {"world_rules": {ri.FLAG: True}, "characters": []}
    before = [{"beat_id": "B1", "narration": "He had 30 days.", "duration_s": 5}]
    late = [{**before[0], ri.FIELD: ri.normalise({"text": "30 days", "at_s": 30})}]
    assert pd.carrier_gate(before, late, bible, ["B1"])                       # starts after the host has ended
    fine = [{**before[0], ri.FIELD: ri.normalise({"text": "30 days"})}]
    assert pd.carrier_gate(before, fine, bible, ["B1"]) == []
    held = [{"beat_id": "B1", ri.FIELD: ri.normalise({"text": "30 days"})}]  # a condensed fact only the page carries
    gone = [{"beat_id": "B1", ri.FIELD: ri.normalise({"text": "The notice"})}]
    errs = pd.carrier_gate(held, gone, bible)
    assert errs and "30 days" in errs[0]
    assert pd.carrier_gate(held, gone, {**bible, "world_rules": {}}) == []    # flag OFF: the page holds nothing


def test_flag_off_a_stale_page_field_changes_no_patch_guard(tmp_path):
    stale = [{"beat_id": "B1", ri.FIELD: {"text": "30 days"}}]
    assert pd._caption_guard([], stale, []) == []
    assert pd._caption_guard([], stale, [], inserts_on=True)
    P = _build(tmp_path, insert_flag=False)
    beats, bible = _load(P, "beats.json"), _load(P, "story_bible.json")
    for i in range(len(beats) - 1):
        work = copy.deepcopy(beats)
        donor = next((k for k in (i, i + 1) if work[k].get("dialogue")), i)  # the beat merge copies from
        work[donor][ri.FIELD] = {"text": INSERT_TEXT}
        try:
            pd._op_merge(work, {"beat_ids": [beats[i]["beat_id"], beats[i + 1]["beat_id"]]}, bible)
        except pd.PatchError:
            continue
        assert any(ri.FIELD in b for b in work)          # left exactly as before the WP: merge does not touch it
        return
    raise AssertionError("no adjacent pair merged")


def test_the_web_merge_passes_the_project_dir_to_the_assembler():
    from muse_studio import cli as _cli
    src = Path(_cli.__file__).with_name("app.py").read_text(encoding="utf-8")
    call = src[src.index("asm_res = MasterAssembler.assemble_project("):]
    assert "project_dir=p_dir" in call[:call.index(")\n")]
