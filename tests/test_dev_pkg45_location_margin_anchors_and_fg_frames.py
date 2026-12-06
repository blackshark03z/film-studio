"""Dev Package #45: Location-aware interior margin anchors, foreground frames, and pavilion/concourse classification.

Prevents:
1. Diner `"tall wooden booth back"` leaking into workshops, welding booths, auditoriums, or courtrooms.
2. Workshop `"workshop beam"` leaking into diners, cafés, auditoriums, or offices on `frame_within_a_frame` shots.
3. Indoor trade pavilion concourses / podiums (`LOC_AWARD_STAGE`: "Trade Pavilion Front Podium & Concourse")
   being misclassified as exterior when their description mentions `"fairgrounds"`.
"""
from __future__ import annotations

from muse_studio.core.cinematic_camera_v2 import (
    interior_fg_frame_for_location,
    interior_margin_anchors_for_location,
    is_exterior_setting,
    plan_cinematic_coverage,
)


def test_pavilion_concourse_podium_is_classified_as_interior() -> None:
    assert (
        is_exterior_setting(
            "LOC_AWARD_STAGE",
            loc_name="Trade Pavilion Front Podium & Concourse",
            loc_desc="Bright front concrete concourse of the Klamath fairgrounds trade pavilion with awards lectern.",
        )
        is False
    )


def test_interior_margin_anchors_and_fg_frames_respect_location_archetype() -> None:
    diner_anchors = interior_margin_anchors_for_location("LOC_DINER_FLOOR", loc_name="Copper Pine Diner Main Floor")
    assert any("booth" in a for a in diner_anchors)
    diner_fg = interior_fg_frame_for_location("LOC_DINER_FLOOR", loc_name="Copper Pine Diner Main Floor")
    assert "workshop beam" not in diner_fg

    aud_anchors = interior_margin_anchors_for_location("LOC_AUDITORIUM", loc_name="Madison County High School Auditorium")
    assert all("booth" not in a for a in aud_anchors)
    aud_fg = interior_fg_frame_for_location("LOC_AUDITORIUM", loc_name="Madison County High School Auditorium")
    assert "workshop beam" not in aud_fg and "booth" not in aud_fg

    shop_anchors = interior_margin_anchors_for_location("LOC_LUTHIER_SHOP", loc_name="Bramwell Luthier Workshop")
    assert all("booth" not in a for a in shop_anchors)
    shop_fg = interior_fg_frame_for_location("LOC_LUTHIER_SHOP", loc_name="Bramwell Luthier Workshop")
    assert "workshop beam" in shop_fg


def test_plan_cinematic_coverage_never_injects_booth_into_auditorium_or_beam_into_diner() -> None:
    bible = {
        "characters": [
            {"id": "CHAR_A", "name": "Alice"},
            {"id": "CHAR_B", "name": "Bob"},
        ],
        "locations": [
            {"id": "LOC_AUDITORIUM", "name": "High School Auditorium"},
            {"id": "LOC_DINER_FLOOR", "name": "Copper Pine Diner Floor"},
        ],
    }
    beats = [
        {
            "beat_id": f"B{i:02d}",
            "scene_id": "SC01",
            "location": "LOC_AUDITORIUM",
            "characters_present": ["CHAR_A", "CHAR_B"],
            "primary_character_id": "CHAR_A" if i % 2 else "CHAR_B",
            "speaker": "CHAR_A" if i % 2 else "CHAR_B",
            "addressee": "CHAR_B" if i % 2 else "CHAR_A",
            "dialogue": f"Line {i} inside the auditorium.",
            "action_summary": "Alice stands near the doorway jamb.",
            "duration_s": 8,
        }
        for i in range(1, 7)
    ] + [
        {
            "beat_id": "B07",
            "scene_id": "SC02",
            "location": "LOC_DINER_FLOOR",
            "characters_present": ["CHAR_A"],
            "primary_character_id": "CHAR_A",
            "speaker": "CHAR_A",
            "dialogue": "Look out the frosted window.",
            "action_summary": "Alice peers past the frosted window mullion.",
            "duration_s": 8,
        }
    ]
    plan_cinematic_coverage(beats, bible=bible)
    for b in beats[:6]:
        blob = f"{b.get('camera_angle') or ''} {b.get('foreground_element') or ''}".lower()
        assert "booth back" not in blob
        assert "workshop beam" not in blob
    b7_blob = f"{beats[6].get('camera_angle') or ''} {beats[6].get('foreground_element') or ''}".lower()
    assert "workshop beam" not in b7_blob
