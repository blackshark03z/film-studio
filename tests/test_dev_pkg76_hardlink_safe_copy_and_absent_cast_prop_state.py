from __future__ import annotations

import os
from pathlib import Path

from muse_studio.cli import _copy_canonical_file
from muse_studio.core.screenplay_compiler import ScreenplayCompiler


def test_copy_canonical_file_handles_same_inode_hardlink_and_breaks_old_hardlink(tmp_path: Path) -> None:
    batch1 = tmp_path / "b1" / "SHOT_006_CH01.mp4"
    batch2 = tmp_path / "b2" / "SHOT_006_CH01.mp4"
    canon = tmp_path / "verified_clips" / "SHOT_006_CH01.mp4"
    batch1.parent.mkdir(parents=True)
    batch2.parent.mkdir(parents=True)
    canon.parent.mkdir(parents=True)

    batch1.write_bytes(b"take-one-bytes")
    batch2.write_bytes(b"take-two-new-bytes")
    os.link(batch1, canon)

    # 1) Same-inode hardlink must NOT raise shutil.SameFileError and returns False
    assert os.path.samefile(batch1, canon)
    assert _copy_canonical_file(batch1, canon) is False
    assert canon.read_bytes() == b"take-one-bytes"

    # 2) Copying a new winning take onto a hardlinked canonical path must unlink first
    # so batch1's original verified bytes are never corrupted!
    assert _copy_canonical_file(batch2, canon) is True
    assert canon.read_bytes() == b"take-two-new-bytes"
    assert batch1.read_bytes() == b"take-one-bytes"
    assert not os.path.samefile(batch1, canon)


def test_match_props_strips_absent_cast_state_from_solo_shot_prop_continuity() -> None:
    bible = {
        "project_title": "Cello Absent Prop State",
        "world_rules": {"muse_request_10s": True, "cinema_v2": True},
        "characters": [
            {
                "id": "CHAR_CURTIS",
                "name": "Curtis Holloway",
                "look_verbatim": "61-year-old Black luthier in a brown canvas shop apron.",
                "axis_gaze": "looking screen-right",
            },
            {
                "id": "CHAR_ESTHER",
                "name": "Esther Bramwell",
                "look_verbatim": "67-year-old Black woman in a forest-green wool coat.",
                "axis_gaze": "looking screen-left",
            },
        ],
        "locations": [
            {
                "id": "LOC_SHOP",
                "name": "Holloway Lutherie Shop",
                "look_verbatim": "Warm maple workshop with wall racks and workbench.",
            }
        ],
        "props_ledger": [
            {
                "id": "PROP_CELLO",
                "name": "Carved Spruce Cello",
                "description": "Amber-varnished carved spruce cello with ebony pegs",
                "keywords": ["cello"],
                "state_tracking": {
                    "CH02": "Esther guides the carved spruce cello into green velvet case",
                },
            },
            {
                "id": "PROP_LEDGER",
                "name": "Conservatory Ledger",
                "description": "Clothbound ledger book",
                "keywords": ["ledger"],
                "state_tracking": {
                    "CH02": "Esther holds the clothbound ledger under her arm",
                },
            },
        ],
    }
    beats = [
        {
            "beat_id": "B039",
            "chapter_id": "CH02",
            "location": "LOC_SHOP",
            "framing": "Medium Shot",
            "characters_present": ["CHAR_CURTIS"],
            "primary_character_id": "CHAR_CURTIS",
            "action_summary": "Curtis stands quietly beside the carved spruce cello.",
            "duration_s": 8,
        }
    ]
    shot = ScreenplayCompiler.compile_shots(bible, beats, strict_bible=False)["shots"][0]
    prompt = shot["compiled_prompt"]

    # Cello was explicitly mentioned in Curtis's beat -> keep physical Prop detail, drop Esther's state!
    assert "esther" not in prompt.lower()
    assert "amber-varnished carved spruce cello" in prompt.lower()
    # Ledger was NOT mentioned in beat and its CH02 state belongs to absent Esther -> skipped completely!
    assert "clothbound ledger" not in prompt.lower()
