"""Frozen job inputs are hard-linked, not copied (L60): ``link_or_copy`` and its use in ``prepare_job``.

Scratch data only (tmp_path); nothing is sent and no browser opens."""
from __future__ import annotations

import os
from pathlib import Path

from film_pipeline.production import runtime as RT
from s2_lite_support import make_world, sha


def _src(tmp_path: Path, data: bytes = b"png-bytes" * 100) -> Path:
    src = tmp_path / "src" / "frame.png"
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_bytes(data)
    return src


def test_link_is_used_on_the_same_volume_and_the_bytes_match(tmp_path):
    src = _src(tmp_path)
    dst = tmp_path / "frozen" / "frame.png"
    dst.parent.mkdir()
    assert RT.link_or_copy(src, dst) == "link"
    assert os.path.samefile(src, dst) and sha(dst.read_bytes()) == sha(src.read_bytes())
    assert [p.name for p in dst.parent.iterdir()] == ["frame.png"]   # no temp link left behind


def test_falls_back_to_copy_when_os_link_raises(tmp_path, monkeypatch):
    src = _src(tmp_path)
    dst = tmp_path / "frozen" / "frame.png"
    dst.parent.mkdir()

    def boom(*_a, **_k):
        raise OSError(18, "cross-device link")

    monkeypatch.setattr(RT.os, "link", boom)
    assert RT.link_or_copy(src, dst) == "copy"
    assert not os.path.samefile(src, dst) and dst.read_bytes() == src.read_bytes()
    assert [p.name for p in dst.parent.iterdir()] == ["frame.png"]


def test_an_existing_destination_is_replaced_not_written_in_place(tmp_path):
    src = _src(tmp_path)
    dst = tmp_path / "frozen" / "frame.png"
    dst.parent.mkdir()
    dst.write_bytes(b"stale partial")
    assert RT.link_or_copy(src, dst) == "link"
    assert dst.read_bytes() == src.read_bytes()


def test_a_later_atomic_replace_of_the_source_leaves_the_frozen_file_unchanged(tmp_path):
    src = _src(tmp_path, b"old bytes")
    dst = tmp_path / "frozen" / "frame.png"
    dst.parent.mkdir()
    assert RT.link_or_copy(src, dst) == "link"
    new = src.with_name(".frame.png.tmp")
    new.write_bytes(b"new bytes")
    os.replace(new, src)   # how every source writer swaps a file: a new inode takes the name
    assert src.read_bytes() == b"new bytes" and dst.read_bytes() == b"old bytes"
    assert not os.path.samefile(src, dst)


def test_prepare_job_links_the_frozen_input_and_keeps_the_hash(tmp_path):
    w = make_world(tmp_path)
    frozen = w.film / "takes" / "jobs" / w.job["job_dir"] / "shot_01" / "first_frame__first_frame.png"
    assert frozen.read_bytes() == b"png-bytes"
    assert os.path.samefile(frozen, tmp_path / "first_frame.png")   # one copy on disk for the original and the freeze
    os.replace(_new(tmp_path), tmp_path / "first_frame.png")
    assert frozen.read_bytes() == b"png-bytes"


def _new(tmp_path: Path) -> Path:
    p = tmp_path / ".ff.tmp"
    p.write_bytes(b"changed")
    return p
