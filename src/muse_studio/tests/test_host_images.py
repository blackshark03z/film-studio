"""Local DEV image handoff. No image tool or Muse runtime is invoked."""
import hashlib
import json
from pathlib import Path

import pytest
from PIL import Image

from muse_studio import cli
from muse_studio.core import host_images as hi
from muse_studio.core import lane_plan as lp
from muse_studio.tests.test_p1_lane_design import TAG, _image, _make_project, _spec


ANCHOR = "CHAR_ANDRE"


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _request(project, ids=(ANCHOR,), **kw):
    result = hi.export_request(project, ids, host=kw.pop("host", "codex"), **kw)
    return result["request"], Path(result["request_path"])


def _candidate(tmp_path, prompt="Wider frame for the renderer.\nFront-facing eyes.\n"):
    take = _image(tmp_path / "candidate.png")
    effective = tmp_path / "effective-prompt.txt"
    effective.write_bytes(prompt.encode("utf-8"))
    return take, effective


def _accept(project, path, take, prompt, sid=ANCHOR, **kw):
    return hi.import_reviewed(project, path, sid, take, expect_sha256=_digest(take),
                              reviewer="film reviewer", note="Pose, light and frame approved.",
                              effective_prompt_file=prompt, **kw)


def test_cli_host_generation_handoff_and_receipt_readback(tmp_path, capsys):
    project = _make_project(tmp_path)
    lp.plan(project, ["anchors", "plates"])
    take, effective = _candidate(tmp_path)
    extra = tmp_path / "saved request.json"

    def run(action, *args):
        rc = cli.main(["lane-design", str(project), action, *args])
        return rc, json.loads(capsys.readouterr().out)

    rc, exported = run("host-export", "--ids", f"{ANCHOR},LOC_FARM__master_plate", "--host", "codex",
                       "--out", str(extra))
    assert rc == 0 and _read(extra) == exported["request"] and hi.enabled(project)
    assert exported["request"]["route"] == {"host": "codex", "tool": "gpt-image", "status": "host-image"}
    task = exported["request"]["tasks"][0]
    assert hashlib.sha256(task["prompt_text"].encode("utf-8")).hexdigest() == task["prompt_sha256"]
    assert task["aspect_ratio"] == "16:9" and task["references"] == []
    assert "project_path" not in exported["request"]
    args = ("--request", str(extra), "--shot-id", ANCHOR, "--take", str(take),
            "--reviewer", "independent reviewer", "--review-note", "Approved composition and identity.",
            "--effective-prompt-file", str(effective))
    rc, result = run("host-import", *args, "--expect-sha256", "0" * 64)
    assert rc == 1 and result["code"] == "TAKE_SHA_MISMATCH"
    rc, result = run("host-import", *args, "--expect-sha256", _digest(take))
    assert rc == 0 and result["status"] == "PROMOTED"
    receipt = hi.review_receipt(project, ANCHOR, _digest(take))
    assert receipt == result["receipt"] == _read(Path(result["receipt_path"]))
    assert receipt["planned_prompt_sha256"] == task["prompt_sha256"]
    assert receipt["effective_prompt_sha256"] == _digest(effective)
    assert receipt["effective_prompt"] == effective.read_bytes().decode()
    assert _digest(project / receipt["design_target"]) == _digest(take)
    assert run("host-import", *args, "--expect-sha256", _digest(take))[1]["status"] == "ALREADY_PROMOTED"
    (project / receipt["design_target"]).write_bytes(b"drift")
    assert hi.review_receipt(project, ANCHOR, _digest(take)) is None


