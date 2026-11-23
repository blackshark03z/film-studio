"""P1 onboarding, AFP side: `afp-film lane onboard` (a lane-only film package for an existing Muse project) and the
fail-closed FILM_SHOTS_UNSET of `film_budget` / broker admission on a film whose 04_shots.json is still empty.

Scratch data only (tmp_path): no real films dir, no machine broker, nothing sent.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from film_pipeline import cli as C
from film_pipeline.agentic.broker import Broker
from film_pipeline.agentic.broker_api import _film_admission
from film_pipeline.production.generate import FilmShotsUnset, film_budget
from film_pipeline.production.package import load_package

SRC = Path(__file__).resolve().parents[1] / "src"
NO_CAPS = {"machine_caps": {}, "provider_caps": {}}


def _muse(tmp_path: Path, film_id: str | None = None, name: str = "p1_farmer_demo") -> Path:
    muse = tmp_path / "muse" / name
    muse.mkdir(parents=True)
    bible = {"project_title": "Farmer demo", "characters": [], "locations": []}
    if film_id:
        bible["film_id"] = film_id
    (muse / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    (muse / "shots_manifest.json").write_text(json.dumps({"shots": [{"shot_id": "S01"}, {"shot_id": "S02"}]}),
                                              encoding="utf-8")
    return muse


def _films(tmp_path: Path) -> Path:
    root = tmp_path / "films"
    root.mkdir(exist_ok=True)
    return root


def test_onboard_creates_a_lane_only_package(tmp_path):
    muse, root = _muse(tmp_path), _films(tmp_path)
    out = C.lane_onboard(muse, cap="40", root=root)
    assert out["ok"] and out["created"] and out["shots_stubbed"]
    assert out["film_id"] == "p1_farmer_demo" and out["cap_muse_requests"] == 40.0 and out["manifest_shots"] == 2
    target = root / "p1_farmer_demo"
    assert json.loads((target / "04_shots.json").read_text(encoding="utf-8")) == {"generations": []}
    pkg = load_package(target)
    numbers = film_budget(pkg, "muse_requests")
    assert numbers["film_cap"] == 40.0 and numbers["film_baseline"] == 0.0 and numbers["film_counted"] == {}


def test_onboard_refresh_is_idempotent_and_only_changes_the_cap_when_given(tmp_path):
    muse, root = _muse(tmp_path), _films(tmp_path)
    C.lane_onboard(muse, cap="40", root=root)
    target = root / "p1_farmer_demo"
    before = {p.name: p.read_bytes() for p in target.iterdir() if p.is_file()}
    again = C.lane_onboard(muse, cap=None, root=root)
    assert again["ok"] and not again["created"] and not again["shots_stubbed"] and again["cap_muse_requests"] == 40.0
    assert {p.name: p.read_bytes() for p in target.iterdir() if p.is_file()} == before
    assert C.lane_onboard(muse, cap="unlimited", root=root)["cap_muse_requests"] == "unlimited"


def test_onboard_never_rewrites_a_non_empty_shots_file(tmp_path):
    muse, root = _muse(tmp_path), _films(tmp_path)
    C.lane_onboard(muse, cap="5", root=root)
    shots = root / "p1_farmer_demo" / "04_shots.json"
    shots.write_text(json.dumps({"generations": [], "note": "kept"}), encoding="utf-8")
    assert C.lane_onboard(muse, cap=None, root=root)["shots_stubbed"] is False
    assert json.loads(shots.read_text(encoding="utf-8"))["note"] == "kept"


@pytest.mark.parametrize("cap", [None, "-1", "abc", "nan"])
def test_onboard_a_new_film_needs_a_valid_cap(tmp_path, cap):
    muse, root = _muse(tmp_path), _films(tmp_path)
    out = C.lane_onboard(muse, cap=cap, root=root)
    assert out == {"ok": False, "code": "USAGE", "reason": out["reason"]}
    assert not (root / "p1_farmer_demo").exists()


def test_onboard_refusals(tmp_path):
    root = _films(tmp_path)
    assert C.lane_onboard(tmp_path / "nowhere", cap="1", root=root)["code"] == "MUSE_PROJECT_INVALID"
    muse = _muse(tmp_path, film_id="p1_farmer_demo")
    assert C.lane_onboard(muse, cap="1", film_id="other", root=root)["code"] == "FILM_ID_CONFLICT"
    stray = root / "p1_farmer_demo"
    stray.mkdir()
    (stray / "notes.txt").write_text("x", encoding="utf-8")
    assert C.lane_onboard(muse, cap="1", root=root)["code"] == "PACKAGE_NOT_EMPTY"
    assert sorted(p.name for p in stray.iterdir()) == ["notes.txt"]


def test_a_scaffolded_film_fails_closed_with_film_shots_unset(tmp_path):
    root = _films(tmp_path)
    target = C.scaffold("fresh", "drama", root, "Fresh")
    header = json.loads((target / "film.json").read_text(encoding="utf-8"))
    header["budget"]["caps"]["muse_requests"] = 10
    (target / "film.json").write_text(json.dumps(header), encoding="utf-8")
    with pytest.raises(FilmShotsUnset) as ei:
        film_budget(load_package(target), "muse_requests")
    assert ei.value.code == "FILM_SHOTS_UNSET" and "lane onboard" in str(ei.value)
    broker = Broker(tmp_path / "broker.sqlite3", **NO_CAPS)
    out = _film_admission(target, "muse_requests", broker)
    assert out["ok"] is False and out["code"] == "FILM_SHOTS_UNSET"


def test_admission_passes_after_onboard(tmp_path):
    muse, root = _muse(tmp_path), _films(tmp_path)
    C.lane_onboard(muse, cap="12", root=root)
    broker = Broker(tmp_path / "broker.sqlite3", **NO_CAPS)
    out = _film_admission(root / "p1_farmer_demo", "muse_requests", broker)
    assert out["ok"] and out["film_id"] == "p1_farmer_demo" and out["film_cap"] == 12.0


def test_cli_lane_onboard(tmp_path):
    muse, root = _muse(tmp_path), _films(tmp_path)
    env = {**os.environ, "PYTHONPATH": str(SRC), "AFP_STATE_DIR": str(tmp_path / "afp_state"),
           "PYTHONIOENCODING": "utf-8"}

    def run(*args):
        done = subprocess.run([sys.executable, "-m", "film_pipeline.cli", "lane", "onboard", *args],
                              env=env, capture_output=True, text=True, timeout=120)
        return done.returncode, json.loads(done.stdout)

    rc, out = run("--muse-film", str(muse), "--root", str(root))
    assert rc == 2 and out["code"] == "USAGE"
    rc, out = run("--muse-film", str(muse), "--root", str(root), "--cap", "40")
    assert rc == 0 and out["created"] and out["film_root"] == str((root / "p1_farmer_demo").resolve())
    rc, out = run("--muse-film", str(tmp_path / "nowhere"), "--root", str(root), "--cap", "1")
    assert rc == 3 and out["code"] == "MUSE_PROJECT_INVALID"
