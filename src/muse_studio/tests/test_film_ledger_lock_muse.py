"""A6-H1: every Muse design writer takes the film-ledger lock (lane contract §10 #6, §11) around the write itself.

The lock helper (``core/film_ledger_lock.py``) must not import ``film_pipeline``; its cross-process identity with AFP's
``film_ledger_lock`` is proved in ``tests/test_a6_h1_design_writer_lock.py`` (AFP side), the intake race there too.
"""
from __future__ import annotations

import asyncio
import io
import json
import re
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from muse_studio.core import film_ledger_lock as FL

CORE = Path(FL.__file__).resolve().parent
SRC = CORE.parent


def _hold(film: Path):
    """Hold the film-ledger lock in a background thread until ``release`` is set (a real concurrent holder: its own
    file handle, so it conflicts exactly like another process would)."""
    acquired, release = threading.Event(), threading.Event()

    def run():
        with FL.film_ledger_lock(film):
            acquired.set()
            release.wait(30)

    t = threading.Thread(target=run, daemon=True)
    t.start()
    assert acquired.wait(10)
    return release, t


def _blocks_until_released(film: Path, write):
    """``write()`` run while the lock is held must not finish until the holder lets go, then must finish."""
    release, holder = _hold(film)
    done = threading.Event()
    errors: list[BaseException] = []

    def run():
        try:
            write()
        except BaseException as exc:  # noqa: BLE001 - reported below
            errors.append(exc)
        finally:
            done.set()

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    assert not done.wait(0.5), "the design write did not wait for the film-ledger lock"
    release.set()
    holder.join(10)
    assert done.wait(15), "the design write never finished after the lock was released"
    worker.join(5)
    assert not errors, errors


def test_the_lock_times_out_while_held_and_is_free_afterwards(tmp_path):
    release, holder = _hold(tmp_path)
    with pytest.raises(TimeoutError):
        with FL.film_ledger_lock(tmp_path, timeout_s=0.2):
            pass
    release.set()
    holder.join(10)
    with FL.film_ledger_lock(tmp_path, timeout_s=0.5):
        pass
    assert (tmp_path / ".film_ledger.lock").read_bytes() == b"0"


def test_the_helper_does_not_import_film_pipeline():
    code = ("import sys, muse_studio.core.film_ledger_lock as m;"
            "bad=[k for k in sys.modules if k=='film_pipeline' or k.startswith('film_pipeline.')];"
            "sys.exit(1 if bad else 0)")
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60,
                          env={**__import__("os").environ, "PYTHONPATH": str(SRC.parent)})
    assert proc.returncode == 0, proc.stderr[-300:]
    assert not re.search(r"^\s*(from|import)\s+film_pipeline", Path(FL.__file__).read_text(encoding="utf-8"), re.M)


def test_write_design_bytes_waits_for_the_lock(tmp_path):
    dest = tmp_path / "a.png"
    _blocks_until_released(tmp_path, lambda: FL.write_design_bytes(tmp_path, dest, b"x"))
    assert dest.read_bytes() == b"x"


def test_the_manifest_repair_write_waits_for_the_lock(tmp_path):
    from muse_studio.core import autoprod_orchestrator as ao
    path = tmp_path / "shots_manifest.json"
    _blocks_until_released(tmp_path, lambda: ao._write_design_manifest(path, {"shots": [{"shot_id": "S1"}]}))
    assert json.loads(path.read_text(encoding="utf-8")) == {"shots": [{"shot_id": "S1"}]}


