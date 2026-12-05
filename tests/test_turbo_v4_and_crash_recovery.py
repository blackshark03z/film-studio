"""Verification suite for Turbo v4 (zero-heavy worker imports) and WP S crash-killed batch self-healing."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import pytest

from muse_studio.core import lane_producer as lp
from muse_studio.core import late_result as LR
from muse_studio.core.headless_muse_client import write_dispatch_receipt
from s2_lite_support import make_world
from test_late_result_intake import _audit_rows
from test_request_held_reconcile import _lease_state
from test_s2_lite_intake import attempt_of, intake, states, take_files

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
SENT = 1_795_000_000.0
HOUR = 3600.0
CLEAR_FLAGS = {
    "ambiguous": False,
    "unread": False,
    "unopened_named": False,
    "named_unresolved": False,
    "unfinished": False,
}


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat()


def _subproc_env(tmp_path: Path) -> dict[str, str]:
    data_dir = tmp_path / "muse_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "MIGRATED_FROM.json").write_text("{}", encoding="utf-8")
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("STUDIO_LANE_MODE", "STUDIO_RUNTIME_MANIFEST")
    }
    env["PYTHONPATH"] = str(SRC_DIR)
    env["PYTHONIOENCODING"] = "utf-8"
    env["MUSE_DATA_DIR"] = str(data_dir)
    env["AFP_STATE_DIR"] = str(tmp_path / "afp_state")
    env["MUSE_HALT_FILE"] = str(tmp_path / "muse_halt.json")
    return env


def _crash_killed_world(tmp_path: Path, n: int = 2):
    """Simulate a pool_runner killed after dispatch_receipt + unconfirmed_submissions, BEFORE lane_result.json."""
    w = make_world(tmp_path, n=n)
    assert w.check(*range(n))["go"]
    w.write_ledger([w.attempt(i, "PENDING_SEND") for i in range(n)])

    batch_id = w.request["batch_id"]
    bdir = w.batch_dir()
    (bdir / "render_fingerprints.json").write_text(
        json.dumps({"batch_id": batch_id, "take": 1, "simulate": False, "shots": {}}),
        encoding="utf-8",
    )
    write_dispatch_receipt(
        bdir,
        {
            "schema": "muse_dispatch_receipt/v1",
            "account_id": w.request["account_id"],
            "batch_zip": f"{batch_id}.zip",
            "expected_result_zip": f"{batch_id}_result.zip",
            "submitted_epoch": SENT,
            "submitted_at": _iso(SENT),
            "incarnation_id": "inc-crash-1",
            "chat_url": "",
        },
    )
    entries = [
        {
            "shot_id": s["shot_id"],
            "slot_id": s["slot_id"],
            "request_id": s["request_id"],
            "child_key": s["child_key"],
            "batch_id": batch_id,
            "take": int(s["take_index"]),
            "submitted_at": _iso(SENT),
            "submitted_epoch": SENT,
            "status": "PENDING_SEND",
            "result_eligible": False,
        }
        for s in w.slots
    ]
    lp.write_json_durable(w.job_dir / lp.LEDGER_NAME, {"ttl_min": 120.0, "entries": entries})
    assert not (w.job_dir / lp.LANE_RESULT_NAME).exists()
    return w


class _CrashDiscoverClient:
    muse_url = "https://muse.example.test/"
    account_manager = None

    def __init__(self, *, world=None, result_zip_bytes: bool = False):
        self.world = world
        self.result_zip_bytes = result_zip_bytes
        self.discover_kwargs: list[dict] = []

    async def recover_result_zip(self, account_id, chat_url, expected_result_zip, wait_seconds=60.0):
        return None

    async def discover_result_zip(self, account_id, expected_result_zip, *, max_chats=40, **kw):
        self.discover_kwargs.append({"account_id": account_id, "max_chats": max_chats, **kw})
        out = {
            "path": None,
            "chat_url": "",
            "candidates": 1,
            "scanned": 5,
            "activity_items": 10,
            "matched": [],
            "muse_failure": None,
            "inconclusive": dict(CLEAR_FLAGS),
        }
        if self.result_zip_bytes and self.world is not None:
            zpath = Path(expected_result_zip)
            zpath.parent.mkdir(parents=True, exist_ok=True)
            batch_id = self.world.request["batch_id"]
            with zipfile.ZipFile(zpath, "w") as zf:
                for i, slot in enumerate(self.world.slots):
                    clip_data = f"video-bytes-{slot['slot_id']}".encode() * 64
                    clip_sha = hashlib.sha256(clip_data).hexdigest()
                    zf.writestr(f"{slot['slot_id']}.mp4", clip_data)
                    rec = {
                        "batch_id": batch_id,
                        "shot_id": slot["shot_id"],
                        "slot_id": slot["slot_id"],
                        "request_id": slot["request_id"],
                        "output_file": f"{slot['slot_id']}.mp4",
                        "sha256": clip_sha,
                        "status": "ok",
                    }
                    zf.writestr(f"{slot['slot_id']}_receipt.json", json.dumps(rec))
            out.update(path=zpath, chat_url="https://muse.example.test/chat/recovered1")
        return out


# ---------------------------------------------------------------------- Turbo v4


def test_pool_runner_import_loads_zero_heavy_modules(tmp_path: Path) -> None:
    script = (
        "import json, sys\n"
        "import muse_studio.pool_runner as pr\n"
        "from muse_studio.core.autoprod_orchestrator import AutoprodOrchestrator\n"
        "from muse_studio.core.parallel_pool_engine import ParallelPoolEngine\n"
        "ParallelPoolEngine(sync_ui=False)\n"
        "AutoprodOrchestrator(sync_ui=False)\n"
        "forbidden = ('scipy', 'cv2', 'torch', 'onnxruntime', 'faster_whisper')\n"
        "loaded_forbidden = [m for m in sorted(sys.modules) if any(m == f or m.startswith(f + '.') for f in forbidden)]\n"
        "heavy_core = ('film_qc_engine', 'master_assembler', 'keyframe_composer', 'screenplay_compiler', 'script_ingestor', 'prompt_repair_agent')\n"
        "loaded_core = [m for m in sorted(sys.modules) if any(m.endswith('.' + h) or m == h for h in heavy_core)]\n"
        "print(json.dumps({'forbidden': loaded_forbidden, 'core': loaded_core}))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(REPO_ROOT),
        env=_subproc_env(tmp_path),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    info = json.loads(proc.stdout.strip())
    assert info["forbidden"] == [], f"heavy modules loaded by pool_runner: {info['forbidden']}"
    assert info["core"] == [], f"heavy core modules loaded by pool_runner: {info['core']}"


def test_pep562_lazy_attributes_and_monkeypatch(tmp_path: Path, monkeypatch) -> None:
    from muse_studio.core import autoprod_orchestrator as ao
    from muse_studio.core import parallel_pool_engine as ppe
    from muse_studio.core.film_qc_engine import FilmQCEngine
    from muse_studio.core.keyframe_composer import KeyframeComposer
    from muse_studio.core.master_assembler import MasterAssembler
    from muse_studio.core.prompt_repair_agent import PromptRepairAgent
    from muse_studio.core.screenplay_compiler import ScreenplayCompiler
    from muse_studio.core.script_ingestor import DIRECTOR_PRESETS, ScriptIngestor

    assert ao.FilmQCEngine is FilmQCEngine
    assert ao.MasterAssembler is MasterAssembler
    assert ao.KeyframeComposer is KeyframeComposer
    assert ao.ScreenplayCompiler is ScreenplayCompiler
    assert ao.ScriptIngestor is ScriptIngestor
    assert ao.PromptRepairAgent is PromptRepairAgent
    assert ao.DIRECTOR_PRESETS is DIRECTOR_PRESETS

    assert ppe.FilmQCEngine is FilmQCEngine
    assert ppe.KeyframeComposer is KeyframeComposer
    assert ppe.PromptRepairAgent is PromptRepairAgent

    assert lp.FilmQCEngine is FilmQCEngine

    called = []

    class FakeQC:
        @staticmethod
        def probe_clip(path):
            called.append(Path(path))
            return {"width": 1280, "height": 720, "fps": 24, "duration": 5.0, "codec": "h264", "has_audio": False}, None

    monkeypatch.setattr(lp, "FilmQCEngine", FakeQC)
    clip = tmp_path / "sample.mp4"
    clip.write_bytes(b"mp4")
    res = lp._probe(clip)
    assert called == [clip]
    assert res["probe"]["width"] == 1280 and res["probe_error"] is None


# ---------------------------------------------------------------------- Crash-killed batch recovery


def test_reclassify_without_late_result_still_refuses_missing_lane_result(tmp_path: Path) -> None:
    w = _crash_killed_world(tmp_path)
    with pytest.raises(lp.LaneRefusal) as ei:
        lp.reclassify_job(w.job_dir)
    assert ei.value.code == "RECLASSIFY_NO_RESULT"
    assert not (w.job_dir / lp.LANE_RESULT_NAME).exists()


def test_crash_killed_batch_recovers_result_and_releases_lease(tmp_path: Path) -> None:
    w = _crash_killed_world(tmp_path, n=2)

    first = intake(w)
    assert first["state"] == "AMBIGUOUS", first
    assert states(w) == {
        "shot_01": ("AMBIGUOUS", "LANE_RESULT_MISSING"),
        "shot_02": ("AMBIGUOUS", "LANE_RESULT_MISSING"),
    }
    assert _lease_state(w) == "ACTIVE"

    client = _CrashDiscoverClient(world=w, result_zip_bytes=True)
    rec = asyncio.run(LR.recover_job(w.job_dir, client, discover=True, now=SENT + 600.0))
    assert rec["status"] == "RECOVERED", rec
    assert rec["reclassify"]["prev"] is None
    assert client.discover_kwargs[0]["submitted_epoch"] == SENT
    assert not list(w.job_dir.glob("lane_result.prev-*.json"))

    lane_res = json.loads((w.job_dir / lp.LANE_RESULT_NAME).read_text(encoding="utf-8"))
    assert lane_res["status"] == "COMPLETED" and lane_res["simulate"] is False
    assert [c["custody"] for c in lane_res["children"]] == ["RESULT", "RESULT"]
    assert lane_res["late_result"]["chat_url_source"] == "discovered"

    ledger_entries = json.loads((w.job_dir / lp.LEDGER_NAME).read_text(encoding="utf-8"))["entries"]
    assert [e["status"] for e in ledger_entries] == ["RESOLVED", "RESOLVED"]
    assert len(list(w.job_dir.glob("unconfirmed_submissions.prev-*.json"))) == 1

    out = intake(w, reconcile_late_result=True)
    assert out["ok"] and out["state"] == "REGISTERED", out
    assert states(w) == {
        "shot_01": ("REGISTERED", "RESULT_EXACT_EVIDENCE_LATE"),
        "shot_02": ("REGISTERED", "RESULT_EXACT_EVIDENCE_LATE"),
    }
    assert take_files(w) == ["S1_v1_t1.mp4", "S2_v1_t1.mp4"]
    for i in (0, 1):
        assert attempt_of(w, i)["status"] == "RESOLVED"
        row = w.child_row(i)
        assert row["final"] == 1 and row["outcome"] == "SETTLED" and row["spent"] > 0
    assert len(_audit_rows(w, "RECONCILE_LATE_RESULT")) == 2
    assert _lease_state(w) == "RELEASED"


def test_crash_killed_batch_no_result_abandons_after_two_hours_and_releases_lease(tmp_path: Path) -> None:
    w = _crash_killed_world(tmp_path, n=2)

    first = intake(w)
    assert first["state"] == "AMBIGUOUS", first
    assert states(w) == {
        "shot_01": ("AMBIGUOUS", "LANE_RESULT_MISSING"),
        "shot_02": ("AMBIGUOUS", "LANE_RESULT_MISSING"),
    }

    checked_at = SENT + 3.0 * HOUR
    client = _CrashDiscoverClient(world=w, result_zip_bytes=False)
    rec = asyncio.run(LR.recover_job(w.job_dir, client, discover=True, now=checked_at))
    assert rec["status"] == "NO_RESULT", rec
    assert rec["no_result_record"] == "no_result_check.json"
    assert client.discover_kwargs[0]["submitted_epoch"] == SENT
    assert not (w.job_dir / lp.LANE_RESULT_NAME).exists()

    out = intake(w, reconcile_no_result=True, now=checked_at + 60.0)
    assert out["ok"] and out["state"] == "FAILED", out
    assert states(w) == {
        "shot_01": ("FAILED_TERMINAL", "NO_RESULT_ABANDONED"),
        "shot_02": ("FAILED_TERMINAL", "NO_RESULT_ABANDONED"),
    }
    assert take_files(w) == []
    for i in (0, 1):
        a = attempt_of(w, i)
        assert a["status"] == "RESOLVED" and a["reason"] == "NO_RESULT_ABANDONED"
        row = w.child_row(i)
        assert row["final"] == 1 and row["outcome"] == "SETTLED" and row["spent"] > 0
    assert len(_audit_rows(w, "RECONCILE_NO_RESULT")) == 2
    assert _lease_state(w) == "RELEASED"
    assert not (w.job_dir / lp.LANE_RESULT_NAME).exists()


def test_corrupt_lane_result_is_still_refused_across_recovery_reclassify_and_intake(tmp_path: Path) -> None:
    w = _crash_killed_world(tmp_path, n=2)
    corrupt_path = w.job_dir / lp.LANE_RESULT_NAME
    corrupt_path.write_text("{corrupt", encoding="utf-8")

    checked_at = SENT + 3.0 * HOUR
    (w.job_dir / LR.NO_RESULT_RECORD_NAME).write_text(
        json.dumps(
            {
                "schema": 2,
                "status": "NO_RESULT",
                "batch_id": w.request["batch_id"],
                "account_id": w.request["account_id"],
                "result_zip": f"{w.request['batch_id']}_result.zip",
                "checked_epoch": checked_at,
                "checked_at": _iso(checked_at),
                "chat_url_source": "discovery",
                "conclusive": True,
                "inconclusive": dict(CLEAR_FLAGS),
                "scanned": 5,
                "activity_items": 10,
                "matched_count": 0,
            }
        ),
        encoding="utf-8",
    )

    first = intake(w)
    assert first["state"] == "AMBIGUOUS"
    assert {r for _s, r in states(w).values()} == {"LANE_RESULT_MISSING"}

    client = _CrashDiscoverClient(world=w, result_zip_bytes=True)
    rec = asyncio.run(LR.recover_job(w.job_dir, client, discover=True, now=checked_at))
    assert rec["status"] == "NOT_APPLICABLE", rec
    assert client.discover_kwargs == []
    assert corrupt_path.read_text(encoding="utf-8") == "{corrupt"

    with pytest.raises(lp.LaneRefusal) as ei:
        lp.reclassify_job(
            w.job_dir,
            late_result={
                "result_zip": f"{w.request['batch_id']}_result.zip",
                "result_zip_sha256": "0" * 64,
                "chat_url_source": "discovered",
                "recovered_at": _iso(checked_at),
                "unpack_verified": True,
            },
        )
    assert ei.value.code == "RECLASSIFY_NO_RESULT"

    late_out = intake(w, reconcile_late_result=True)
    assert not late_out["ok"] and late_out["code"] == "RECONCILE_NOT_APPLICABLE", late_out

    no_res_out = intake(w, reconcile_no_result=True, now=checked_at + 60.0)
    assert not no_res_out["ok"] and no_res_out["code"] == "RECONCILE_NOT_APPLICABLE", no_res_out

    assert _lease_state(w) == "ACTIVE"
    assert all(w.child_row(i)["final"] == 0 for i in (0, 1))
    with sqlite3.connect(w.broker.db_path) as conn:
        audits = conn.execute("SELECT action FROM child_audit WHERE lease_key = ? AND action LIKE 'RECONCILE_%'", (w.lease_key,)).fetchall()
    assert audits == []
