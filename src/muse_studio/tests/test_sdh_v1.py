"""SDH sidecar subtitle tests (`world_rules.sdh_v1`, Pack B)."""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path
from typing import List, Tuple

import pytest

from muse_studio.core import sdh_subtitles
from muse_studio.core.delivery_packager import DeliveryPackager
from muse_studio.core.master_assembler import MasterAssembler

FFMPEG = shutil.which("ffmpeg")
_TS_RE = re.compile(r"^(\d{2}):(\d{2}):(\d{2}),(\d{3}) --> (\d{2}):(\d{2}):(\d{2}),(\d{3})$")


def _parse_srt(raw: str) -> List[Tuple[int, float, float, List[str]]]:
    cues: List[Tuple[int, float, float, List[str]]] = []
    for block in re.split(r"\n\s*\n", raw.strip()):
        if not block.strip():
            continue
        lines = block.strip().splitlines()
        idx = int(lines[0].strip())
        m = _TS_RE.match(lines[1].strip())
        assert m is not None, f"bad timestamp line: {lines[1]!r}"
        g = [int(x) for x in m.groups()]
        st = g[0] * 3600 + g[1] * 60 + g[2] + g[3] / 1000.0
        en = g[4] * 3600 + g[5] * 60 + g[6] + g[7] / 1000.0
        cues.append((idx, st, en, lines[2:]))
    return cues


def _clip(path: Path, duration_s: float = 2.4, freq: int = 240) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            FFMPEG, "-y", "-loglevel", "error",
            "-f", "lavfi", "-i", f"testsrc2=size=320x180:rate=24:duration={duration_s:.2f}",
            "-f", "lavfi", "-i", f"sine=frequency={freq}:duration={duration_s:.2f}",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-ar", "48000", "-ac", "2", "-shortest", str(path),
        ],
        check=True,
    )
    return path


def test_sdh_flag_strict_json_true_only():
    assert sdh_subtitles.enabled(None) is False
    assert sdh_subtitles.enabled({}) is False
    assert sdh_subtitles.enabled({"world_rules": {}}) is False
    assert sdh_subtitles.enabled({"world_rules": {"sdh_v1": False}}) is False
    assert sdh_subtitles.enabled({"world_rules": {"sdh_v1": "true"}}) is False
    assert sdh_subtitles.enabled({"world_rules": {"sdh_v1": 1}}) is False
    assert sdh_subtitles.enabled({"world_rules": {"sdh_v1": True}}) is True
    assert DeliveryPackager.sdh_enabled({"world_rules": {"sdh_v1": True}}) is True


def test_sdh_speaker_labels_offscreen_phone_vs_onscreen_single():
    shots = [
        # 1. On-screen single speaker -> NO speaker label in SDH
        {
            "shot_id": "SH01",
            "speaker": "Anna",
            "primary_character_id": "CHAR_ANNA",
            "blocking": {"in_frame": ["CHAR_ANNA"]},
            "text": "Stay close to the porch.",
            "timeline_start_s": 0.0,
            "seg_dur_s": 2.5,
        },
        # 2. Off-screen speaker via blocking (`in_frame` excludes speaker) -> `[ANNA]`
        {
            "shot_id": "SH02",
            "speaker": "Anna",
            "speaker_id": "CHAR_ANNA",
            "primary_character_id": "CHAR_BO",
            "blocking": {"in_frame": ["CHAR_BO"]},
            "text": "Lock the gate behind you.",
            "timeline_start_s": 3.0,
            "seg_dur_s": 2.5,
        },
        # 3. Off-screen phone speaker (`PHONE:<listener>`) -> `[ANNA, ON PHONE]`
        {
            "shot_id": "SH03",
            "speaker": "Anna",
            "primary_character_id": "CHAR_BO",
            "voice_character_id": "CHAR_ANNA",
            "addressee": "PHONE:CHAR_BO",
            "text": "I already called the sheriff.",
            "timeline_start_s": 6.0,
            "seg_dur_s": 2.5,
        },
        # 4. On-screen speaker holding phone in the room (`PHONE:` but speaker IS framed) -> NO phone/offscreen label
        {
            "shot_id": "SH04",
            "speaker": "Bo",
            "primary_character_id": "CHAR_BO",
            "blocking": {"in_frame": ["CHAR_BO"]},
            "addressee": "PHONE:CHAR_ANNA",
            "text": "Tell him to hurry.",
            "timeline_start_s": 9.0,
            "seg_dur_s": 2.5,
        },
    ]
    blocks = DeliveryPackager.build_sdh_entries(shots)
    cues = _parse_srt("\n".join(blocks))
    bodies = [" ".join(lines) for _, _, _, lines in cues]
    assert bodies[0] == "Stay close to the porch."
    assert "[ANNA]" not in bodies[0]
    assert bodies[1] == "[ANNA] Lock the gate behind you."
    assert bodies[2] == "[ANNA, ON PHONE] I already called the sheriff."
    assert bodies[3] == "Tell him to hurry."


