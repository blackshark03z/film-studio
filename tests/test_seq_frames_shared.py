"""studio_face.seq_frames on the AFP suite: the shared forward-decode helper (speed lane seq_decode_v1).

Provider-neutral checks with a fake capture (no video file, no cv2): the flag is OFF by default, whole-frame time
mapping, forward reads stop at the end of the stream and at the first frame off the constant-rate grid.
"""
from __future__ import annotations

from studio_face import seq_frames as SF


class _Cap:
    """A fake cv2.VideoCapture: ``n`` frames at ``fps``; frame ``skew_at`` onward reports a shifted pts."""

    def __init__(self, n: int, fps: float = 24.0, skew_at: int | None = None) -> None:
        self.n, self.fps, self.skew_at, self.pos = n, fps, skew_at, -1

    def grab(self) -> bool:
        if self.pos + 1 >= self.n:
            return False
        self.pos += 1
        return True

    def retrieve(self):
        return True, [self.pos]   # a list: iter_at copies repeated frames

    def get(self, prop: int) -> float:
        assert prop == SF.CAP_PROP_POS_MSEC
        ms = self.pos * 1000.0 / self.fps
        return ms + (500.0 if self.skew_at is not None and self.pos >= self.skew_at else 0.0)


def test_flag_default_off(monkeypatch):
    monkeypatch.delenv(SF.FLAG_ENV, raising=False)
    assert SF.enabled() is False
    monkeypatch.setenv(SF.FLAG_ENV, "1")
    assert SF.enabled() is True


def test_exact_index():
    assert SF.exact_index(0.5, 24.0) == 12
    assert SF.exact_index(0.01, 24.0) is None
    assert SF.exact_index(-1.0, 24.0) is None


def test_frames_at_reads_wanted_indices_and_stops_at_end():
    out = SF.frames_at(_Cap(10), [2, 5, 50], fps=24.0)
    assert out == {2: [2], 5: [5]}


def test_frames_at_stops_off_grid():
    out = SF.frames_at(_Cap(20, skew_at=4), [1, 3, 6], fps=24.0)
    assert out == {1: [1], 3: [3]}


def test_iter_at_repeats_and_stops_off_grid():
    got = list(SF.iter_at(_Cap(20, skew_at=4), [1, 1, 3, 6], fps=24.0))
    assert got == [(1, [1]), (1, [1]), (3, [3])]
    assert got[0][1] is not got[1][1]   # a repeated index is a fresh copy
