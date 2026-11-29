"""qc_key_content_v1 (STUDIO_QC_KEY_CONTENT_V1, default OFF): the QC cache key sees ref files by basename + content,
not by directory, so a manifest path rewrite to byte-identical files reuses the cached verdict."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tests"))

from muse_studio import cli as CLI  # noqa: E402

FLAG = CLI.QC_KEY_CONTENT_ENV


def _shot(ff: Path, ref: Path, **extra):
    return {"shot_id": "S1", "first_frame_path": str(ff), "extra_refs": [str(ref)], "blocking": "A left", **extra}


def _files(root: Path, name="KF_S1.png", ref_name="REF_A.png", data=b"kf", ref_data=b"ref"):
    root.mkdir(parents=True, exist_ok=True)
    ff, ref = root / name, root / ref_name
    ff.write_bytes(data)
    ref.write_bytes(ref_data)
    return ff, ref


def _key(shot):
    return CLI._qc_cache_key("clipsha", shot, "fp", 3.0)


def test_flag_off_key_is_unchanged(tmp_path, monkeypatch):
    monkeypatch.delenv(FLAG, raising=False)
    ff, ref = _files(tmp_path / "a")
    shot = _shot(ff, ref)
    import hashlib
    import json
    payload = {"engine": CLI.QC_ENGINE_VERSION, "clip_sha256": "clipsha", "shot": shot,
               "render_fingerprint": "fp", "min_duration_s": 3.0}
    old = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
                         .encode("utf-8")).hexdigest()
    assert _key(shot) == old
    monkeypatch.setenv(FLAG, "0")
    assert _key(shot) == old
    ff2, ref2 = _files(tmp_path / "b")
    assert _key(_shot(ff2, ref2)) != old  # OFF: a path rewrite still misses


def test_flag_on_same_bytes_new_dir_same_key(tmp_path, monkeypatch):
    monkeypatch.setenv(FLAG, "1")
    a = _shot(*_files(tmp_path / "a"))
    b = _shot(*_files(tmp_path / "moved" / "b"))
    assert _key(a) == _key(b)


def test_flag_on_key_differs_from_flag_off(tmp_path, monkeypatch):
    shot = _shot(*_files(tmp_path / "a"))
    monkeypatch.delenv(FLAG, raising=False)
    off = _key(shot)
    monkeypatch.setenv(FLAG, "1")
    assert _key(shot) != off


def test_flag_on_byte_change_misses(tmp_path, monkeypatch):
    monkeypatch.setenv(FLAG, "1")
    a = _shot(*_files(tmp_path / "a"))
    assert _key(a) != _key(_shot(*_files(tmp_path / "b", data=b"kf2")))
    assert _key(a) != _key(_shot(*_files(tmp_path / "c", ref_data=b"ref2")))


def test_flag_on_in_place_rewrite_misses(tmp_path, monkeypatch):
    monkeypatch.setenv(FLAG, "1")
    ff, ref = _files(tmp_path / "a")
    k1 = _key(_shot(ff, ref))
    ff.write_bytes(b"kf-changed-size")
    assert _key(_shot(ff, ref)) != k1


def test_flag_on_other_field_change_misses(tmp_path, monkeypatch):
    monkeypatch.setenv(FLAG, "1")
    ff, ref = _files(tmp_path / "a")
    assert _key(_shot(ff, ref)) != _key(_shot(ff, ref, blocking="A right"))


def test_flag_on_basename_change_misses(tmp_path, monkeypatch):
    monkeypatch.setenv(FLAG, "1")
    a = _shot(*_files(tmp_path / "a"))
    assert _key(a) != _key(_shot(*_files(tmp_path / "b", name="KF_S1_v2.png")))


def test_flag_on_missing_file_keeps_the_path_string(tmp_path, monkeypatch):
    monkeypatch.setenv(FLAG, "1")
    ff, ref = _files(tmp_path / "a")
    gone_a, gone_b = tmp_path / "x" / "KF_S1.png", tmp_path / "y" / "KF_S1.png"
    assert CLI._qc_key_shot(str(gone_a)) == str(gone_a)
    assert _key(_shot(gone_a, ref)) != _key(_shot(gone_b, ref))  # missing: directory still matters


def test_flag_on_relative_and_non_path_strings_unchanged(tmp_path, monkeypatch):
    monkeypatch.setenv(FLAG, "1")
    for s in ("assets/KF_S1.png", "A left / B right", "plain"):
        assert CLI._qc_key_shot(s) == s
    assert CLI._qc_key_shot(str(tmp_path)) == str(tmp_path)  # a directory is not a file


def test_flag_on_does_not_mutate_the_shot(tmp_path, monkeypatch):
    monkeypatch.setenv(FLAG, "1")
    shot = _shot(*_files(tmp_path / "a"))
    before = repr(shot)
    _key(shot)
    assert repr(shot) == before


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
