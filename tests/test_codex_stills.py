"""tools/codex_stills.py with a fake Codex runner and a fake kf_check: no real codex call, no real project."""
from __future__ import annotations

import json
import subprocess
import sys
import threading
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import codex_stills as CS  # noqa: E402
from muse_studio.core.batch_packager import KeyframeItem  # noqa: E402


def _png(path: Path, w: int = 320, h: int = 180) -> Path:
    rng = np.random.default_rng(7)
    grad = np.tile(np.linspace(60, 190, w), (h, 1))
    arr = np.clip(grad + rng.normal(0, 6, (h, w)), 0, 255).astype(np.uint8)
    Image.fromarray(np.stack([arr] * 3, axis=-1)).save(path)
    return path


@pytest.fixture()
def project(tmp_path: Path) -> Path:
    p = tmp_path / "proj"
    (p / "assets" / "anchors").mkdir(parents=True)
    (p / "assets" / "setups").mkdir(parents=True)
    _png(p / "assets" / "anchors" / "CHAR_A.png")
    _png(p / "assets" / "setups" / "LOC_X__master_plate.png")
    (p / "story_bible.json").write_text(json.dumps({"characters": [{"id": "CHAR_A", "name": "Andre"}]}), "utf-8")
    shots = [
        {"shot_id": "S1", "keyframe_key": "K1", "characters_present": ["CHAR_A"]},
        {"shot_id": "S1b", "keyframe_key": "K1", "characters_present": ["CHAR_A"]},
        {"shot_id": "S2", "keyframe_key": "K2", "characters_present": []},
    ]
    (p / "shots_manifest.json").write_text(json.dumps({"shots": shots}), "utf-8")
    return p


def _items(p: Path, keys=("K1", "K2")) -> list[KeyframeItem]:
    refs = [p / "assets" / "anchors" / "CHAR_A.png", p / "assets" / "setups" / "LOC_X__master_plate.png"]
    return [KeyframeItem(kf_id=k, prompt=f"16:9 still of {k}", reference_images=refs) for k in keys]


class FakeRunner:
    """Writes a PNG where Codex would and puts its path in the -o file. `plan` is a list of per-call behaviours."""

    def __init__(self, tmp: Path, plan: list[str] | None = None, default: str = "ok") -> None:
        self.tmp, self.plan, self.default = tmp, list(plan or []), default
        self.calls: list[tuple[list[str], str]] = []
        self.lock = threading.Lock()
        self.active = self.peak = 0

    def __call__(self, argv, stdin_text, timeout_s, cwd):
        with self.lock:
            self.calls.append((argv, stdin_text))
            n = len(self.calls)
            mode = self.plan.pop(0) if self.plan else self.default
            self.active += 1
            self.peak = max(self.peak, self.active)
        try:
            out = Path(argv[argv.index("-o") + 1])
            if mode == "timeout":
                raise subprocess.TimeoutExpired(argv, timeout_s)
            if mode == "limit":
                return 1, "", "ERROR: You've hit your usage limit. Try again later."
            if mode == "nopath":
                out.write_text("I could not draw that.", "utf-8")
                return 0, "", ""
            img = self.tmp / f"gen_{n}.png"
            _png(img, *((400, 300) if mode == "square" else (320, 180)))
            out.write_text(f"`{img}`", "utf-8")
            return 0, "", ""
        finally:
            with self.lock:
                self.active -= 1


def checker_from(verdicts: list[str]):
    seq = list(verdicts)

    def check(project, items):
        v = seq.pop(0) if seq else "PASS"
        res = [{"shot_id": it["shot_id"], "verdict": v, "reasons": [] if v == "PASS" else ["LEAD_LOW"],
                "items": {"lead": {"status": v, "cos": 0.7 if v == "PASS" else 0.3}},
                "correction": "keep Andre's face" if v == "FAIL" else ""} for it in items]
        return {"status": "RUN", "results": res}
    return check


def _cs(project, runner, checker=None, **kw):
    return CS.CodexStills(project, exe="codex.exe", runner=runner, checker=checker or checker_from([]),
                          log=lambda m: None, **kw)


def test_happy_path_registers_index_provenance_and_argv(project, tmp_path):
    runner = FakeRunner(tmp_path)
    timings = tmp_path / "t.jsonl"
    cs = _cs(project, runner, workers=2, timings=timings)
    rep = cs.run(_items(project))
    assert rep["counts"] == {"REGISTERED": 2} and not rep["quota_out"]
    idx = json.loads((project / "assets/keyframes/keyframes_index.json").read_text("utf-8"))
    assert set(idx) == {"K1", "K2"} and Path(idx["K1"]).name == "K1.png"
    prov = json.loads((project / "assets/keyframes/keyframes_provenance.json").read_text("utf-8"))
    assert prov["K1"]["source"] == "ChatGPT image_gen via Codex CLI"
    assert prov["K1"]["sha256"] == CS.sha256(project / "assets/keyframes/K1.png")
    assert prov["K1"]["shots"] == ["S1", "S1b"]
    argv, stdin_text = runner.calls[0]
    assert argv[:7] == ["codex.exe", "exec", "--skip-git-repo-check", "-s", "read-only", "--color", "never"]
    assert argv.count("-i") == 2 and argv[-1] == "-" and argv[-3] == "-o"
    assert "image generation tool" in stdin_text and "16:9 still of" in stdin_text
    assert "Image 1: reference portrait of Andre" in stdin_text and "Image 2: location plate of LOC_X" in stdin_text
    rows = [json.loads(x) for x in timings.read_text("utf-8").splitlines()]
    assert len(rows) == 2 and {r["stage"] for r in rows} == {"stills_image"} and all(r["outcome"] == "DRAWN" for r in rows)


