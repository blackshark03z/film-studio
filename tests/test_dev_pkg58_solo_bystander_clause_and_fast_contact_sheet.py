from __future__ import annotations

import subprocess
from pathlib import Path
from PIL import Image

from muse_studio.core.cinematic_camera_v2 import sanitize_solo_unnamed_bystanders
from muse_studio.core.delivery_packager import DeliveryPackager
from muse_studio.core.flow_film_bridge import build_flow_cinema_prompt
from muse_studio.core.screenplay_compiler import ScreenplayCompiler


def test_sanitize_solo_unnamed_bystanders_strips_trailing_extra_person_clause() -> None:
    raw = "Micah halts gently beside Booth Seven's open red curtain, where the runner-up looks up surprised from his metal rod case."
    solo_out = sanitize_solo_unnamed_bystanders(raw, in_frame_ids=["CHAR_MICAH"])
    assert solo_out == "Micah halts gently beside Booth Seven's open red curtain."

    # Multi-person frame preserves full clause
    multi_out = sanitize_solo_unnamed_bystanders(raw, in_frame_ids=["CHAR_MICAH", "CHAR_COLTON"])
    assert multi_out == raw

    # Arrival frame preserves full clause
    arr_out = sanitize_solo_unnamed_bystanders(raw, in_frame_ids=["CHAR_MICAH"], has_enter=True)
    assert arr_out == raw


def test_muse_and_flow_strip_solo_unnamed_bystanders() -> None:
    bible = {
        "title": "Weld Test",
        "world_rules": {"cinematic_camera_v2": True, "blocking_v1": True},
        "locations": [
            {
                "id": "LOC_FLOOR",
                "name": "Weld Floor",
                "look_verbatim": "industrial welding bay with red flame-retardant curtains",
                "ambient_sound": "quiet shop hum",
            }
        ],
        "characters": [
            {
                "id": "CHAR_MICAH",
                "name": "Micah Torres",
                "anchor_image": "CHAR_MICAH.png",
                "look_verbatim": "17-year-old Mexican-American teen wearing a slate-gray welding jacket",
                "voice_profile": "calm steady tenor",
            }
        ],
        "props_ledger": [],
    }
    raw_act = "Micah halts gently beside Booth Seven's open red curtain, where the runner-up looks up surprised from his metal rod case."
    beats = [
        {
            "beat_id": "B01",
            "chapter_id": "CH06",
            "location": "LOC_FLOOR",
            "characters_present": ["CHAR_MICAH"],
            "primary_character_id": "CHAR_MICAH",
            "speaker": "CHAR_MICAH",
            "dialogue": "Hey. Saw your hood lens crack pass two.",
            "framing": "Medium Wide Shot",
            "action_summary": raw_act,
        }
    ]
    compiled = ScreenplayCompiler.compile_shots(bible, beats)
    s0 = compiled["shots"][0]
    assert "runner-up" not in s0["compiled_prompt"].lower()
    assert "halts gently beside booth seven's open red curtain" in s0["compiled_prompt"].lower()

    flow_pr = build_flow_cinema_prompt(
        {
            "shot_id": "SHOT_140_CH06",
            "location": "LOC_FLOOR",
            "characters_present": ["CHAR_MICAH"],
            "primary_character_id": "CHAR_MICAH",
            "audio_mode": "NATIVE_DIALOGUE",
            "speaker_id": "CHAR_MICAH",
            "dialogue": "Hey. Saw your hood lens crack pass two.",
            "framing": "Medium Wide Shot",
            "action_summary": raw_act,
            "blocking": {"in_frame": ["CHAR_MICAH"]},
        },
        story_bible=bible,
    )
    assert "runner-up" not in flow_pr.lower()


def test_build_overview_contact_sheet_produces_bounded_1280px_jpeg(tmp_path: Path) -> None:
    mp4 = tmp_path / "sample.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=navy:s=640x360:d=4",
            "-r",
            "24",
            "-g",
            "24",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(mp4),
        ],
        check=True,
    )
    out_jpg = tmp_path / "overview.jpg"
    res = DeliveryPackager.build_overview_contact_sheet(mp4, out_jpg, cols=3, rows=2, max_width=960, keyframes_only=False)
    assert res.is_file()
    with Image.open(res) as im:
        w, h = im.size
    assert 0 < w <= 960
    assert h > 0
