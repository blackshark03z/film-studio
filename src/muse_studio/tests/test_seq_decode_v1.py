"""seq_decode_v1: forward-decode sampling returns the same frames as the seek loops (flag OFF = unchanged path)."""
from __future__ import annotations

from pathlib import Path

import pytest

cv2 = pytest.importorskip("cv2")
np = pytest.importorskip("numpy")

from studio_face import face_identity as FI  # noqa: E402
from studio_face import seq_frames as SF  # noqa: E402
from studio_face import take_drift as TD  # noqa: E402


def _clip(path: Path, fps: float, n: int, gop: int = 12) -> Path:
    w = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (160, 96))
    assert w.isOpened()
    rng = np.random.default_rng(7)
    base = rng.integers(0, 255, size=(96, 160, 3), dtype=np.uint8)
    for i in range(n):
        f = np.roll(base, i * 3, axis=1).copy()
        cv2.putText(f, str(i), (5, 60), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (255, 255, 255), 2)
        w.write(f)
    w.release()
    return path


def _same(a, b):
    assert [t for t, _ in a] == [t for t, _ in b]
    for (_, x), (_, y) in zip(a, b):
        assert np.array_equal(x, y)


@pytest.fixture
def clip24(tmp_path):
    return _clip(tmp_path / "c24.mp4", 24.0, 240)


def _both(monkeypatch, fn):
    monkeypatch.delenv(SF.FLAG_ENV, raising=False)
    off = fn()
    monkeypatch.setenv(SF.FLAG_ENV, "1")
    on = fn()
    return off, on


def test_flag_default_off(monkeypatch):
    monkeypatch.delenv(SF.FLAG_ENV, raising=False)
    assert SF.enabled() is False
    monkeypatch.setenv(SF.FLAG_ENV, "0")
    assert SF.enabled() is False
    monkeypatch.setenv(SF.FLAG_ENV, "1")
    assert SF.enabled() is True


def test_face_identity_real_frames_identical(monkeypatch, clip24):
    off, on = _both(monkeypatch, lambda: FI.real_frames(clip24))
    assert len(off) == 20
    _same(off, on)


def test_take_drift_read_frames_identical(monkeypatch, clip24):
    off, on = _both(monkeypatch, lambda: list(TD.read_frames(clip24)))
    assert len(off) == 20
    _same(off, on)


def test_take_drift_selected_times_identical(monkeypatch, clip24):
    times = [0.0, 4.5, 9.5]
    off, on = _both(monkeypatch, lambda: list(TD.read_frames(clip24, times=times)))
    assert [t for t, _ in off] == times
    _same(off, on)


def test_take_drift_non_whole_frame_times_keep_seek_path(monkeypatch, clip24):
    calls = []
    real = SF.frames_at
    monkeypatch.setattr(SF, "frames_at", lambda cap, idx: calls.append(1) or real(cap, idx))
    off, on = _both(monkeypatch, lambda: list(TD.read_frames(clip24, times=[0.01, 2.0])))
    assert calls == []          # 0.01 s is not a whole frame at 24 fps: the seek loop ran
    _same(off, on)


def test_short_clip_and_past_end_times(monkeypatch, tmp_path):
    c = _clip(tmp_path / "short.mp4", 24.0, 30)
    off, on = _both(monkeypatch, lambda: FI.real_frames(c))
    _same(off, on)
    off, on = _both(monkeypatch, lambda: list(TD.read_frames(c, times=[0.0, 1.0, 5.0])))
    _same(off, on)


def test_exact_index():
    assert SF.exact_index(0.5, 24.0) == 12
    assert SF.exact_index(0.25, 24.0) == 6
    assert SF.exact_index(0.01, 24.0) is None
    assert SF.exact_index(-1.0, 24.0) is None
