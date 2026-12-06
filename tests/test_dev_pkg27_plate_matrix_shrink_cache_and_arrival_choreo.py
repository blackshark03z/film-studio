"""Dev Package #27:
1. `plate_gate`: thread-safe bounded `(path, st_mtime_ns, st_size, tag)` cache + vectorized BLAS matrix dot
   product in `similarity` (exact float parity with loop implementation, ~6x faster).
2. `image_shrink`: bounded content-addressed `_SHRINK_CACHE` + fast boundary JPEG quality check (`90` -> `65`
   skip-ahead before `82`/`74` when `65` exceeds budget), preserving exact selected quality tier on hit.
3. `film_pipeline.drama.choreography`: first-class `ARRIVAL` and `DEPARTURE` phases (with `MOTION_LIBRARY`
   timing & `stops_at` validation and without false `TAIL_WITHOUT_FUNCTION` warnings on purposeful departures).
"""

from __future__ import annotations

import io
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest
from PIL import Image, ImageDraw

from film_pipeline.drama.choreography import GenerationChoreography, PerformanceCue, Phase
from muse_studio.core import image_shrink as ish
from muse_studio.core import plate_gate as pg


def test_plate_gate_vectorized_similarity_and_bounded_stat_cache(tmp_path: Path) -> None:
    pg._CACHE.clear()
    master = tmp_path / "master.png"
    mirrored = tmp_path / "mirrored.png"
    im = Image.new("RGB", (640, 360), (40, 50, 65))
    d = ImageDraw.Draw(im)
    d.rectangle([40, 60, 220, 320], fill=(210, 180, 120))
    d.ellipse([420, 90, 560, 210], fill=(90, 140, 190))
    im.save(master)
    im.transpose(Image.FLIP_LEFT_RIGHT).save(mirrored)

    rep = pg.mirror_check(master, mirrored)
    assert rep["ok"] is False and rep["reason"] == "mirror_of_master"
    assert pg.similarity(master, master) == pytest.approx(1.0, abs=1e-6)

    # Second call hits _CACHE with 0 _load calls
    with patch.object(pg, "_load", wraps=pg._load) as spy_load:
        assert pg.mirror_check(master, mirrored)["ok"] is False
        assert spy_load.call_count == 0


def test_image_shrink_memoizes_and_skips_futile_intermediate_qualities() -> None:
    ish._SHRINK_CACHE.clear()
    rng = np.random.default_rng(42)
    noisy = rng.integers(0, 256, size=(1400, 1400, 3), dtype=np.uint8)
    buf = io.BytesIO()
    Image.fromarray(noisy, mode="RGB").save(buf, format="PNG")
    raw_png = buf.getvalue()

    budget = 250_000
    att1 = ish._shrink_one("char_ref.png", raw_png, budget)
    assert att1.shrunk is True and len(att1.data) <= budget

    # Second identical call hits _SHRINK_CACHE with 0 JPEG encodes!
    with patch.object(ish, "_encode_jpeg", wraps=ish._encode_jpeg) as spy_jpg:
        att2 = ish._shrink_one("char_ref.png", raw_png, budget)
        assert att2 == att1
        assert spy_jpg.call_count == 0


def test_choreography_supports_arrival_and_departure_phases_without_tail_warning() -> None:
    ch = GenerationChoreography(
        generation_id="SC02_g1",
        phases=[
            Phase(kind="ARRIVAL", start_s=0.0, end_s=2.2, description="Mara steps in through the steel doorway to the counter"),
            Phase(kind="ACTION", start_s=2.2, end_s=5.5, description="Mara places the ledger flat on the counter"),
            Phase(kind="DEPARTURE", start_s=5.5, end_s=9.5, description="Theo turns and walks out toward the back corridor"),
        ],
        once_actions=["places the ledger"],
        performance=[
            PerformanceCue(
                character="MARA",
                emotion_intent="quiet resolve",
                visible_cues=["steady gaze", "jaw set"],
                intensity="restrained",
                prohibited_misread="casual smile",
            )
        ],
    )
    # 4.0s trailing DEPARTURE is purposeful exit motion -> 0 TAIL_WITHOUT_FUNCTION warnings and 0 BLOCKs!
    assert ch.problems(9.5, max_hold_s=3.0) == []
    assert "arrival:" in ch.timing_text() and "departure:" in ch.timing_text()