def test_checks_every_shot_sharing_the_key(project, tmp_path):
    seen = []

    def check(p, items):
        seen.append([it["shot_id"] for it in items])
        return {"status": "RUN", "results": [{"shot_id": it["shot_id"], "verdict": "PASS"} for it in items]}
    _cs(project, FakeRunner(tmp_path), check).run(_items(project, ("K1",)))
    assert seen == [["S1", "S1b"]]


def test_failed_check_retries_once_with_correction_then_registers(project, tmp_path):
    runner = FakeRunner(tmp_path)
    rep = _cs(project, runner, checker_from(["FAIL", "PASS"]), workers=1).run(_items(project, ("K1",)))
    st = rep["stills"][0]
    assert st["status"] == "REGISTERED" and len(st["attempts"]) == 2
    assert "Correction for this attempt: keep Andre's face" in runner.calls[1][1]


def test_two_failed_checks_flag_and_do_not_register(project, tmp_path):
    rep = _cs(project, FakeRunner(tmp_path), checker_from(["FAIL", "FAIL"]), workers=1).run(_items(project, ("K1",)))
    assert rep["stills"][0]["status"] == "FLAGGED"
    assert not (project / "assets/keyframes/keyframes_index.json").exists()
    assert not (project / "assets/keyframes/K1.png").exists()
    assert len(list((project / "assets/keyframes/_codex").glob("K1__a*.png"))) == 2  # candidates kept for review


def test_not_run_on_a_face_shot_is_not_a_pass_but_fine_on_an_empty_shot(project, tmp_path):
    def check(p, items):
        return {"status": "RUN", "results": [{"shot_id": it["shot_id"], "verdict": "NOT_RUN"} for it in items]}
    rep = _cs(project, FakeRunner(tmp_path), check, workers=1).run(_items(project))
    by = {s["kf_id"]: s["status"] for s in rep["stills"]}
    assert by == {"K1": "FLAGGED", "K2": "REGISTERED"}


def test_bad_aspect_is_a_failed_check(project, tmp_path):
    rep = _cs(project, FakeRunner(tmp_path, ["square", "square"]), workers=1).run(_items(project, ("K2",)))
    st = rep["stills"][0]
    assert st["status"] == "FLAGGED"
    assert any("BAD_ASPECT_RATIO" in e for e in st["attempts"][0]["check"]["image_errors"])


def test_kf_check_not_run_status_stops_the_run(project, tmp_path):
    cs = _cs(project, FakeRunner(tmp_path), lambda p, i: {"status": "NOT_RUN", "reason": "MODELS_MISSING"})
    with pytest.raises(RuntimeError, match="MODELS_MISSING"):
        cs.run(_items(project, ("K1",)))


def test_rate_limit_drops_to_one_worker_and_retries(project, tmp_path):
    runner = FakeRunner(tmp_path, ["limit"])
    cs = _cs(project, runner, workers=3)
    rep = cs.run(_items(project, ("K1",)))
    assert rep["stills"][0]["status"] == "REGISTERED" and rep["final_workers"] == 1 and not rep["quota_out"]
    assert [a["outcome"] for a in rep["stills"][0]["attempts"]] == ["RATE_LIMIT", "DRAWN"]


def test_second_rate_limit_is_quota_out_and_skips_the_rest(project, tmp_path):
    runner = FakeRunner(tmp_path, default="limit")
    rep = _cs(project, runner, workers=1).run(_items(project, ("K1", "K2")))
    assert rep["quota_out"] is True
    assert [s["status"] for s in rep["stills"]] == ["QUOTA_OUT", "SKIPPED_QUOTA"]
    assert len(runner.calls) == 2  # never keeps calling after the quota-out


def test_timeout_and_missing_path_end_failed(project, tmp_path):
    rep = _cs(project, FakeRunner(tmp_path, ["timeout", "nopath"]), workers=1).run(_items(project, ("K1",)))
    st = rep["stills"][0]
    assert st["status"] == "FAILED" and [a["outcome"] for a in st["attempts"]] == ["TIMEOUT", "NO_IMAGE"]


def test_workers_bound_concurrency(project, tmp_path):
    runner = FakeRunner(tmp_path)
    keys = [f"K{i}" for i in range(6)]
    _cs(project, runner, workers=2).run(_items(project, keys))
    assert runner.peak <= 2


def test_set_aside_moves_still_and_drops_index(project, tmp_path):
    cs = _cs(project, FakeRunner(tmp_path))
    cs.run(_items(project, ("K1",)))
    assert cs.resolve_keys(["S1b"]) == {"K1"}
    assert cs.set_aside({"K1"}) == ["K1"]
    assert not (project / "assets/keyframes/K1.png").exists()
    assert len(list((project / "assets/keyframes/_codex/replaced").glob("K1__*.png"))) == 1
    assert json.loads((project / "assets/keyframes/keyframes_index.json").read_text("utf-8")) == {}


def test_parse_png_path_takes_last_existing(tmp_path):
    a = _png(tmp_path / "a.png")
    b = _png(tmp_path / "b.png")
    assert CS.parse_png_path(f"saved {a} and then `{b}`.") == b
    assert CS.parse_png_path(f"{b}\n{tmp_path / 'missing.png'}") == b
    assert CS.parse_png_path("no image") is None


def test_main_refuses_without_manifest(tmp_path):
    assert CS.main([str(tmp_path)]) == 2