def test_compile_writes_the_manifest_under_the_lock(tmp_path):
    from muse_studio.core.screenplay_compiler import ScreenplayCompiler
    bible = {"characters": [{"id": "A", "name": "Asha", "look_verbatim": "Asha wears an orange jacket.",
                             "anchor_image": "a.png"}],
             "locations": [{"id": "OFFICE", "look_verbatim": "A small room with a walnut desk."}]}
    beats = [{"beat_id": "B1", "chapter_id": "CH01", "speaker": "A", "dialogue": "Wait here.", "location_id": "OFFICE",
              "action_summary": "Asha waits.", "characters_present": ["A"]}]
    (tmp_path / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    (tmp_path / "beats.json").write_text(json.dumps(beats), encoding="utf-8")
    _blocks_until_released(tmp_path, lambda: ScreenplayCompiler.compile_project_dir(tmp_path))
    assert json.loads((tmp_path / "shots_manifest.json").read_text(encoding="utf-8"))["shots"]


def test_turnaround_images_are_written_under_the_lock(tmp_path, monkeypatch):
    from muse_studio.core.keyframe_composer import KeyframeComposer
    monkeypatch.setattr(KeyframeComposer, "verify_keyframe_image", staticmethod(lambda p: (True, [], {})))
    anchors = tmp_path / "assets" / "anchors"
    anchors.mkdir(parents=True)
    src = tmp_path / "src.png"
    src.write_bytes(b"img")
    report = {"rejected": [], "turnarounds_generated": []}
    results = [{"keyframes": {"A_front": {"path": str(src)}}}]
    planned = [SimpleNamespace(kf_id="A_front")]
    (tmp_path / "story_bible.json").write_text("{}", encoding="utf-8")
    _blocks_until_released(tmp_path, lambda: KeyframeComposer.save_character_turnarounds(
        tmp_path / "story_bible.json", {"characters": []}, anchors, planned, results, report))
    assert (anchors / "A_front.png").read_bytes() == b"img" and report["turnarounds_generated"]


def test_upload_ref_writes_under_the_lock(tmp_path, monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi import UploadFile
    from muse_studio import app as studio_app
    monkeypatch.setattr(studio_app, "project_mgr", SimpleNamespace(get_project_dir=lambda pid: tmp_path))
    upload = UploadFile(file=io.BytesIO(b"ref-bytes"), filename="ref.png")
    _blocks_until_released(tmp_path, lambda: asyncio.run(studio_app.upload_ref_image("p1", upload)))
    assert (tmp_path / "refs" / "ref.png").read_bytes() == b"ref-bytes"


# a guard against a NEW unlocked design writer creeping back in: these exact forms were the pre-fix writers
_UNLOCKED_FORMS = [
    (r"dest_p\.write_bytes\(", "a keyframe/anchor/setup image written without the film-ledger lock"),
    (r"target\.write_bytes\(source\.read_bytes\(\)\)", "a turnaround image written without the film-ledger lock"),
    (r"file_path\.write_bytes\(content\)", "an uploaded ref written without the film-ledger lock"),
    (r"json_out\.write_text\(", "the compiled manifest written without the film-ledger lock"),
    (r"_write_json_atomic\(manifest_path", "the manifest written without the film-ledger lock"),
]


def _inside_lock_block(lines, line_no):
    """True when the nearest enclosing statement (first earlier non-blank line with less indentation) of line `line_no`
    is a `with film_ledger_lock(...)` block, walking out through nested if/try/for/while blocks; any other enclosing
    statement (a def, another with) means the write is not under the lock."""
    indent = len(lines[line_no]) - len(lines[line_no].lstrip())
    for prev in reversed(lines[:line_no]):
        if not prev.strip():
            continue
        prev_indent = len(prev) - len(prev.lstrip())
        if prev_indent < indent:
            if "film_ledger_lock(" in prev:
                return True
            if prev.lstrip().startswith(("if ", "else", "elif ", "try", "except", "finally", "for ", "while ")):
                indent = prev_indent   # a nested block inside the lock: keep walking out
                continue
            return False
    return False


def test_no_design_writer_is_left_unlocked():
    offenders = []
    for path in [*CORE.glob("*.py"), SRC / "app.py", SRC / "cli.py"]:
        text = path.read_text(encoding="utf-8")
        for pattern, why in _UNLOCKED_FORMS:
            for m in re.finditer(pattern, text):
                line_no = text.count(chr(10), 0, m.start())
                lines = text.splitlines()
                if _inside_lock_block(lines, line_no):  # the write sits inside the lock's with-block
                    continue
                offenders.append(f"{path.name}:{line_no + 1}: {why}")
    assert not offenders, offenders
