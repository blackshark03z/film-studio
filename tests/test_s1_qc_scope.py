"""WP-S1 part 2: wave-scoped intake qc-audit (``lane intake --qc-scope wave``) and the runner's ``qc_scope`` plan key.

Flag OFF (the default) must give today's argv / runner calls exactly; ``wave`` scopes the qc child to the job's shots,
sizes its timeout, skips the sibling cover, and makes the run owe one full audit at its end."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from film_pipeline.agentic import lane_intake as LI          # noqa: E402
from film_pipeline.agentic import lane_runner as LR          # noqa: E402
from s2_lite_support import make_world                       # noqa: E402
from test_lane_runner import Fake, make_plan, run, wave      # noqa: E402
from test_s2_lite_intake import FakeMuse, _clone_job, intake  # noqa: E402


class ScopedFakeMuse(FakeMuse):
    """FakeMuse that also records the ``shots=`` keyword of a scoped qc-audit."""

    def __init__(self, w, **kw):
        super().__init__(w, **kw)
        self.kwargs: list[dict] = []

    def __call__(self, op, project, **kw):
        self.kwargs.append(kw)
        return super().__call__(op, project)


# ---- intake ------------------------------------------------------------------------------------------------------
def test_default_scope_calls_the_runner_as_today(tmp_path):
    w = make_world(tmp_path, n=2)
    w.clean_run()
    m = ScopedFakeMuse(w)
    out = intake(w, muse_runner=m)
    assert m.ops() == ["qc-audit", "ui-projection"] and m.kwargs == [{}, {}]
    assert out["post"]["qc"] == "DONE"


def test_wave_scope_passes_the_jobs_shots_and_skips_the_sibling_cover(tmp_path):
    w = make_world(tmp_path, n=2)
    w.clean_run()
    old = _clone_job(w, "-old", "PENDING", "2020-01-01T00:00:00.000000Z")   # the full audit would cover this one
    m = ScopedFakeMuse(w)
    out = intake(w, muse_runner=m, qc_scope="wave")
    assert m.ops() == ["qc-audit", "ui-projection"]
    assert m.kwargs == [{"shots": ["S1", "S2"]}, {}]                       # only qc-audit is scoped
    assert out["post"]["qc"] == "DONE" and out["post"]["ui"] == "DONE"
    assert "qc_covered_siblings" not in out["post"]
    assert w.store.find_job(old)["qc_state"] == "PENDING"                   # a scoped audit covers no sibling
    rows = [json.loads(x) for x in (w.muse / LI.TIMINGS_NAME).read_text(encoding="utf-8").splitlines()]
    qc = [r for r in rows if r["stage"] == "intake_qc"]
    assert qc and qc[-1]["qc_scope_shots"] == 2
    assert all("qc_scope_shots" not in r for r in rows if r["stage"] == "intake_ui")


def test_wave_scope_lock_busy_still_defers(tmp_path):
    w = make_world(tmp_path, n=2)
    w.clean_run()
    out = intake(w, muse_runner=ScopedFakeMuse(w, qc_code=LI.QC_LOCK_BUSY_EXIT), qc_scope="wave")
    assert out["post"]["qc"] == "DEFERRED"


def test_bad_scope_is_refused(tmp_path):
    w = make_world(tmp_path, n=1)
    with pytest.raises(ValueError):
        intake(w, qc_scope="shots")


def _capture_run(monkeypatch):
    seen: dict = {}

    def fake_run(argv, **kw):
        seen["argv"], seen["timeout"] = list(argv), kw.get("timeout")
        return subprocess.CompletedProcess(argv, 0, "ok\n", "")
    monkeypatch.setattr(LI.subprocess, "run", fake_run)
    return seen


def test_run_muse_cli_full_argv_and_timeout_unchanged(monkeypatch, tmp_path):
    seen = _capture_run(monkeypatch)
    LI.run_muse_cli("qc-audit", tmp_path)
    assert seen["argv"][1:] == ["-m", "muse_studio.cli", "qc-audit", str(tmp_path), "--no-ui-sync", "--lock-wait-s", "90"]
    assert seen["timeout"] == LI.STEP_TIMEOUT_S == 1800.0


def _usable_report(project, engine=None):
    (project / "qc_audit_report.json").write_text(json.dumps({
        "per_shot_qc": {}, "failed_or_missing": [],
        "qc_cache": {"engine_version": engine or LI._qc_engine_version()}}), encoding="utf-8")


def test_engine_version_is_read_from_muse():
    from muse_studio.core.film_qc_engine import QC_ENGINE_VERSION
    assert LI._qc_engine_version() == QC_ENGINE_VERSION


def test_run_muse_cli_scoped_falls_back_to_the_full_timeout(monkeypatch, tmp_path):
    seen = _capture_run(monkeypatch)
    shots = ["S1", "S2"]
    LI.run_muse_cli("qc-audit", tmp_path, shots=shots)                      # no previous report: Muse runs full
    assert seen["argv"][-2:] == ["--shots", "S1,S2"] and seen["timeout"] == 1800.0
    (tmp_path / "qc_audit_report.json").write_text("{not json", encoding="utf-8")
    LI.run_muse_cli("qc-audit", tmp_path, shots=shots)
    assert seen["timeout"] == 1800.0
    _usable_report(tmp_path, engine="0000-old")                             # engine bump: full re-evaluation
    LI.run_muse_cli("qc-audit", tmp_path, shots=shots)
    assert seen["timeout"] == 1800.0
    _usable_report(tmp_path)
    LI.run_muse_cli("qc-audit", tmp_path, shots=shots)
    assert seen["timeout"] == 90 + 300 + 60 * 2


def test_run_muse_cli_scoped_argv_and_sized_timeout(monkeypatch, tmp_path):
    seen = _capture_run(monkeypatch)
    _usable_report(tmp_path)
    LI.run_muse_cli("qc-audit", tmp_path, shots=["S1", "S2", "S3", "S4", "S5", "S6"])
    assert seen["argv"][-2:] == ["--shots", "S1,S2,S3,S4,S5,S6"]
    assert seen["timeout"] == 90 + 300 + 60 * 6 == 750
    LI.run_muse_cli("qc-audit", tmp_path, shots=[f"S{i}" for i in range(40)])
    assert seen["timeout"] == 1800.0                                        # never above the flat cap


def test_cli_flag_default_is_full():
    from film_pipeline import cli
    src = Path(cli.__file__).read_text(encoding="utf-8")
    assert '"--qc-scope", choices=["full", "wave"], default="full"' in src and "qc_scope=args.qc_scope" in src


# ---- runner ------------------------------------------------------------------------------------------------------
def test_runner_default_plan_keeps_todays_intake_argv_and_runs_no_full_audit(tmp_path):
    fake = Fake()
    plan = make_plan(tmp_path, [wave("w1")], accounts=("A",))
    assert plan["qc_scope"] == "full"
    out = run(plan, fake)
    intakes = fake.of("intake")
    assert intakes and all("--qc-scope" not in c["argv"] for c in intakes)
    assert not [c for c in fake.calls if c["mod"] == "muse_studio.cli" and "qc-audit" in c["argv"]]
    assert "qc_full" not in out


def test_runner_wave_plan_scopes_intake_and_runs_one_full_audit(tmp_path):
    fake = Fake()
    out = run(make_plan(tmp_path, [wave("w1"), wave("w2")], accounts=("A",), qc_scope="wave"), fake)
    assert out["counts"]["DONE"] == 2
    intakes = fake.of("intake")
    assert len(intakes) == 2 and all(c["argv"][-2:] == ["--qc-scope", "wave"] for c in intakes)
    full = [c for c in fake.calls if c["mod"] == "muse_studio.cli" and "qc-audit" in c["argv"]]
    assert len(full) == 1 and full[0]["argv"][-3:] == ["--no-ui-sync", "--lock-wait-s", "90"]
    assert "--shots" not in full[0]["argv"]
    assert out["qc_full"]["status"] == "OK"


def test_runner_bad_qc_scope_is_a_plan_error(tmp_path):
    with pytest.raises(LR.PlanError):
        make_plan(tmp_path, [wave("w1")], qc_scope="all")


class FullAuditFails(Fake):
    def __call__(self, argv, cwd, env, stdin_text, err_path):
        a = list(argv)
        if a[2] == "muse_studio.cli" and a[3] == "qc-audit":
            with self.lock:
                self.calls.append({"mod": a[2], "verb": "", "sub": "", "argv": a, "stdin": stdin_text, "env": {}})
            return 3, ""
        return super().__call__(argv, cwd, env, stdin_text, err_path)


def test_run_plan_wave_mode_with_a_failed_full_audit_is_qc_deferred(tmp_path):
    plan_path = tmp_path / "plan.json"
    (tmp_path / "muse").mkdir()
    plan_path.write_text(json.dumps({"film_root": str(tmp_path / "film"), "muse_film": str(tmp_path / "muse"),
                                     "muse_tag": "t", "python": "py", "logs_dir": str(tmp_path / "logs"),
                                     "accounts": ["A"], "waves": [wave("w1")], "backoff_s": 1,
                                     "qc_scope": "wave"}), encoding="utf-8")
    out, code = LR.run_plan(plan_path, runner=FullAuditFails())
    assert out["counts"]["DONE"] == 1
    assert (out["ok"], out["code"], code) == (False, "QC_DEFERRED", 1)
    assert out["qc_full"]["status"] == "LOCK_BUSY"
