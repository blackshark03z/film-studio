"""D3: a film manifest with RELATIVE image paths must fingerprint like the job's frozen (absolute-path) manifest, and
``rejudge_design_marks`` clears only the DESIGN_CHANGED marks that the live design no longer justifies (audited, offline).

No network, tmp dirs only."""
from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from muse_studio import pool_runner
from muse_studio.core import lane_producer as lp
from muse_studio.core.design_check import DESIGN_CHANGED, SHOT_REMOVED, design_mark, load_shots, render_fingerprint
from muse_studio.tests.test_lane_reclassify import _old_result, _prevs, _tree
from muse_studio.tests.test_round_a_lane_muse import _mini_batch, _named_slots


def _film(root: Path, *, frame_bytes: bytes = b"FRAME-A", ref_bytes: bytes = b"REF-A", prompt: str = "p1") -> Path:
    """<root>/film with a manifest that stores image paths relative to the film dir (like the real film manifest)."""
    film = root / "film"
    film.mkdir(parents=True, exist_ok=True)
    (film / "anchor.png").write_bytes(frame_bytes)
    (film / "ref.png").write_bytes(ref_bytes)
    shots = [{"shot_id": sid, "compiled_prompt": f"{prompt}-{sid}", "duration_s": 5, "audio_mode": "mute",
              "dialogue": "", "speaker": "", "first_frame_path": "anchor.png", "extra_refs": ["ref.png", ""]}
             for sid in ("S15", "S16", "S20")]
    (film / "shots_manifest.json").write_text(json.dumps({"shots": shots}), encoding="utf-8")
    return film


def _frozen_fp(film: Path, shot_id: str, *, simulate: bool = False) -> str:
    """The fingerprint the engine froze at send time: the same shot with ABSOLUTE paths."""
    raw = json.loads((film / "shots_manifest.json").read_text(encoding="utf-8"))["shots"]
    shot = dict(next(s for s in raw if s["shot_id"] == shot_id))
    shot["first_frame_path"] = str((film / shot["first_frame_path"]).resolve())
    shot["extra_refs"] = [str((film / r).resolve()) if r else r for r in shot["extra_refs"]]
    return render_fingerprint(shot, simulate)


@pytest.fixture()
def elsewhere(tmp_path, monkeypatch):
    """cwd is a directory that holds none of the film's images."""
    cwd = tmp_path / "elsewhere"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    return cwd


# ---------------------------------------------------------------------------------------------------- Fix A


def test_relative_first_frame_resolves_against_the_film_dir_not_the_cwd(tmp_path, elsewhere):
    film = _film(tmp_path)
    fp = _frozen_fp(film, "S15")
    assert design_mark(load_shots(film), "S15", fp) is None
    assert design_mark(load_shots(film), "S15", _frozen_fp(film, "S15", simulate=True)) is None


def test_changed_image_bytes_in_the_film_dir_are_design_changed(tmp_path, elsewhere):
    film = _film(tmp_path)
    fp = _frozen_fp(film, "S15")
    (film / "anchor.png").write_bytes(b"FRAME-B")
    assert design_mark(load_shots(film), "S15", fp) == DESIGN_CHANGED


def test_relative_extra_refs_resolve_the_same_way(tmp_path, elsewhere):
    film = _film(tmp_path)
    fp = _frozen_fp(film, "S16")
    assert design_mark(load_shots(film), "S16", fp) is None
    (film / "ref.png").write_bytes(b"REF-B")
    assert design_mark(load_shots(film), "S16", fp) == DESIGN_CHANGED


def test_load_shots_leaves_absolute_and_empty_paths_alone_and_does_not_mutate_the_manifest(tmp_path):
    film = _film(tmp_path)
    ab = str((film / "anchor.png").resolve())
    man = json.loads((film / "shots_manifest.json").read_text(encoding="utf-8"))
    man["shots"][0]["first_frame_path"] = ab
    man["shots"][1]["first_frame_path"] = None
    (film / "shots_manifest.json").write_text(json.dumps(man), encoding="utf-8")
    shots = load_shots(film)
    assert shots["S15"]["first_frame_path"] == ab and shots["S16"]["first_frame_path"] is None
    assert shots["S20"]["first_frame_path"] == str(film / "anchor.png")
    assert shots["S20"]["extra_refs"] == [str(film / "ref.png"), ""]
    assert json.loads((film / "shots_manifest.json").read_text(encoding="utf-8")) == man


