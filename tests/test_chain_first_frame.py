"""WP D2 chain_first_frame_v1: a chained shot's sent first_frame IS the previous take's last used frame, and its
opening-state sentence is written from that same file."""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import pytest
from PIL import Image

from muse_studio.core import kf_face_check
from muse_studio.core import lane_plan as lp
from muse_studio.core import take_chaining as tc
from muse_studio.core.design_check import render_fingerprint, resolve_paths

ANCHOR = "assets/anchors/CHAR_ANDRE.png"
OPEN_PROMPT = ("Image 1 is the exact first frame of the shot, medium shot. Andre in a grey hoodie. "
               "[0-0.5s] Hold the exact opening state of image 1: Andre stands at the barn door. Night outside. "
               "[0.5-7.5s] Andre turns to the bench. [7.5-8s] Posture settles naturally.")
TALK_PROMPT = ("Image 1 is the exact first frame of the shot. [0-0.5s] Subtle pre-speech listening reaction and natural "
               "breath, clear view of lips. [0.5-7.5s] Andre says 'We stay.' [7.5-8s] Posture settles naturally.")
BIBLE = {
    "world_rules": {tc.FLAG: True, tc.FIRST_FRAME_FLAG: True},
    "characters": [{"id": "ANDRE", "name": "Andre Quinn", "age": 44, "gender": "male", "look_verbatim": "tall"}],
    "locations": [{"id": "BARN", "name": "Barn", "look_verbatim": "An old barn interior."}],
}
DESCRIBED = "Andre stands at screen-left by the bench, facing screen-right, hands empty at his sides, mouth closed"


def shot(i, **kw):
    base = {
        "shot_id": f"S{i}", "order": i, "beat_id": f"B{i:02d}", "chapter_id": "CH01", "location": "BARN",
        "characters_present": ["ANDRE"], "compiled_prompt": OPEN_PROMPT, "first_frame_path": f"assets/ff/S{i}.png",
        "extra_refs": [ANCHOR], "duration_s": 8, "audio_mode": "native_drama", "dialogue": None, "speaker": None,
        "transition_in": "cut", "is_flashback": False, "scene_card_overlay": None, "action_summary": "Andre turns.",
        "shot_role": "reaction_or_action", "wardrobe_resolved": "grey hoodie", "target_trim_duration_s": None,
        "framing": "Medium Shot", "lens_mm": 35, "camera": "Locked-off static tripod, eye-level, 35mm, 16:9",
    }
    base.update(kw)
    return base


def png(path: Path, rgb) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 36), rgb).save(path, format="PNG")
    return path


