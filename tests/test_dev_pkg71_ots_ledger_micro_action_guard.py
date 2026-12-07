from __future__ import annotations

from muse_studio.core.cinematic_camera_v2 import sanitize_wide_tabletop_micro_action


def test_ots_ledger_micro_action_sanitized_including_until_clause() -> None:
    raw = "Esther slides the open leather shop ledger gently across the oak table until the yellowed 1999 deposit slip faces Preston."
    out = sanitize_wide_tabletop_micro_action(raw, framing="Over-the-Shoulder", is_insert=False)
    assert out == "Esther gestures calmly toward the surface with steady composure."
    assert "deposit slip" not in out
    assert "slides the open leather" not in out

    # Medium Close-up and Insert remain untouched
    assert sanitize_wide_tabletop_micro_action(raw, framing="Medium Close-up", is_insert=False) == raw
    assert sanitize_wide_tabletop_micro_action(raw, framing="Over-the-Shoulder", is_insert=True) == raw
