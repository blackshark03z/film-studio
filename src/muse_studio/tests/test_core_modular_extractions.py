"""Regression tests for `action_sanitizers` and `coverage_auditor` modular extractions."""
from __future__ import annotations

from muse_studio.core import action_sanitizers, cinematic_camera_v2, coverage_auditor
from muse_studio.core.screenplay_compiler import ScreenplayCompiler


def test_action_sanitizers_reexported_identically_from_cinematic_camera_v2() -> None:
    public_symbols = [
        name
        for name in dir(action_sanitizers)
        if not name.startswith("__") and name not in ("Any", "Mapping", "Optional", "Sequence", "re")
    ]
    assert len(public_symbols) >= 40
    for sym in public_symbols:
        assert hasattr(cinematic_camera_v2, sym), f"Missing re-export on cinematic_camera_v2: {sym}"
        assert getattr(cinematic_camera_v2, sym) is getattr(action_sanitizers, sym)


def test_action_sanitizers_core_rewrites() -> None:
    arrived = action_sanitizers.sanitize_t0_arrival_action("David strides out from the kitchen doorway toward Maya.")
    assert "kitchen doorway" not in arrived.lower()
    assert "steps forward steadily" in arrived

    stripped = action_sanitizers.sanitize_crowd_onlooker_lead_in(
        "Outside the panes, a dozen trade students watch as Ken holds the wrench.",
        in_frame_count=2,
    )
    assert stripped == "Ken holds the wrench."


def test_coverage_auditor_matches_screenplay_compiler_delegation() -> None:
    bible = {
        "world_rules": {"addressee_v1": True},
        "must_show": [
            {"what": "brass pocket watch", "chapter_id": "CH01", "keywords": ["pocket watch"]},
            {"what": "cracked ledger seal", "chapter_id": "CH01", "keywords": ["ledger seal"]},
        ],
    }
    shots = [
        {
            "shot_id": "SHOT_001",
            "chapter_id": "CH01",
            "location": "LOC_OFFICE",
            "primary_character_id": "CHAR_A",
            "framing": "Extreme Close-Up",
            "camera_angle": "eye-level",
            "is_multi_person": False,
            "action_summary": "CHAR_A stares at the brass pocket watch.",
        },
        {
            "shot_id": "SHOT_002",
            "chapter_id": "CH01",
            "location": "LOC_OFFICE",
            "primary_character_id": "CHAR_A",
            "framing": "Extreme Close-Up",
            "camera_angle": "eye-level",
            "is_multi_person": False,
            "action_summary": "CHAR_A breathes slowly.",
        },
        {
            "shot_id": "SHOT_003",
            "chapter_id": "CH01",
            "location": "LOC_OFFICE",
            "primary_character_id": "CHAR_A",
            "framing": "Close-Up",
            "camera_angle": "low-angle",
            "is_multi_person": True,
            "in_frame_cast": ["CHAR_A", "CHAR_B"],
            "dialogue": "Where did you hide it?",
            "action_summary": "CHAR_A confronts CHAR_B.",
        },
    ]
    via_compiler = ScreenplayCompiler.audit_coverage(shots, bible)
    via_auditor = coverage_auditor.audit_coverage(
        shots,
        bible,
        match_window_key=ScreenplayCompiler._match_window_key,
        must_show_stopwords=ScreenplayCompiler.MUST_SHOW_STOPWORDS,
    )
    assert via_compiler == via_auditor
    joined = "\n".join(via_compiler)
    assert "JUMP_CUT_30_DEG_WARNING" in joined
    assert "DIALOGUE_MISSING_ADDRESSEE (SHOT_003)" in joined
    assert "Quá 2 shot cận cảnh đặc tả" in joined
    assert "MUST_SHOW_UNCOVERED (CH01): Chưa có shot hiển thị chi tiết 'cracked ledger seal'." in joined
    assert "brass pocket watch" not in joined