# ---------------------------------------------------------------------------------------------------- Fix B


def _job(tmp_path: Path, film: Path, ledger: List[Dict[str, Any]], *, result: bool = True, marks: Optional[dict] = None,
         **extra: Any) -> Path:
    """<film>/jobs/b1: exact-named batch (<slot>.mp4 + receipt), a ledger and (optionally) an INCOMPLETE result."""
    slots = _named_slots()
    req = {"contract": lp.CONTRACT, "kind": "video", "film_id": "f", "wave_id": "w", "batch_id": "b1",
           "account_id": "acct-1", "quality": "360p", "slots": slots}
    job_dir = film / "jobs" / "b1"
    job_dir.mkdir(parents=True)
    (job_dir / lp.REQUEST_NAME).write_text(json.dumps(req), encoding="utf-8")
    shutil.copytree(_mini_batch(tmp_path / "src", slots), job_dir / lp.BATCHES_DIR / "b1")
    (job_dir / lp.LEDGER_NAME).write_text(json.dumps({"entries": ledger}), encoding="utf-8")
    if result:
        lp.write_json_durable(job_dir / lp.LANE_RESULT_NAME,
                              _old_result(req, reason="DESIGN_CHANGED", marks=marks, **extra))
    return job_dir


def _entry(shot_id: str, fp: str, mark: Optional[str] = DESIGN_CHANGED) -> Dict[str, Any]:
    e: Dict[str, Any] = {"slot_id": shot_id, "shot_id": shot_id, "fingerprint": fp, "status": "UNCONFIRMED",
                         "reason": "kept", "result_eligible": False, "attempts": []}
    if mark:
        e[lp.INELIGIBLE_KEY] = mark
    return e


def _ledger(job: Path) -> dict:
    return json.loads((job / lp.LEDGER_NAME).read_text(encoding="utf-8"))


def _result(job: Path) -> dict:
    return json.loads((job / lp.LANE_RESULT_NAME).read_text(encoding="utf-8"))


def _false_marks_job(tmp_path: Path, **kw: Any) -> Path:
    film = _film(tmp_path)
    ledger = [_entry(s, _frozen_fp(film, s)) for s in ("S15", "S16", "S20")]
    return _job(tmp_path, film, ledger, marks={s: DESIGN_CHANGED for s in ("S15", "S16", "S20")}, **kw)


def test_rejudge_clears_false_marks_with_audit_trail(tmp_path, elsewhere):
    job = _false_marks_job(tmp_path)
    old_ledger, old_result = (job / lp.LEDGER_NAME).read_bytes(), (job / lp.LANE_RESULT_NAME).read_bytes()
    fps = {e["slot_id"]: e["fingerprint"] for e in _ledger(job)["entries"]}
    out = lp.rejudge_design_marks(job, now=1_800_000_000)
    assert out["changed"] and out["batch_id"] == "b1" and out["kept"] == {} and out["cleared"] == fps
    led = _ledger(job)
    for e in led["entries"]:
        assert lp.INELIGIBLE_KEY not in e
        assert e["rejudged"] == {"at": e["rejudged"]["at"], "cleared_mark": "DESIGN_CHANGED",
                                 "fingerprint": fps[e["slot_id"]], "rule": "fingerprint matches live design"}
        assert e["rejudged"]["at"].endswith("Z")
        assert (e["status"], e["reason"], e["result_eligible"]) == ("UNCONFIRMED", "kept", False)
    res = _result(job)
    for c in res["children"]:
        assert lp.INELIGIBLE_KEY not in c and c["custody"] == "AMBIGUOUS" and c["reason"] == "DESIGN_CHANGED"
    assert res["rejudged"] == [{"at": res["rejudged"][0]["at"], "cleared": ["S15", "S16", "S20"],
                                "prev_ledger": out["prev_ledger"], "prev_result": out["prev_result"]}]
    assert (job / out["prev_ledger"]).read_bytes() == old_ledger
    assert (job / out["prev_result"]).read_bytes() == old_result
    assert [p.name for p in _prevs(job)] == [out["prev_result"]]


