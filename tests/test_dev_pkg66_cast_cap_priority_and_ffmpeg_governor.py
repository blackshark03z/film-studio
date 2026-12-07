from __future__ import annotations

import os
from typing import Any

from muse_studio.core.blocking import shot_blocking
from studio_face.cpu_governor import (
    BELOW_NORMAL_PRIORITY_CLASS,
    ffmpeg_governed_cmd,
    run_governed_subprocess,
)


def test_ffmpeg_governed_cmd_injects_filter_and_codec_thread_caps(monkeypatch) -> None:
    monkeypatch.setenv("MUSE_WORKER_THREADS", "2")
    raw = ["ffmpeg", "-y", "-i", "in.wav", "-filter_complex", "[0:a]loudnorm[out]", "-map", "[out]", "out.wav"]
    gov = ffmpeg_governed_cmd(raw)
    assert gov[0] == "ffmpeg"
    assert "-filter_threads" in gov and gov[gov.index("-filter_threads") + 1] == "2"
    assert "-filter_complex_threads" in gov and gov[gov.index("-filter_complex_threads") + 1] == "2"
    assert "-threads" in gov and gov[gov.index("-threads") + 1] == "2"

    # Preserves explicit -threads while still adding -filter_threads
    raw_explicit = ["ffmpeg", "-y", "-i", "a.mp4", "-c:v", "libx264", "-threads", "4", "b.mp4"]
    gov2 = ffmpeg_governed_cmd(raw_explicit)
    assert gov2.count("-threads") == 1
    assert gov2[gov2.index("-threads") + 1] == "4"
    assert "-filter_threads" in gov2

    # Non-ffmpeg or -version stays untouched
    assert ffmpeg_governed_cmd(["ffmpeg", "-version"]) == ["ffmpeg", "-version"]
    assert ffmpeg_governed_cmd(["edge-tts", "--text", "hi"]) == ["edge-tts", "--text", "hi"]


def test_run_governed_subprocess_preserves_monkeypatched_run() -> None:
    seen: list[tuple[Any, dict[str, Any]]] = []

    def fake_run(cmd: Any, **kw: Any) -> str:
        seen.append((cmd, kw))
        return "mocked"

    out = run_governed_subprocess(["ffmpeg", "-y", "-i", "x.mp4", "y.mp4"], run_fn=fake_run, check=True)
    assert out == "mocked"
    assert seen[0][0] == ["ffmpeg", "-y", "-i", "x.mp4", "y.mp4"]
    assert "creationflags" not in seen[0][1]
    assert BELOW_NORMAL_PRIORITY_CLASS == 0x00004000


def test_shot_blocking_cast_cap_keeps_action_named_partner_in_frame() -> None:
    char_map = {
        "CHAR_LILA": {"id": "CHAR_LILA", "name": "Lila Cantrell", "look_verbatim": "16yo girl"},
        "CHAR_CURTIS": {"id": "CHAR_CURTIS", "name": "Curtis Cantrell", "look_verbatim": "45yo man"},
        "CHAR_NAOMI": {"id": "CHAR_NAOMI", "name": "Naomi Brooks", "look_verbatim": "51yo woman"},
        "CHAR_PRESTON": {"id": "CHAR_PRESTON", "name": "Preston Bramwell", "look_verbatim": "59yo man"},
        "CHAR_ESTHER": {"id": "CHAR_ESTHER", "name": "Esther Bramwell", "look_verbatim": "67yo woman"},
    }
    state = {
        "scene": "S14",
        "present": ["CHAR_LILA", "CHAR_CURTIS", "CHAR_NAOMI", "CHAR_PRESTON", "CHAR_ESTHER"],
        "marks": {
            "CHAR_LILA": {"side": "left", "depth": "front"},
            "CHAR_CURTIS": {"side": "right", "depth": "front"},
            "CHAR_NAOMI": {"side": "left", "depth": "mid"},
            "CHAR_PRESTON": {"side": "right", "depth": "mid"},
            "CHAR_ESTHER": {"side": "left", "depth": "back"},
        },
        "moves": {},
    }
    beat = {
        "beat_id": "SHOT_149_CH08",
        "action_summary": (
            "Preston tucks the torn halves neatly back inside his navy portfolio, "
            "glances up at Esther in the aisle, and gestures warmly to the open velvet seat beside him."
        ),
    }
    blk = shot_blocking(
        state,
        beat,
        framing="Wide Shot",
        chars_present=["CHAR_LILA", "CHAR_CURTIS", "CHAR_NAOMI", "CHAR_PRESTON", "CHAR_ESTHER"],
        primary_cid="CHAR_PRESTON",
        char_map=char_map,
        loc={"id": "LOC_AUDITORIUM"},
        cast_cap=3,
    )
    assert "CHAR_PRESTON" in blk["in_frame"]
    assert "CHAR_ESTHER" in blk["in_frame"]
    assert "CHAR_ESTHER" not in blk["off_frame"]
    assert len(blk["in_frame"]) == 3