def write_film(tmp_path, shots, bible=None):
    bible = copy.deepcopy(BIBLE if bible is None else bible)
    beats = [{"beat_id": s["beat_id"], "chapter_id": s["chapter_id"]} for s in shots]
    (tmp_path / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    (tmp_path / "beats.json").write_text(json.dumps(beats), encoding="utf-8")
    for s in shots:
        png(tmp_path / s["first_frame_path"], (10 * s["order"], 20, 30))
    png(tmp_path / ANCHOR, (200, 180, 160))
    manifest = {"shots": copy.deepcopy(shots)}
    tc.annotate(tmp_path, bible, beats, manifest)
    (tmp_path / "shots_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def manifest_of(tmp_path):
    return json.loads((tmp_path / "shots_manifest.json").read_text(encoding="utf-8"))


def by_id(manifest, sid):
    return next(s for s in manifest["shots"] if s["shot_id"] == sid)


def accept(tmp_path, sid, trim_window=None, cuts=None):
    manifest = manifest_of(tmp_path)
    clip = tmp_path / "media" / f"{sid}.mp4"
    clip.parent.mkdir(parents=True, exist_ok=True)
    clip.write_bytes(b"clip-" + sid.encode())
    qc_path = tmp_path / "qc_audit_report.json"
    qc = json.loads(qc_path.read_text(encoding="utf-8")) if qc_path.exists() else {"passed_clips": {}, "render_fingerprints": {}}
    qc["passed_clips"][sid] = str(clip)
    qc["render_fingerprints"][sid] = render_fingerprint(resolve_paths(tmp_path, by_id(manifest, sid)), False)
    if trim_window is not None:
        metrics = {"trim_window": trim_window}
        if cuts is not None:
            metrics["hard_cuts"] = {"cuts": cuts}
        qc.setdefault("per_shot_qc", {})[sid] = {"metrics": metrics}
    qc_path.write_text(json.dumps(qc), encoding="utf-8")
    return clip


class Frames:
    """Writes a real PNG whose colour encodes the requested time, and records every call."""

    def __init__(self):
        self.calls = []

    def __call__(self, clip, out, t):
        self.calls.append(t)
        png(Path(out), (int((t or 9) * 20) % 256, 90, 120))
        return True


class Describer:
    def __init__(self, text=DESCRIBED):
        self.text, self.calls = text, []

    def __call__(self, frame, shot, names):
        self.calls.append((Path(frame), shot["shot_id"], dict(names)))
        return self.text


def sha(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def video_spec(tmp_path, monkeypatch, sid="S2"):
    monkeypatch.setattr(kf_face_check, "check_shots", lambda *a, **k: ([], {"checked": 0, "weak": 0, "rows": []}))
    return lp.spec(tmp_path, kind="video", ids=[sid], film_root=tmp_path.parent / "afp_film", wave_id="w01",
                   account_id="acctdry", lease_key="dry-lease", epoch=1, muse_tag="dry", strict_face=False)


# ----------------------------------------------------------------------------------------------------------- D2 done
def test_the_sent_first_frame_of_a_chained_shot_is_the_chain_frame(tmp_path, monkeypatch):
    write_film(tmp_path, [shot(1), shot(2)])
    before = by_id(manifest_of(tmp_path), "S2")
    assert before["chain"]["decision"] == "CHAIN"
    # S1's take holds an internal scene cut at 6.625 s; QC kept [0, 6.6] (pre-cut): the chain frame is pre-cut
    accept(tmp_path, "S1", trim_window={"trim_in_s": 0.0, "trim_out_s": 6.6}, cuts=[6.625])
    frames, describe = Frames(), Describer()
    summary = tc.refresh(tmp_path, extractor=frames, duration_probe=lambda clip: 10.0, describer=describe)
    assert summary["applied"] == ["S2"] and summary["written"]

    s2 = by_id(manifest_of(tmp_path), "S2")
    applied = s2["chain"]["applied"]
    chain_frame = tmp_path / applied["ref"]
    assert applied["mode"] == "first_frame" and applied["frame_s"] == 6.55 < 6.625 and frames.calls == [6.55]
    assert s2["first_frame_path"] == applied["ref"] and applied["dropped_first_frame"] == "assets/ff/S2.png"
    assert s2["extra_refs"] == [ANCHOR]                                   # the chain frame is not also an extra ref
    # the opening state was written from that same file
    assert describe.calls[0][0] == chain_frame and describe.calls[0][2] == {"ANDRE": "Andre Quinn (44, male)"}
    assert f"Hold the exact opening state of image 1: {DESCRIBED}. [0.5-7.5s]" in s2["compiled_prompt"]
    assert "at the barn door" not in s2["compiled_prompt"] and applied["opening_source"] == "model"

    out = video_spec(tmp_path, monkeypatch)
    slot = out["spec"]["slots"][0]
    sent = Path(slot["inputs"][0]["path"])
    assert slot["inputs"][0]["role"] == "first_frame" and len(slot["inputs"]) == 1
    assert sha(sent) == sha(chain_frame) == applied["frame_sha256"]
    assert DESCRIBED in slot["prompt_text"]


def test_a_second_refresh_is_a_no_op_and_never_calls_the_describer_again(tmp_path):
    write_film(tmp_path, [shot(1), shot(2)])
    accept(tmp_path, "S1")
    describe = Describer()
    tc.refresh(tmp_path, extractor=Frames(), describer=describe)
    text = (tmp_path / "shots_manifest.json").read_text(encoding="utf-8")
    again = tc.refresh(tmp_path, extractor=Frames(), describer=describe)
    assert again["written"] is False and len(describe.calls) == 1
    assert (tmp_path / "shots_manifest.json").read_text(encoding="utf-8") == text


def test_strip_restores_the_compiled_shot_exactly(tmp_path):
    write_film(tmp_path, [shot(1), shot(2)])
    before = by_id(manifest_of(tmp_path), "S2")
    accept(tmp_path, "S1")
    tc.refresh(tmp_path, extractor=Frames(), describer=Describer())
    stripped = tc._strip_chain(by_id(manifest_of(tmp_path), "S2"))
    assert stripped == before


def test_an_inserted_opening_sentence_is_removed_by_strip(tmp_path):
    write_film(tmp_path, [shot(1), shot(2, compiled_prompt=TALK_PROMPT, shot_role="reaction_or_action")])
    before = by_id(manifest_of(tmp_path), "S2")
    accept(tmp_path, "S1")
    tc.refresh(tmp_path, extractor=Frames(), describer=Describer())
    s2 = by_id(manifest_of(tmp_path), "S2")
    assert s2["chain"]["applied"]["opening_inserted"] is True and s2["chain"]["applied"]["opening_old"] is None
    assert f"image 1: {DESCRIBED}. [0-0.5s] Subtle pre-speech" in s2["compiled_prompt"]
    assert tc._strip_chain(s2) == before


@pytest.mark.parametrize("text", [None, "", "short", "[0-2s] Andre waves at the camera and smiles", 'He says "go now" quietly'])
def test_an_unusable_description_writes_the_neutral_line(tmp_path, text):
    write_film(tmp_path, [shot(1), shot(2)])
    accept(tmp_path, "S1")
    tc.refresh(tmp_path, extractor=Frames(), describer=Describer(text))
    s2 = by_id(manifest_of(tmp_path), "S2")
    applied = s2["chain"]["applied"]
    assert applied["opening_source"] == "neutral" and applied["opening_text"] == tc.NEUTRAL_OPENING
    assert f"Hold the exact opening state of image 1: {tc.NEUTRAL_OPENING}." in s2["compiled_prompt"]
    assert s2["first_frame_path"] == applied["ref"]


def test_a_describer_error_writes_the_neutral_line(tmp_path):
    write_film(tmp_path, [shot(1), shot(2)])
    accept(tmp_path, "S1")

    def boom(*_a):
        raise RuntimeError("model down")
    tc.refresh(tmp_path, extractor=Frames(), describer=boom)
    assert by_id(manifest_of(tmp_path), "S2")["chain"]["applied"]["opening_source"] == "neutral"


def test_world_rule_neutral_never_calls_the_model(tmp_path, monkeypatch):
    bible = copy.deepcopy(BIBLE)
    bible["world_rules"][tc.DESCRIBER_KEY] = "neutral"
    write_film(tmp_path, [shot(1), shot(2)], bible=bible)
    accept(tmp_path, "S1")

    def never(*_a):
        raise AssertionError("the model must not be called")
    monkeypatch.setattr(tc, "codex_opening_describer", never)
    assert tc.refresh(tmp_path, extractor=Frames())["applied"] == ["S2"]
    assert by_id(manifest_of(tmp_path), "S2")["chain"]["applied"]["opening_source"] == "neutral"


def test_clean_opening_rules():
    assert tc.clean_opening(f"  {DESCRIBED}.  ") == DESCRIBED
    assert tc.clean_opening(f'"{DESCRIBED}."') == DESCRIBED
    assert tc.clean_opening("x" * 401) is None and tc.clean_opening(42) is None


# --------------------------------------------------------------------------------- one continuous moment / flag OFF
def test_an_angle_change_never_chains_in_first_frame_mode():
    shots = [shot(1), shot(2, framing="Close-up", lens_mm=85)]
    assert tc.chain_plan(shots, same_angle=True)["S2"] == {**tc.chain_plan(shots, same_angle=True)["S2"],
                                                          "decision": "NONE", "reason": tc.ANGLE_CHANGE}
    assert tc.chain_plan(shots)["S2"]["decision"] == "CHAIN"            # legacy plan unchanged


def test_refresh_refuses_an_old_cross_angle_chain_in_first_frame_mode(tmp_path):
    legacy = copy.deepcopy(BIBLE)
    legacy["world_rules"].pop(tc.FIRST_FRAME_FLAG)
    write_film(tmp_path, [shot(1), shot(2, framing="Close-up", lens_mm=85)], bible=legacy)   # planned without the mode
    assert by_id(manifest_of(tmp_path), "S2")["chain"]["decision"] == "CHAIN"
    (tmp_path / "story_bible.json").write_text(json.dumps(BIBLE), encoding="utf-8")         # mode turned on later
    accept(tmp_path, "S1")
    summary = tc.refresh(tmp_path, extractor=Frames(), describer=Describer())
    s2 = by_id(manifest_of(tmp_path), "S2")
    assert "S2" in summary["none"] and summary["applied"] == [] and s2["chain"]["reason"] == tc.ANGLE_CHANGE
    assert s2["first_frame_path"] == "assets/ff/S2.png"


def test_first_frame_flag_off_keeps_the_extra_ref_chain(tmp_path):
    legacy = copy.deepcopy(BIBLE)
    legacy["world_rules"].pop(tc.FIRST_FRAME_FLAG)
    write_film(tmp_path, [shot(1), shot(2)], bible=legacy)
    accept(tmp_path, "S1")
    describe = Describer()
    tc.refresh(tmp_path, extractor=Frames(), describer=describe)
    s2 = by_id(manifest_of(tmp_path), "S2")
    assert s2["first_frame_path"] == "assets/ff/S2.png" and s2["extra_refs"][-1] == s2["chain"]["applied"]["ref"]
    assert "mode" not in s2["chain"]["applied"] and describe.calls == []
    assert not tc.first_frame_mode(legacy) and tc.first_frame_mode(BIBLE)


# ------------------------------------------------------------------------------------------------ recompile / freeze
def test_recompile_replays_the_recorded_first_frame_chain(tmp_path):
    raw = [shot(1), shot(2)]
    write_film(tmp_path, raw)
    accept(tmp_path, "S1")
    tc.refresh(tmp_path, extractor=Frames(), describer=Describer())
    refreshed = manifest_of(tmp_path)
    manifest = {"shots": copy.deepcopy(raw)}
    tc.annotate(tmp_path, BIBLE, [{"beat_id": s["beat_id"], "chapter_id": "CH01"} for s in raw], manifest)
    assert by_id(manifest, "S2") == by_id(refreshed, "S2")


def test_an_accepted_first_frame_take_stays_accepted_on_recompile(tmp_path):
    raw = [shot(1), shot(2)]
    write_film(tmp_path, raw)
    accept(tmp_path, "S1")
    tc.refresh(tmp_path, extractor=Frames(), describer=Describer())
    accept(tmp_path, "S2")
    sent = by_id(manifest_of(tmp_path), "S2")
    manifest = {"shots": copy.deepcopy(raw)}
    tc.annotate(tmp_path, BIBLE, [{"beat_id": s["beat_id"], "chapter_id": "CH01"} for s in raw], manifest)
    s2 = by_id(manifest, "S2")
    assert s2["chain"]["frozen"] == "accepted take" and s2["first_frame_path"] == sent["first_frame_path"]
    assert render_fingerprint(resolve_paths(tmp_path, s2), False) == render_fingerprint(resolve_paths(tmp_path, sent), False)


def test_plan_report_names_the_keyframe_a_first_frame_chain_sets_aside(tmp_path):
    write_film(tmp_path, [shot(1), shot(2)])
    report = tc.plan_report(tmp_path)
    row = next(r for r in report["shots"] if r["shot_id"] == "S2")
    assert report["first_frame_mode"] and row["decision"] == "CHAIN" and row["would_drop"] == "assets/ff/S2.png"


# ------------------------------------------------------------------------------------- Codex round 1 (WP D) fixes
def test_flag_off_freeze_keeps_the_compilers_first_frame_path(tmp_path):
    """take_chaining_v1 ON, chain_first_frame_v1 OFF: a frozen shot keeps the path the compiler wrote (main)."""
    legacy = copy.deepcopy(BIBLE)
    legacy["world_rules"].pop(tc.FIRST_FRAME_FLAG)
    raw = [shot(1), shot(2)]
    write_film(tmp_path, raw, bible=legacy)
    job = tmp_path / "jobs" / "j1"
    job.mkdir(parents=True)
    (job / "batch_request.json").write_text(json.dumps({"slots": [{"shot_id": "S2"}]}), encoding="utf-8")
    absolute = copy.deepcopy(raw)
    want = str(tmp_path / "assets" / "ff" / "S2.png")
    absolute[1]["first_frame_path"] = want
    manifest = {"shots": absolute}
    tc.annotate(tmp_path, legacy, [{"beat_id": s["beat_id"], "chapter_id": "CH01"} for s in raw], manifest)
    s2 = by_id(manifest, "S2")
    assert s2["chain"]["frozen"] == "in flight" and s2["first_frame_path"] == want


def test_plan_report_has_no_first_frame_key_when_the_mode_is_off(tmp_path):
    legacy = copy.deepcopy(BIBLE)
    legacy["world_rules"].pop(tc.FIRST_FRAME_FLAG)
    write_film(tmp_path, [shot(1), shot(2)], bible=legacy)
    assert "first_frame_mode" not in tc.plan_report(tmp_path)


def test_demote_puts_the_keyframe_back_as_image_1(tmp_path):
    write_film(tmp_path, [shot(1), shot(2)])
    accept(tmp_path, "S1")
    tc.refresh(tmp_path, extractor=Frames(), describer=Describer())
    s2 = by_id(manifest_of(tmp_path), "S2")
    assert s2["first_frame_path"] != "assets/ff/S2.png"
    tc._demote(s2, s2["chain"])
    assert s2["first_frame_path"] == "assets/ff/S2.png" and DESCRIBED not in s2["compiled_prompt"]


@pytest.mark.parametrize("break_it", ["frame_bytes", "predecessor_not_accepted"])
def test_recompile_does_not_replay_a_stale_first_frame_chain(tmp_path, break_it):
    raw = [shot(1), shot(2)]
    write_film(tmp_path, raw)
    accept(tmp_path, "S1")
    tc.refresh(tmp_path, extractor=Frames(), describer=Describer())
    applied = by_id(manifest_of(tmp_path), "S2")["chain"]["applied"]
    if break_it == "frame_bytes":
        png(tmp_path / applied["ref"], (1, 2, 3))
    else:
        qc_path = tmp_path / "qc_audit_report.json"
        qc = json.loads(qc_path.read_text(encoding="utf-8"))
        qc["passed_clips"].pop("S1")
        qc_path.write_text(json.dumps(qc), encoding="utf-8")
    manifest = {"shots": copy.deepcopy(raw)}
    tc.annotate(tmp_path, BIBLE, [{"beat_id": s["beat_id"], "chapter_id": "CH01"} for s in raw], manifest)
    s2 = by_id(manifest, "S2")
    assert s2["chain"]["applied"] is None and s2["first_frame_path"] == "assets/ff/S2.png"
    assert DESCRIBED not in s2["compiled_prompt"]


@pytest.mark.parametrize("change", ["predecessor_redesigned", "predecessor_window_moved"])
def test_recompile_does_not_replay_when_the_predecessor_take_no_longer_holds(tmp_path, change):
    raw = [shot(1), shot(2)]
    write_film(tmp_path, raw)
    accept(tmp_path, "S1", trim_window={"trim_in_s": 0.0, "trim_out_s": 6.6})
    tc.refresh(tmp_path, extractor=Frames(), describer=Describer())
    assert by_id(manifest_of(tmp_path), "S2")["chain"]["applied"]["frame_s"] == 6.55
    raw = copy.deepcopy(raw)
    if change == "predecessor_redesigned":   # same clip and frame bytes, but S1's design (so its take) changed
        raw[0]["compiled_prompt"] = OPEN_PROMPT.replace("Andre turns", "Andre waves")
    else:   # same clip, the used window now ends at 3.0 s: the chain frame is another moment
        qc_path = tmp_path / "qc_audit_report.json"
        qc = json.loads(qc_path.read_text(encoding="utf-8"))
        qc["per_shot_qc"]["S1"]["metrics"]["trim_window"]["trim_out_s"] = 3.0
        qc_path.write_text(json.dumps(qc), encoding="utf-8")
    manifest = {"shots": copy.deepcopy(raw)}
    tc.annotate(tmp_path, BIBLE, [{"beat_id": s["beat_id"], "chapter_id": "CH01"} for s in raw], manifest)
    s2 = by_id(manifest, "S2")
    assert s2["chain"]["applied"] is None and s2["first_frame_path"] == "assets/ff/S2.png"
    assert DESCRIBED not in s2["compiled_prompt"]


def test_recompile_replays_a_first_frame_chain_that_still_holds(tmp_path):
    raw = [shot(1), shot(2)]
    write_film(tmp_path, raw)
    accept(tmp_path, "S1", trim_window={"trim_in_s": 0.0, "trim_out_s": 6.6})
    tc.refresh(tmp_path, extractor=Frames(), describer=Describer())
    applied = by_id(manifest_of(tmp_path), "S2")["chain"]["applied"]
    manifest = {"shots": copy.deepcopy(raw)}
    tc.annotate(tmp_path, BIBLE, [{"beat_id": s["beat_id"], "chapter_id": "CH01"} for s in raw], manifest)
    s2 = by_id(manifest, "S2")
    assert s2["chain"]["applied"]["frame_sha256"] == applied["frame_sha256"] and DESCRIBED in s2["compiled_prompt"]


def test_a_neutral_opening_is_a_result_and_is_not_asked_again(tmp_path):
    write_film(tmp_path, [shot(1), shot(2)])
    accept(tmp_path, "S1")
    first = Describer(text=None)
    tc.refresh(tmp_path, extractor=Frames(), describer=first)
    text = (tmp_path / "shots_manifest.json").read_text(encoding="utf-8")
    second = Describer()
    again = tc.refresh(tmp_path, extractor=Frames(), describer=second)
    assert len(first.calls) == 1 and second.calls == [] and again["written"] is False
    assert (tmp_path / "shots_manifest.json").read_text(encoding="utf-8") == text
    assert by_id(manifest_of(tmp_path), "S2")["chain"]["applied"]["opening_source"] == "neutral"


def test_the_new_opening_keeps_the_continuity_sentence_before_the_timeline():
    cont = "Continuity (visible facts, keep exactly): weather: indoors, dry."
    prompt = (f"Image 1 is the exact first frame of the shot. Hold the exact opening state of image 1: Andre sits. "
              f"{cont} [0-0.5s] Subtle breath. [0.5-7.5s] Andre says 'We stay.'")
    s = {"compiled_prompt": prompt, "first_frame_path": "assets/ff/S2.png"}
    block = tc._apply_first_frame(s, "assets/chain/x.png", 6.0, "c", "trim_out", "f", DESCRIBED, "model")
    assert cont in s["compiled_prompt"] and cont not in block["opening_old"]
    assert f"Hold the exact opening state of image 1: {DESCRIBED}. {cont} [0-0.5s]" in s["compiled_prompt"]
