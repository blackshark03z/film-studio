"""Exercise the local reviewer protocol without invoking any provider."""

import json
import sys

import pytest
from PIL import Image

from film_pipeline.agentic import lane_autopilot, take_judge, vision_runner
from studio_face import vision_runner as shared_vision
from muse_studio.core import inrun_judge, still_continuity, take_chaining


def test_public_reviewer_is_the_shared_protocol():
    assert vision_runner.review is shared_vision.review
    assert vision_runner.valid_record is shared_vision.valid_record
    assert vision_runner.SCHEMA == shared_vision.SCHEMA


def forbid_legacy(*args, **kwargs):
    pytest.fail("An explicit reviewer must never fall back to Codex")


def configure(tmp_path, monkeypatch, *, mode, output):
    adapter = tmp_path / "fake reviewer.py"
    adapter.write_text(
        "import json, sys, time\n"
        "from pathlib import Path\n"
        "req = json.load(sys.stdin)\n"
        "assert req['schema'] == 'filmstudio.vision-review/v1'\n"
        "assert all(Path(p).is_absolute() and Path(p).is_file() for p in req['images'])\n"
        "mode = sys.argv[1]\n"
        "if mode == 'timeout': time.sleep(3)\n"
        "if mode == 'broken': print('not JSON'); sys.exit(0)\n"
        "reply = dict(schema=req['schema'], request_id=req['request_id'], "
        "backend='offline-test', model='fake-vision-1', output=sys.argv[2])\n"
        "if mode == 'stale': reply['request_id'] = 'previous-request'\n"
        "if mode == 'unknown-model': del reply['model']\n"
        "if mode == 'placeholder-model': reply['model'] = 'N/A'\n"
        "print(json.dumps(reply))\n"
        "if mode == 'nonzero': sys.exit(2)\n",
        encoding="utf-8",
    )
    monkeypatch.setenv(vision_runner.ENV, json.dumps([sys.executable, str(adapter), mode, output]))


def test_inrun_cli_uses_explicit_reviewer_and_records_its_provenance(tmp_path, monkeypatch, capsys):
    proj = tmp_path / "film"
    proj.mkdir()
    (proj / "story_bible.json").write_text(json.dumps({
        "world_rules": {inrun_judge.FLAG: True, inrun_judge.NEEDS_FLAG: True},
    }), encoding="utf-8")
    still = proj / "still.png"
    Image.new("RGB", (60, 40), "navy").save(still)
    monkeypatch.setattr(take_chaining, "codex_text", forbid_legacy)
    answer = json.dumps({"verdict": "PASS", "checks": dict.fromkeys(inrun_judge.CHECKS["still"], "ok"),
                         "evidence": "Fixture only. Inspecting the local blue tile."})
    configure(tmp_path, monkeypatch, mode="ok", output=answer)
    out = tmp_path / "proposal.json"
    args = ["judge", str(proj), "--kind", "still", "--item", "S1", "--out", str(out), "--still", str(still)]
    assert inrun_judge.main(args) == 0
    assert json.loads(capsys.readouterr().out)["verdict"] == "PASS"
    prop = inrun_judge.read_proposal(out)
    assert lane_autopilot.Ctx._judge_pass(prop, "still", "S1", inrun_judge.sha256_file(still))
    for stamp in (prop["judge"], inrun_judge.stamp(prop), lane_autopilot.Ctx._judge_stamp(prop, out)):
        assert stamp["model"] == "fake-vision-1" and stamp["backend"] == "offline-test"
        assert stamp["request_id"] == prop["judge"]["request_id"]
        assert stamp["model_source"] == "runner_reported"
    for field in ("request_id", "backend", "model_source"):
        broken = {**prop, "judge": {k: v for k, v in prop["judge"].items() if k != field}}
        still_sha = inrun_judge.sha256_file(still)
        assert inrun_judge.bound_ok(broken, kind="still", item="S1", take_sha256=still_sha) == (False, "JUDGE_UNSIGNED")
        assert not lane_autopilot.Ctx._judge_pass(broken, "still", "S1", still_sha)

    configure(tmp_path, monkeypatch, mode="stale", output=answer)
    assert inrun_judge.main(args) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "NO_VERDICT"
    assert inrun_judge.read_proposal(out)["verdict"] is None


@pytest.mark.parametrize("mode", ["broken", "nonzero", "stale", "unknown-model", "placeholder-model", "timeout"])
def test_protocol_failures_return_no_reply(tmp_path, monkeypatch, mode):
    img = tmp_path / "image.png"
    Image.new("RGB", (20, 20), "navy").save(img)
    configure(tmp_path, monkeypatch, mode=mode, output="synthetic fixture")
    assert vision_runner.review("Read the tile.", [img], timeout=1) is None

def test_scene_review_records_external_model(tmp_path, monkeypatch):
    sc = still_continuity
    proj = tmp_path / "film"
    proj.mkdir()
    img = proj / "still.png"
    Image.new("RGB", (60, 40), "navy").save(img)
    (proj / "story_bible.json").write_text(json.dumps({
        "world_rules": {sc.FLAG: True},
        "locations": [{"id": "LOC", "name": "Office", "look_verbatim": "A quiet office"}],
    }), encoding="utf-8")
    (proj / "shots_manifest.json").write_text(json.dumps({"shots": [
        {"shot_id": "S1", "order": 1, "beat_id": "B1", "location": "LOC",
         "first_frame_path": str(img), "action_summary": "Quiet daylight."},
    ]}), encoding="utf-8")
    monkeypatch.setattr(sc, "codex_judge", forbid_legacy)
    response = json.dumps({"tiles": {"S1": {
        "verdict": "PASS", "reason": "Fixture tile.", "checks": dict.fromkeys(sc.CHECKS, "ok"),
    }}})
    configure(tmp_path, monkeypatch, mode="ok", output=response)
    assert sc.judge_scene(proj, "LOC")["code"] == "JUDGED"
    rec = json.loads((proj / sc.VERDICT_FILE).read_bytes())["shots"]["S1"]
    assert rec["model"] == "fake-vision-1" and rec["model_source"] == "runner_reported"


def test_advisory_take_uses_external_model(tmp_path, monkeypatch):
    def offline_strip(take, destination, previous):
        Image.new("RGB", (60, 40), "navy").save(destination)
        return destination

    monkeypatch.setattr(take_judge, "codex_runner", forbid_legacy)
    monkeypatch.setattr(take_judge, "make_strip", offline_strip)
    result = {"take_judge_version": take_judge.TAKE_JUDGE_VERSION,
              "scores": dict.fromkeys(take_judge.CRITERIA, 4),
              "notes": dict.fromkeys(take_judge.CRITERIA, "Frame 2 shows the synthetic fixture."),
              "structural_reasons": {"INTENT": "", "ADDRESS": ""}}
    configure(tmp_path, monkeypatch, mode="ok", output="\u0060\u0060\u0060json\n" + json.dumps(result) + "\n\u0060\u0060\u0060")
    out = take_judge.judge_take(tmp_path / "fake.mp4", {"shot_id": "S1"})
    assert out["advisory"] and out["overall"] == "RECOMMEND_ACCEPT"
    assert out["reviewer"]["model"] == "fake-vision-1"