def test_sdh_sound_cues_only_in_dialogue_free_gaps():
    shots = [
        # SH01: spoken dialogue covers [0.15, 2.85]; a door slam at 1.2s overlaps dialogue and MUST be suppressed.
        {
            "shot_id": "SH01",
            "speaker": "Anna",
            "text": "Nobody leaves this room until we check the ledger.",
            "action_summary": "Anna slams the door.",
            "timeline_start_s": 0.0,
            "seg_dur_s": 3.0,
        },
        # SH02: silent shot [3.0, 6.0] with door slam + rain ambience -> sound cues emitted in gap.
        {
            "shot_id": "SH02",
            "speaker": None,
            "text": "",
            "action_summary": "Bo slams the door and stands still.",
            "ambient_sound": "steady rain on tin roof, no human voices",
            "timeline_start_s": 3.0,
            "seg_dur_s": 3.5,
        },
    ]
    blocks = DeliveryPackager.build_sdh_entries(shots)
    cues = _parse_srt("\n".join(blocks))
    dlg_cues = [c for c in cues if "ledger" in " ".join(c[3])]
    snd_cues = [c for c in cues if any(lbl in " ".join(c[3]) for lbl in ("[door slams]", "[rain]"))]

    assert len(dlg_cues) == 1
    d_st, d_en = dlg_cues[0][1], dlg_cues[0][2]
    assert {(" ".join(c[3])) for c in snd_cues} == {"[door slams]", "[rain]"}
    # Every sound cue must sit strictly outside the dialogue window (>= 3.0s, no overlap).
    for _, s_st, s_en, lines in snd_cues:
        assert s_st >= d_en + 0.084, f"sound cue {lines} overlapped dialogue ({s_st} vs {d_en})"
        assert s_st >= 3.0


def test_sdh_music_cue_only_at_score_start_and_stop():
    shots = [
        {"shot_id": "SH01", "speaker": None, "text": "", "timeline_start_s": 0.0, "seg_dur_s": 3.0},
        {"shot_id": "SH02", "speaker": None, "text": "", "timeline_start_s": 3.0, "seg_dur_s": 3.0},
        {"shot_id": "SH03", "speaker": None, "text": "", "timeline_start_s": 6.0, "seg_dur_s": 3.0},
    ]
    # Score starts at 0.0 ("tension"), shifts mood at 3.0 ("escalation" -> continuous, NOT a start/stop),
    # and stops into "silence" at 6.0.
    score_segments = [
        (0.0, 3.0, "tension"),
        (3.0, 3.0, "escalation"),
        (6.0, 3.0, "silence"),
    ]
    blocks = DeliveryPackager.build_sdh_entries(
        shots,
        score_segments=score_segments,
        music_mode="score",
        total_duration_s=9.0,
        detect_shot_foley=False,
    )
    cues = _parse_srt("\n".join(blocks))
    music_cues = [(st, en, " ".join(lines)) for _, st, en, lines in cues if "♪" in " ".join(lines)]
    assert len(music_cues) == 2
    assert music_cues[0][2] == "♪ [music starts]"
    assert 0.0 <= music_cues[0][0] < 1.0
    assert music_cues[1][2] == "♪ [music stops]"
    assert 5.9 <= music_cues[1][0] <= 7.0

    # When music_mode == "none", zero ♪ cues are emitted.
    blocks_none = DeliveryPackager.build_sdh_entries(
        shots, score_segments=score_segments, music_mode="none", total_duration_s=9.0, detect_shot_foley=False
    )
    assert all("♪" not in b for b in blocks_none)


def test_sdh_42x2_line_limits_and_minimum_gap_hold():
    long_line = (
        "We checked the southern levee twice before sunrise and the water is already over the lower timber."
    )
    shots = [
        {
            "shot_id": "SH01",
            "speaker": "Margaret",
            "offscreen": True,
            "addressee": "PHONE:CHAR_ELI",
            "text": long_line,
            "timeline_start_s": 0.0,
            "seg_dur_s": 3.0,
        },
        {
            "shot_id": "SH02",
            "speaker": "Eli",
            "text": "Bring the tractor around to the high barn right now and leave the crates.",
            "timeline_start_s": 2.95,  # slight dissolve overlap with SH01
            "seg_dur_s": 3.0,
        },
    ]
    blocks = DeliveryPackager.build_sdh_entries(shots)
    cues = _parse_srt("\n".join(blocks))
    assert len(cues) >= 3
    for i, (idx, st, en, lines) in enumerate(cues):
        assert idx == i + 1
        assert 1 <= len(lines) <= 2
        assert all(len(ln) <= 42 for ln in lines), lines
        assert en >= st + 0.199
        if i > 0:
            prev_en = cues[i - 1][2]
            assert st - prev_en >= 0.084, f"gap violation between cue {i} ({prev_en}) and {i + 1} ({st})"