def test_rejudge_keeps_true_design_changed_and_shot_removed_and_writes_nothing_then(tmp_path, elsewhere):
    film = _film(tmp_path, prompt="p2")                                  # the prompt moved after the send
    stale = _frozen_fp(_film(tmp_path / "old", prompt="p1"), "S15")      # fingerprint of the OLD design
    ledger = [_entry("S15", stale), _entry("S16", "f" * 64, SHOT_REMOVED), _entry("S20", "")]
    ledger[1]["shot_id"] = "GONE"
    job = _job(tmp_path, film, ledger, marks={"S15": DESIGN_CHANGED, "S16": SHOT_REMOVED, "S20": DESIGN_CHANGED})
    snap = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in job.iterdir() if p.is_file()}
    out = lp.rejudge_design_marks(job)
    assert out["changed"] is False and out["cleared"] == {}
    assert out["kept"] == {"S15": DESIGN_CHANGED, "S20": DESIGN_CHANGED}   # S16 carries SHOT_REMOVED: not a candidate
    assert out["prev_ledger"] is None and out["prev_result"] is None
    assert {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in job.iterdir() if p.is_file()} == snap
    assert not list(job.glob("*.prev-*"))


def test_rejudge_clears_only_the_slots_that_match(tmp_path, elsewhere):
    film = _film(tmp_path)
    ledger = [_entry("S15", _frozen_fp(film, "S15")), _entry("S16", "0" * 64), _entry("S20", "x", SHOT_REMOVED)]
    job = _job(tmp_path, film, ledger, result=False)                     # lane_result.json is optional
    out = lp.rejudge_design_marks(job)
    assert out["changed"] and list(out["cleared"]) == ["S15"] and out["kept"] == {"S16": DESIGN_CHANGED}
    assert out["prev_result"] is None and not (job / lp.LANE_RESULT_NAME).exists()
    marks = {e["slot_id"]: e.get(lp.INELIGIBLE_KEY) for e in _ledger(job)["entries"]}
    assert marks == {"S15": None, "S16": DESIGN_CHANGED, "S20": SHOT_REMOVED}


def _assert_refused(job: Path, code: str, **kw: Any) -> None:
    snap = _tree(job)
    with pytest.raises(lp.LaneRefusal) as ei:
        lp.rejudge_design_marks(job, **kw)
    assert ei.value.code == code and _tree(job) == snap


def test_refuses_a_simulated_result(tmp_path, elsewhere):
    job = _false_marks_job(tmp_path)
    res = _result(job)
    res["simulate"] = True
    lp.write_json_durable(job / lp.LANE_RESULT_NAME, res)
    _assert_refused(job, "REJUDGE_NOT_APPLICABLE")


def test_refuses_a_halted_result_and_an_unreadable_one(tmp_path, elsewhere):
    job = _false_marks_job(tmp_path, halted={"code": "H"})
    _assert_refused(job, "REJUDGE_NOT_APPLICABLE")
    (job / lp.LANE_RESULT_NAME).write_text("{not json", encoding="utf-8")
    _assert_refused(job, "REJUDGE_RESULT_UNREADABLE")


def test_refuses_an_unreadable_film_manifest(tmp_path, elsewhere):
    job = _false_marks_job(tmp_path)
    (job.parent.parent / "shots_manifest.json").write_text("{broken", encoding="utf-8")
    _assert_refused(job, "REJUDGE_DESIGN_UNREADABLE")
    (job.parent.parent / "shots_manifest.json").unlink()
    _assert_refused(job, "REJUDGE_DESIGN_UNREADABLE")


def test_refuses_a_job_dir_not_under_jobs(tmp_path, elsewhere):
    job = _false_marks_job(tmp_path)
    moved = tmp_path / "loose" / "b1"
    moved.parent.mkdir()
    shutil.copytree(job, moved)
    _assert_refused(moved, "REJUDGE_NO_FILM")


def test_refuses_missing_ledger_and_missing_request(tmp_path, elsewhere):
    job = _false_marks_job(tmp_path)
    (job / lp.LEDGER_NAME).unlink()
    _assert_refused(job, "REJUDGE_NO_LEDGER")
    (job / lp.REQUEST_NAME).unlink()
    _assert_refused(job, "REJUDGE_REQUEST_INVALID")