def test_import_requires_reviewed_png_at_the_planned_aspect(tmp_path):
    project = _make_project(tmp_path)
    lp.plan(project, ["anchors"])
    _, path = _request(project)
    take, effective = _candidate(tmp_path)
    with Image.open(take) as source:
        jpeg = tmp_path / "reviewed-jpeg.png"
        source.save(jpeg, "JPEG")
        cropped = tmp_path / "reviewed-nearly-wide.png"
        source.crop((0, 0, 638, 360)).save(cropped, "PNG")
        native_wide = tmp_path / "reviewed-native-wide.png"
        source.resize((1672, 941)).save(native_wide, "PNG")
    with pytest.raises(lp.LanePlanError, match="single valid PNG"):
        _accept(project, path, jpeg, effective)
    with pytest.raises(lp.LanePlanError, match="16:9 PNG"):
        _accept(project, path, cropped, effective)
    assert not (project / "host_images" / "reviews").exists()
    accepted = _accept(project, path, native_wide, effective)
    assert Path(accepted["design_target"]).read_bytes() == native_wide.read_bytes()


def test_host_tools_require_capability_and_never_select_muse(tmp_path):
    project = _make_project(tmp_path)
    lp.plan(project, ["anchors"])
    with pytest.raises(lp.LanePlanError, match="HOST_IMAGE_CAPABILITY_REQUIRED"):
        _request(project, host="antigravity")
    assert not hi.enabled(project)
    for host, tool in [("antigravity", "GenerateImage"), ("other", "Native Image")]:
        request, _ = _request(project, host=host, tool=tool)
        assert request["route"]["tool"] == tool
    with pytest.raises(lp.LanePlanError, match="active host image tool"):
        _request(project, host="other", tool="Muse Studio")


def test_import_refuses_live_planner_drift_and_cross_project_request(tmp_path):
    project = _make_project(tmp_path)
    lp.plan(project, ["anchors"])
    _, path = _request(project)
    take, effective = _candidate(tmp_path)
    bible_path = project / lp.BIBLE_NAME
    bible = _read(bible_path)
    bible["characters"][0]["look_verbatim"] = "new costume"
    bible_path.write_text(json.dumps(bible), encoding="utf-8")
    with pytest.raises(lp.LanePlanError, match="DESIGN_STALE"):
        _accept(project, path, take, effective)
    assert not (project / "host_images" / "reviews").exists()
    other = _make_project(tmp_path / "other")
    lp.plan(other, ["anchors"])
    with pytest.raises(lp.LanePlanError, match="HOST_IMAGE_REQUEST_INVALID"):
        _accept(other, path, take, effective)


def test_reference_hash_stales_the_request_and_accepted_receipt(tmp_path):
    project = _make_project(tmp_path)
    anchor = _image(project / "assets" / "anchors" / f"{ANCHOR}.png")
    turn = lp.plan(project, ["turnarounds"])["planned"][0]
    request, path = _request(project, [turn])
    assert request["tasks"][0]["references"] == [
        {"path": f"assets/anchors/{ANCHOR}.png", "sha256": _digest(anchor)}
    ]
    take, effective = _candidate(tmp_path)
    original = anchor.read_bytes()
    _image(anchor, seed=2)
    with pytest.raises(lp.LanePlanError, match="HOST_IMAGE_REQUEST_STALE"):
        _accept(project, path, take, effective, sid=turn)
    anchor.write_bytes(original)
    assert _accept(project, path, take, effective, sid=turn)["status"] == "PROMOTED"
    assert hi.review_receipt(project, turn, _digest(take))
    _image(anchor, seed=2)
    assert hi.review_receipt(project, turn, _digest(take)) is None


def test_import_can_resume_after_receipt_write_before_target_install(tmp_path, monkeypatch):
    project = _make_project(tmp_path)
    lp.plan(project, ["anchors"])
    _, path = _request(project)
    take, effective = _candidate(tmp_path)
    install = lp._install_bytes

    def fail_only_on_image(path, data, **kwargs):
        if path.suffix == ".png":
            raise OSError("interrupted image install")
        install(path, data, **kwargs)

    monkeypatch.setattr(lp, "_install_bytes", fail_only_on_image)
    with pytest.raises(OSError, match="interrupted image install"):
        _accept(project, path, take, effective)
    assert not (project / "assets" / "anchors" / f"{ANCHOR}.png").exists()
    assert hi.review_receipt(project, ANCHOR, _digest(take)) is None
    monkeypatch.setattr(lp, "_install_bytes", install)
    assert _accept(project, path, take, effective)["status"] == "PROMOTED"