@pytest.mark.skipif(FFMPEG is None, reason="ffmpeg not available")
def test_assemble_project_sdh_flag_off_vs_on_normal_srt_byte_identical(tmp_path: Path):
    c1 = _clip(tmp_path / "c1.mp4", duration_s=2.4, freq=220)
    c2 = _clip(tmp_path / "c2.mp4", duration_s=2.4, freq=330)
    c3 = _clip(tmp_path / "c3.mp4", duration_s=2.4, freq=440)
    clips = {"SH01": c1, "SH02": c2, "SH03": c3}
    qc = {
        sid: {"metrics": {"trim_window": {"trim_in_s": 0.0, "trim_out_s": 2.2}}}
        for sid in ("SH01", "SH02", "SH03")
    }

    def _bible(flag_val):
        wr = {"audio_policy": "no music"}
        if flag_val is not None:
            wr["sdh_v1"] = flag_val
        return {
            "film_title": "Rain Line",
            "world_rules": wr,
            "characters": [
                {"id": "CHAR_ANNA", "name": "Anna"},
                {"id": "CHAR_BO", "name": "Bo"},
            ],
            "locations": [
                {"id": "LOC_PORCH", "name": "Porch", "ambient_sound": "steady rain on tin roof"},
            ],
        }

    manifest = {
        "shots": [
            {
                "shot_id": "SH01",
                "chapter_id": "CH01",
                "location": "LOC_PORCH",
                "speaker": "Anna",
                "primary_character_id": "CHAR_ANNA",
                "dialogue": "Wait by the steps.",
                "action_summary": "Anna stands on the porch.",
                "audio_mode": "NATIVE_DIALOGUE",
            },
            {
                "shot_id": "SH02",
                "chapter_id": "CH01",
                "location": "LOC_PORCH",
                "speaker": None,
                "dialogue": "",
                "action_summary": "Bo slams the door.",
                "audio_mode": "SILENT_ACTION",
            },
            {
                "shot_id": "SH03",
                "chapter_id": "CH01",
                "location": "LOC_PORCH",
                "speaker": "Anna",
                "primary_character_id": "CHAR_BO",
                "voice_character_id": "CHAR_ANNA",
                "addressee": "PHONE:CHAR_BO",
                "dialogue": "Are you still there?",
                "action_summary": "Bo listens to the phone.",
                "audio_mode": "NATIVE_DIALOGUE",
            },
        ]
    }

    out_off = tmp_path / "off" / "master.mp4"
    rep_off = MasterAssembler.assemble_project(
        manifest, clips, out_off, story_bible=_bible(False), qc_reports=qc,
        work_dir=tmp_path / "off" / "work", enable_film_grain=False,
    )
    assert "sdh_srt" not in rep_off
    assert not out_off.with_suffix(".sdh.srt").exists()

    out_on = tmp_path / "on" / "master.mp4"
    rep_on = MasterAssembler.assemble_project(
        manifest, clips, out_on, story_bible=_bible(True), qc_reports=qc,
        work_dir=tmp_path / "on" / "work", enable_film_grain=False,
    )
    sdh_path = out_on.with_suffix(".sdh.srt")
    assert rep_on["sdh_srt"] == str(sdh_path)
    assert sdh_path.is_file()

    # Normal .srt (and .i18n_template.json / .chapters.txt) stay 100% byte-identical with flag ON and OFF.
    assert out_on.with_suffix(".srt").read_bytes() == out_off.with_suffix(".srt").read_bytes()
    assert out_on.with_suffix(".i18n_template.json").read_bytes() == out_off.with_suffix(".i18n_template.json").read_bytes()
    assert out_on.with_suffix(".chapters.txt").read_bytes() == out_off.with_suffix(".chapters.txt").read_bytes()

    sdh_cues = _parse_srt(sdh_path.read_text(encoding="utf-8"))
    sdh_text = "\n".join(" ".join(lines) for _, _, _, lines in sdh_cues)
    assert "Wait by the steps." in sdh_text
    assert "[ANNA] Wait by the steps." not in sdh_text
    assert "[door slams]" in sdh_text
    assert "[ANNA, ON PHONE] Are you still there?" in sdh_text
    for _, _, _, lines in sdh_cues:
        assert 1 <= len(lines) <= 2
        assert all(len(ln) <= 42 for ln in lines)
