from __future__ import annotations

from muse_studio.core.cinematic_camera_v2 import sanitize_heavy_case_bench_setdown
from muse_studio.core.flow_film_bridge import build_flow_cinema_prompt


def test_sanitize_heavy_case_bench_setdown_rewrites_setdown_to_post_placement_stance() -> None:
    raw = "Curtis lowers the walnut hard wooden cello case softly onto the maple workbench right where Esther's lamp shines."
    out = sanitize_heavy_case_bench_setdown(raw, is_insert=False)
    assert "lowers the walnut" not in out
    assert "Curtis stands steady beside the walnut hard wooden cello case resting on the maple workbench." == out

    # Insert shots keep tactile setdown untouched
    assert sanitize_heavy_case_bench_setdown(raw, is_insert=True) == raw


def test_flow_bridge_applies_heavy_case_bench_setdown_guard() -> None:
    bible = {
        "title": "Cello Test",
        "locations": [{"id": "LOC_SHOP", "name": "Luthier Shop", "look_verbatim": "Warm maple luthier shop"}],
        "characters": [
            {"id": "CHAR_CURTIS", "name": "Curtis Cantrell", "look_verbatim": "45-year-old man in canvas work jacket"},
            {"id": "CHAR_ESTHER", "name": "Esther Bramwell", "look_verbatim": "67-year-old woman in oatmeal cardigan"},
        ],
    }
    shot = {
        "shot_id": "SHOT_073_CH04",
        "location": "LOC_SHOP",
        "characters_present": ["CHAR_ESTHER", "CHAR_CURTIS"],
        "primary_character_id": "CHAR_CURTIS",
        "audio_mode": "SILENT_ACTION",
        "framing": "Over-the-Shoulder",
        "action_summary": "Curtis lowers the walnut hard wooden cello case softly onto the maple workbench right where Esther's lamp shines.",
        "blocking": {"in_frame": ["CHAR_ESTHER", "CHAR_CURTIS"]},
    }
    pr = build_flow_cinema_prompt(shot, story_bible=bible)
    assert "lowers the walnut hard wooden cello case" not in pr
    assert "stands steady beside the walnut hard wooden cello case resting on the maple workbench" in pr
