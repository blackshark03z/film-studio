"""seq_decode_v1 (speed lane, default OFF): read sampled frames with one forward decode instead of one seek per sample.

The take gates (face identity, wardrobe, take drift) sample a 10 s clip every 0.5 s with ``cap.set(POS_*)`` + ``read``.
Each seek makes FFmpeg re-decode from the previous keyframe; on farmer25 takes the seeks alone were 42.6 s of 104.9 s
of QC evaluation over 5 candidates (cProfile, SPEED_LEVERS_20261129.md). A forward ``grab`` over every frame and a
``retrieve`` of only the sampled ones decodes each frame once.

The frames are the same arrays: on Muse takes (24 fps CFR H.264) every seek-read frame equals the frame at that index
of a forward decode (checked over the copied s3 corpus, see the doc). Callers only use this path when each sample maps
to an exact frame index; anything else keeps the seek path. Turn on with ``STUDIO_SEQ_DECODE_V1=1``.
"""
from __future__ import annotations

import os
from typing import Any, Dict, Iterable, Iterator, Sequence, Tuple

FLAG_ENV = "STUDIO_SEQ_DECODE_V1"


def enabled() -> bool:
    return os.environ.get(FLAG_ENV, "").strip() == "1"


def exact_index(t: float, fps: float) -> int | None:
    """The frame index a seek to ``t`` seconds lands on when ``t * fps`` is a whole frame, else None."""
    x = float(t) * float(fps)
    i = round(x)
    return int(i) if abs(x - i) < 1e-6 and i >= 0 else None


def frames_at(cap: Any, indices: Iterable[int]) -> Dict[int, Any]:
    """``{index: BGR frame}`` for each wanted index the opened ``cap`` can decode, reading forward from its current
    position (a freshly opened capture: frame 0). Stops after the largest wanted index or at the end of the stream."""
    want = {int(i) for i in indices if int(i) >= 0}
    out: Dict[int, Any] = {}
    if not want:
        return out
    last = max(want)
    i = 0
    while i <= last:
        if not cap.grab():
            break
        if i in want:
            ok, frame = cap.retrieve()
            if ok:
                out[i] = frame
        i += 1
    return out


def iter_at(cap: Any, indices: Sequence[int]) -> Iterator[Tuple[int, Any]]:
    """Lazily ``(index, frame)`` for each entry of non-decreasing ``indices``, reading forward from frame 0 of a freshly
    opened ``cap``. A repeated index yields a fresh copy of a pristine frame (callers may modify what they get). Stops at
    the first index it cannot decode; the caller decides what to do with the rest."""
    pos = 0
    for n, i in enumerate(indices):
        if n and i == indices[n - 1]:
            yield i, keep.copy()  # noqa: F821 - set on the previous step
            continue
        frame = None
        while pos <= i:
            if not cap.grab():
                return
            if pos == i:
                ok, f = cap.retrieve()
                frame = f if ok else None
            pos += 1
        if frame is None:
            return
        keep = frame.copy() if n + 1 < len(indices) and indices[n + 1] == i else None
        yield i, frame