def test_reclassify_after_rejudge_yields_result_for_an_exactly_named_clip(tmp_path, elsewhere):
    job = _false_marks_job(tmp_path)
    before = lp.reclassify_job(job, now=1_800_000_000)
    assert {v[0] for v in before["after"].values()} == {"AMBIGUOUS"}        # the false mark holds every slot
    lp.rejudge_design_marks(job, now=1_800_000_100)
    after = lp.reclassify_job(job, now=1_800_000_200)
    assert {v[0] for v in after["after"].values()} == {"RESULT"} and set(after["after"]) == {"S15", "S16", "S20"}
    res = _result(job)
    assert res["status"] == "COMPLETED" and all(lp.INELIGIBLE_KEY not in c for c in res["children"])
    assert res["reclassified"]["from_status"] == "INCOMPLETE"               # the rejudge audit lives in the .prev copies


def test_cli_rejudge_marks_is_not_refused_by_the_lane_mode_standalone_guard(tmp_path, elsewhere, monkeypatch, capsys):
    job = _false_marks_job(tmp_path)
    monkeypatch.setenv("STUDIO_LANE_MODE", "1")

    def tripwire(*_a, **_k):
        raise AssertionError("rejudge-marks must never build an engine")

    monkeypatch.setattr(pool_runner, "_build_engine", tripwire)
    assert pool_runner.main(["rejudge-marks", str(job)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "REJUDGED" and set(out["cleared"]) == {"S15", "S16", "S20"}
    assert pool_runner.main(["rejudge-marks", str(job)]) == 0                # second run: nothing left to clear
    assert json.loads(capsys.readouterr().out)["status"] == "UNCHANGED"
    assert pool_runner.main(["rejudge-marks", str(tmp_path / "nope")]) == 1
    assert json.loads(capsys.readouterr().out)["code"] == "REJUDGE_NO_FILM"


# ------------------------------------------------------------------------------- lock order / child-only / write order


def _tree_all(*roots: Path) -> Dict[str, bytes]:
    out: Dict[str, bytes] = {}
    for root in roots:
        out.update({str(p): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()})
    return out


def _break_no_ledger(job: Path) -> None:
    (job / lp.LEDGER_NAME).unlink()


def _break_result_unreadable(job: Path) -> None:
    (job / lp.LANE_RESULT_NAME).write_text("{not json", encoding="utf-8")


def _break_not_applicable(job: Path) -> None:
    res = _result(job)
    res["simulate"] = True
    lp.write_json_durable(job / lp.LANE_RESULT_NAME, res)


def _break_design_unreadable(job: Path) -> None:
    (job.parent.parent / "shots_manifest.json").write_text("{broken", encoding="utf-8")


@pytest.mark.parametrize("code,breaker", [("REJUDGE_NO_LEDGER", _break_no_ledger),
                                          ("REJUDGE_RESULT_UNREADABLE", _break_result_unreadable),
                                          ("REJUDGE_NOT_APPLICABLE", _break_not_applicable),
                                          ("REJUDGE_DESIGN_UNREADABLE", _break_design_unreadable)])
def test_refusals_never_touch_the_batch_lock(tmp_path, elsewhere, monkeypatch, code, breaker):
    job = _false_marks_job(tmp_path)
    breaker(job)
    film = job.parent.parent
    snap = _tree_all(film)

    def no_lock(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("BatchLock must not be created before every refusal is decided")

    monkeypatch.setattr(lp, "BatchLock", no_lock)
    with pytest.raises(lp.LaneRefusal) as ei:
        lp.rejudge_design_marks(job)
    assert ei.value.code == code
    assert _tree_all(film) == snap
    assert not list((film / "jobs").glob(".*.lock"))


def _child_only_job(tmp_path: Path, *, matching: bool) -> Path:
    film = _film(tmp_path)
    fp = _frozen_fp(film, "S15") if matching else "0" * 64
    ledger = [_entry("S15", fp, mark=None)] + [_entry(s, _frozen_fp(film, s), mark=None) for s in ("S16", "S20")]
    return _job(tmp_path, film, ledger, marks={"S15": DESIGN_CHANGED})


def test_child_only_mark_is_cleared_when_the_ledger_fingerprint_matches(tmp_path, elsewhere):
    job = _child_only_job(tmp_path, matching=True)
    fp = _ledger(job)["entries"][0]["fingerprint"]
    out = lp.rejudge_design_marks(job, now=1_800_000_000)
    assert out["changed"] is True and out["cleared"] == {"S15": fp} and out["kept"] == {}
    assert all(lp.INELIGIBLE_KEY not in c for c in _result(job)["children"])
    ent = {e["slot_id"]: e for e in _ledger(job)["entries"]}
    assert ent["S15"]["rejudged"]["cleared_mark"] == DESIGN_CHANGED and ent["S15"]["rejudged"]["fingerprint"] == fp
    assert "rejudged" not in ent["S16"] and "rejudged" not in ent["S20"]
    assert _result(job)["rejudged"][0]["cleared"] == ["S15"]


def test_child_only_mark_is_kept_when_the_ledger_fingerprint_does_not_match(tmp_path, elsewhere):
    job = _child_only_job(tmp_path, matching=False)
    film = job.parent.parent
    snap = _tree_all(film)
    out = lp.rejudge_design_marks(job)
    assert out["changed"] is False and out["cleared"] == {} and out["kept"] == {"S15": DESIGN_CHANGED}
    assert _tree_all(film) == snap
    assert {c["slot_id"]: c.get(lp.INELIGIBLE_KEY) for c in _result(job)["children"]}["S15"] == DESIGN_CHANGED


def test_result_is_written_before_the_ledger_and_a_rerun_finishes_the_repair(tmp_path, elsewhere, monkeypatch):
    job = _false_marks_job(tmp_path)
    ledger_path = (job / lp.LEDGER_NAME).resolve()
    real = lp.write_json_durable
    calls: List[str] = []

    def flaky(path: Path, payload: Any) -> None:
        calls.append(Path(path).name)
        if Path(path).resolve() == ledger_path:
            raise OSError("disk full")
        real(path, payload)

    monkeypatch.setattr(lp, "write_json_durable", flaky)
    with pytest.raises(OSError):
        lp.rejudge_design_marks(job, now=1_800_000_000)
    assert calls == [lp.LANE_RESULT_NAME, lp.LEDGER_NAME]
    assert all(lp.INELIGIBLE_KEY not in c for c in _result(job)["children"])      # the result went through first
    assert all(e.get(lp.INELIGIBLE_KEY) == DESIGN_CHANGED for e in _ledger(job)["entries"])   # the ledger kept the mark

    monkeypatch.setattr(lp, "write_json_durable", real)
    out = lp.rejudge_design_marks(job, now=1_800_000_100)
    assert out["changed"] is True and set(out["cleared"]) == {"S15", "S16", "S20"}
    assert all(lp.INELIGIBLE_KEY not in e and "rejudged" in e for e in _ledger(job)["entries"])


def test_reclassify_rereads_marks_under_the_lock(tmp_path, elsewhere, monkeypatch):
    job = _false_marks_job(tmp_path)
    entered: List[str] = []

    class RacingLock:
        """A concurrent rejudge finishes while reclassify waits for the lock."""

        def __init__(self, film: Path, batch_id: str):
            self.batch_id = batch_id

        def __enter__(self) -> "RacingLock":
            entered.append(self.batch_id)
            led = _ledger(job)
            for e in led["entries"]:
                e.pop(lp.INELIGIBLE_KEY, None)
            lp.write_json_durable(job / lp.LEDGER_NAME, led)
            res = _result(job)
            for c in res["children"]:
                c.pop(lp.INELIGIBLE_KEY, None)
            lp.write_json_durable(job / lp.LANE_RESULT_NAME, res)
            return self

        def __exit__(self, *exc: Any) -> None:
            return None

    monkeypatch.setattr(lp, "BatchLock", RacingLock)
    out = lp.reclassify_job(job, now=1_800_000_200)
    assert entered == ["b1"]
    assert {v[0] for v in out["after"].values()} == {"RESULT"} and set(out["after"]) == {"S15", "S16", "S20"}
    res = _result(job)
    assert res["status"] == "COMPLETED" and all(lp.INELIGIBLE_KEY not in c for c in res["children"])
