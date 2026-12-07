from __future__ import annotations

from pathlib import Path

from muse_studio.core.screenplay_compiler import ScreenplayCompiler


def _three_char_bible(anchors_dir: Path) -> dict:
    for fn in ("CHAR_PRESTON.png", "CHAR_LILA.png", "CHAR_CURTIS.png"):
        (anchors_dir / fn).write_bytes(b"\x89PNG\r\n\x1a\n")
    return {
        "project_title": "Three Char Coverage",
        "world_rules": {"muse_request_10s": True, "cinema_v2": True, "blocking_v1": True},
        "characters": [
            {
                "id": "CHAR_PRESTON",
                "name": "Preston Whitmore",
                "look_verbatim": "59-year-old white man with silver-temple hair in a tailored navy wool jacket.",
                "axis_gaze": "looking screen-left",
                "anchor_image": "CHAR_PRESTON.png",
            },
            {
                "id": "CHAR_LILA",
                "name": "Lila Cantrell",
                "look_verbatim": "16-year-old Appalachian girl with auburn hair in a charcoal knit cardigan.",
                "axis_gaze": "looking screen-right",
                "anchor_image": "CHAR_LILA.png",
            },
            {
                "id": "CHAR_CURTIS",
                "name": "Curtis Cantrell",
                "look_verbatim": "45-year-old Appalachian luthier with a thick chestnut beard and plaid flannel shirt.",
                "axis_gaze": "looking screen-right",
                "anchor_image": "CHAR_CURTIS.png",
            },
        ],
        "locations": [
            {
                "id": "LOC_BACKSTAGE",
                "name": "Auditorium Backstage",
                "look_verbatim": "Warm timber backstage wing with mahogany stage floor.",
            }
        ],
        "props_ledger": [],
    }


def test_three_character_dialogue_and_silent_shots_preserve_third_character_look_and_anchor(tmp_path: Path) -> None:
    anchors_dir = tmp_path / "assets" / "anchors"
    anchors_dir.mkdir(parents=True)
    bible = _three_char_bible(anchors_dir)

    beats = [
        {
            "beat_id": "B135",
            "chapter_id": "CH07",
            "location": "LOC_BACKSTAGE",
            "framing": "Medium Wide Shot",
            "characters_present": ["CHAR_PRESTON", "CHAR_LILA", "CHAR_CURTIS"],
            "primary_character_id": "CHAR_PRESTON",
            "speaker": "CHAR_PRESTON",
            "addressee": "CHAR_CURTIS",
            "dialogue": "Excuse me, sir. May I have one minute?",
            "action_summary": "Preston stands calmly facing Curtis and Lila.",
            "duration_s": 10,
        },
        {
            "beat_id": "B136",
            "chapter_id": "CH07",
            "location": "LOC_BACKSTAGE",
            "framing": "Medium Wide Shot",
            "characters_present": ["CHAR_PRESTON", "CHAR_LILA", "CHAR_CURTIS"],
            "primary_character_id": "CHAR_CURTIS",
            "action_summary": "Curtis listens steadily beside Lila across from Preston.",
            "duration_s": 8,
        },
    ]

    shots = ScreenplayCompiler.compile_shots(bible, beats, anchors_dir=anchors_dir, strict_bible=False)["shots"]
    dlg_shot, sil_shot = shots

    # 1) Both secondary characters get full look_verbatim in 3-character dialogue AND silent beats!
    assert "auburn hair in a charcoal knit cardigan" in dlg_shot["compiled_prompt"]
    assert "thick chestnut beard and plaid flannel shirt" in dlg_shot["compiled_prompt"]
    assert "silver-temple hair in a tailored navy wool jacket" in sil_shot["compiled_prompt"]
    assert "auburn hair in a charcoal knit cardigan" in sil_shot["compiled_prompt"]

    # 2) Both secondary characters' anchor images are attached in extra_refs!
    dlg_ref_names = {Path(p).name for p in dlg_shot["extra_refs"]}
    assert {"CHAR_LILA.png", "CHAR_CURTIS.png"} <= dlg_ref_names
