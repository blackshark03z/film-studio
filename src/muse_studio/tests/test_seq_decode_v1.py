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
    real_f, real_i = SF.frames_at, SF.iter_at
    monkeypatch.setattr(SF, "frames_at", lambda cap, idx, fps=None: calls.append(1) or real_f(cap, idx, fps))
    monkeypatch.setattr(SF, "iter_at", lambda cap, idx, fps=None: calls.append(1) or real_i(cap, idx, fps))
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


class _FailAt:
    """A capture whose forward grab fails at frame ``bad`` (a corrupt packet); seeks still work."""

    def __init__(self, cap, bad):
        self._cap, self._bad, self._pos = cap, bad, 0

    def grab(self):
        if self._pos == self._bad:
            return False
        self._pos += 1
        return self._cap.grab()

    def __getattr__(self, name):
        return getattr(self._cap, name)


def _run_corrupt(monkeypatch, fn, bad):
    """OFF result on a clean capture; ON result where the first capture's forward grab fails at frame ``bad``."""
    real = cv2.VideoCapture
    opened = []

    def opener(path):
        cap = real(path)
        opened.append(1)
        return _FailAt(cap, bad) if len(opened) == 1 else cap

    monkeypatch.delenv(SF.FLAG_ENV, raising=False)
    off = fn()
    monkeypatch.setenv(SF.FLAG_ENV, "1")
    monkeypatch.setattr(cv2, "VideoCapture", opener)
    on = fn()
    monkeypatch.setattr(cv2, "VideoCapture", real)
    assert len(opened) == 2   # forward pass hit the bad frame, the seek fallback reopened the clip
    return off, on


def test_mid_stream_grab_failure_falls_back_to_seek(monkeypatch, clip24):
    off, on = _run_corrupt(monkeypatch, lambda: FI.real_frames(clip24), bad=26)
    assert len(off) == 20
    _same(off, on)
    off, on = _run_corrupt(monkeypatch, lambda: list(TD.read_frames(clip24)), bad=26)
    assert len(off) == 20
    _same(off, on)


def test_duplicate_times_give_pristine_frames(monkeypatch, clip24):
    def run():
        got = []
        for t, f in TD.read_frames(clip24, times=[1.0, 1.0, 2.0]):
            got.append((t, f.copy()))
            f[0, 0] = (251, 252, 253)   # a caller writing into its frame must not change the next one
        return got
    off, on = _both(monkeypatch, run)
    _same(off, on)


def test_times_iterator_kept_on_fallback(monkeypatch, clip24):
    off, on = _both(monkeypatch, lambda: list(TD.read_frames(clip24, times=iter([0.01, 2.0]))))
    assert [t for t, _ in off] == [0.01, 2.0]
    _same(off, on)


def test_unsorted_times_identical(monkeypatch, clip24):
    off, on = _both(monkeypatch, lambda: list(TD.read_frames(clip24, times=[4.5, 0.5, 9.0])))
    _same(off, on)


def test_lazy_first_sample(monkeypatch, clip24):
    grabs = []
    real = SF.iter_at

    def counting(cap, idx, fps=None):
        class C:
            def grab(self_):
                grabs.append(1)
                return cap.grab()

            def __getattr__(self_, name):
                return getattr(cap, name)
        return real(C(), idx, fps)
    monkeypatch.setenv(SF.FLAG_ENV, "1")
    monkeypatch.setattr(SF, "iter_at", counting)
    gen = TD.read_frames(clip24)
    t, _ = next(gen)
    gen.close()
    assert t == 0.0 and len(grabs) == 1


class _ShiftedPts:
    """A capture whose frame ``at`` reports a presentation time shifted by ``shift_frames`` (a non-CFR clip)."""

    def __init__(self, cap, at, shift_frames, fps=24.0):
        self._cap, self._at, self._shift, self._fps, self._pos = cap, at, shift_frames, fps, -1

    def grab(self):
        ok = self._cap.grab()
        self._pos += 1
        return ok

    def get(self, prop):
        if prop == cv2.CAP_PROP_POS_MSEC and self._pos >= 0:
            extra = self._shift if self._pos >= self._at else 0.0
            return (self._pos + extra) * 1000.0 / self._fps
        return self._cap.get(prop)

    def __getattr__(self, name):
        return getattr(self._cap, name)


@pytest.mark.parametrize("reader", ["face", "drift"])
def test_off_grid_pts_falls_back_to_seek(monkeypatch, clip24, reader):
    real = cv2.VideoCapture
    opened = []

    def opener(path):
        opened.append(1)
        cap = real(path)
        return _ShiftedPts(cap, at=24, shift_frames=0.29) if len(opened) == 1 else cap

    fn = (lambda: FI.real_frames(clip24)) if reader == "face" else (lambda: list(TD.read_frames(clip24)))
    monkeypatch.delenv(SF.FLAG_ENV, raising=False)
    off = fn()
    monkeypatch.setenv(SF.FLAG_ENV, "1")
    monkeypatch.setattr(cv2, "VideoCapture", opener)
    on = fn()
    monkeypatch.setattr(cv2, "VideoCapture", real)
    assert len(opened) == 2   # frame 24 is off the 24 fps grid: forward pass stopped, the seek loop reopened the clip
    _same(off, on)


def test_on_grid_tolerance():
    class C:
        def __init__(self, ms):
            self.ms = ms

        def get(self, prop):
            return self.ms
    assert SF._on_grid(C(1000.0), 24, 24.0)
    assert SF._on_grid(C(1000.0 + 0.2 * 1000 / 24), 24, 24.0)
    assert not SF._on_grid(C(1000.0 + 0.3 * 1000 / 24), 24, 24.0)
    assert SF._on_grid(C(12345.0), 24, None)


def test_times_iterator_not_read_past_the_seek_stop(monkeypatch, tmp_path):
    c = _clip(tmp_path / "four.mp4", 24.0, 96)

    def times():
        yield 0.0
        yield 3.5
        raise AssertionError("read past the seek loop's stop")
    off, on = _both(monkeypatch, lambda: list(TD.read_frames(c, times=times())))
    assert [t for t, _ in off] == [0.0, 3.5]
    _same(off, on)