@pytest.mark.parametrize("mode", ["native_route", "runtime", "authored"])
def test_unmarked_still_request_cannot_skip_approval(tmp_path, monkeypatch, mode):
    project = _make_project(tmp_path)
    lp.plan(project, ["anchors"])
    if mode == "runtime":
        monkeypatch.setenv("STUDIO_RUNTIME_MANIFEST", str(tmp_path / "runtime.json"))
    elif mode == "native_route":
        (project / "route_init.json").write_text('{"route":"muse_native"}', encoding="utf8")
    else:
        (project / "authored_shots.json").write_text("{}", encoding="utf8")
    with pytest.raises(lp.LanePlanError, match="MUSE_IMAGE_APPROVAL_REQUIRED"):
        _spec(project, "stills", [ANCHOR])


def test_muse_fallback_requires_exact_owner_reviewed_scope(tmp_path):
    project = _make_project(tmp_path)
    bible_path = project / lp.BIBLE_NAME
    bible = _read(bible_path)
    bible["world_rules"][hi.FLAG] = True
    bible_path.write_text(json.dumps(bible), encoding="utf-8")
    lp.plan(project, ["anchors", "plates"])
    assert hi.enabled(project)
    with pytest.raises(lp.LanePlanError, match="MUSE_IMAGE_APPROVAL_REQUIRED"):
        _spec(project, "stills", [ANCHOR])

    request, path = _request(project, unavailable="The built-in image tool returned an availability failure.")
    scope = {"muse_tag": TAG, "wave_id": "w01", "quality": "max",
             "shot_version": 1, "take_index": 1, "parallel": False}
    approval = {"version": 1, "request_sha256": request["request_sha256"], "scope": scope,
                "owner_confirmation": "I approve the Muse image fallback for this specific wave."}
    approval_path = tmp_path / "owner-approval.json"
    approval_path.write_text(json.dumps(approval), encoding="utf-8")
    kw = {"host_request": path, "muse_image_approval": approval_path}
    result = _spec(project, "stills", [ANCHOR], **kw)
    assert result["muse_image_fallback"]["request_sha256"] == request["request_sha256"]
    assert "owner_confirmation" not in result["spec"]
    from muse_studio.core import job_dir
    from muse_studio.tests.test_p1_lane_design import _batch_request, _req_file
    batch = _batch_request(result["spec"])
    hi.require_approved_batch(project, batch)
    batch["slots"][0]["still"]["prompt"] += " Changed."
    with pytest.raises(job_dir.JobDirError, match="MUSE_IMAGE_APPROVAL_INVALID"):
        job_dir.build_job_dir(project, _req_file(tmp_path, batch))
    batch["wave_id"] = "other"
    with pytest.raises(job_dir.JobDirError, match="MUSE_IMAGE_APPROVAL_REQUIRED"):
        job_dir.build_job_dir(project, _req_file(tmp_path, batch))
    for ids, override in [([ANCHOR], {"take_index": 2}), (["LOC_FARM__master_plate"], {}),
                          ([ANCHOR], {"corrections": {ANCHOR: "Changed prompt."}})]:
        with pytest.raises(lp.LanePlanError, match="MUSE_IMAGE_APPROVAL_INVALID"):
            _spec(project, "stills", ids, **kw, **override)
    take, effective = _candidate(tmp_path)
    with pytest.raises(lp.LanePlanError, match="MUSE_IMAGE_APPROVAL_REQUIRED"):
        _accept(project, path, take, effective)
    with pytest.raises(lp.LanePlanError, match="MUSE_IMAGE_APPROVAL_INVALID"):
        _accept(project, path, take, effective, approval_file=approval_path)
    effective.write_bytes(request["tasks"][0]["prompt_text"].encode("utf-8"))
    result = _accept(project, path, take, effective, approval_file=approval_path)
    assert result["receipt"]["muse_image_approval"] == approval
    assert hi.review_receipt(project, ANCHOR, _digest(take)) == result["receipt"]
