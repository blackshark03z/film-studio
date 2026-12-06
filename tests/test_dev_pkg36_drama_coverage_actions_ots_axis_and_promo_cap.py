"""Regression suite for Dev Package #36:
1. `film_pipeline.drama.coverage.CoveragePlanner`:
   - Stamps `ots_foreground` on `ShotAxisRecord` for both `OTS` and `OTS_LISTENER` shots so `check_axis` enforces
     foreground-shoulder side continuity end-to-end.
   - Preserves mid-scene physical action beats AND closing/departure action beats after the final spoken line
     (attaching closing action onto the final `REACTION` / closing shot and merging actions cleanly during `_fit_count`
     `TWO_SHOT` merges) instead of dropping post-opening actions on the floor.
2. `muse_studio.core.delivery_packager.DeliveryPackager`:
   - Bounds `libx264` fallback encode threads (`-threads 2`) and uses `adaptive_worker_cap` for promo pair rendering.
"""
from __future__ import annotations

import inspect

from film_pipeline.drama.axis import AxisBook
from film_pipeline.drama.coverage import CoveragePlanner, SceneTiming
from film_pipeline.drama.script import ScriptElement, ScriptScene
from muse_studio.core.delivery_packager import DeliveryPackager


def test_drama_coverage_planner_preserves_mid_and_closing_departure_actions_and_ots_axis_foreground() -> None:
    scene = ScriptScene(
        scene_id="SC01",
        heading="INT. COPPER PINE DINER - NIGHT",
        setting="INT",
        location="COPPER PINE DINER",
        time_of_day="NIGHT",
        line_no=1,
        elements=[
            ScriptElement(kind="action", text="WANDA wipes the Formica counter as CRAIG stomps snow off his boots.", line_no=2),
            ScriptElement(kind="dialogue", character="CRAIG", text="Open that kitchen door right now.", syllables=8, line_no=3),
            ScriptElement(kind="action", text="WANDA sets the heavy brass key beside the register.", line_no=4),
            ScriptElement(kind="dialogue", character="WANDA", text="Nobody marches back there shouting.", syllables=8, line_no=5),
            ScriptElement(kind="dialogue", character="CRAIG", text="You cannot lock my crew out in twenty below.", syllables=12, line_no=6),
            ScriptElement(kind="action", text="CRAIG turns sharply toward the frosted storm door and steps out.", line_no=7),
        ],
    )
    book = AxisBook.for_pair("SC01", "WANDA", "CRAIG", a_side="LEFT")
    planner = CoveragePlanner(SceneTiming(max_shots=5, elevated_master=True, listener_ots_relief=True))
    unit = planner.plan(scene, book)

    assert unit.timing_problems(planner.timing) == []
    assert unit.axis_problems() == []

    # 1) Opening action on ELEVATED_MASTER:
    assert unit.shots[0].coverage == "ELEVATED_MASTER"
    assert "stomps snow" in unit.shots[0].action

    # 2) Mid-scene action preserved onto WANDA's OTS turn, with ots_foreground = CRAIG:
    ots_shot = unit.shots[1]
    assert ots_shot.coverage == "OTS"
    assert ots_shot.subject == "WANDA"
    assert ots_shot.foreground == "CRAIG"
    assert ots_shot.axis.ots_foreground == "CRAIG"
    assert "heavy brass key" in ots_shot.action

    # 3) Second OTS turn uses OTS_LISTENER relief onto WANDA over CRAIG's shoulder, with ots_foreground = CRAIG:
    ots_relief = unit.shots[2]
    assert ots_relief.coverage == "OTS_LISTENER"
    assert ots_relief.subject == "WANDA"
    assert ots_relief.foreground == "CRAIG"
    assert ots_relief.axis.ots_foreground == "CRAIG"

    # 4) Closing departure action preserved onto the final REACTION shot instead of dropped:
    closing = unit.shots[-1]
    assert closing.coverage == "REACTION"
    assert "frosted storm door and steps out" in closing.action


def test_drama_coverage_fit_count_merges_actions_when_collapsing_middle_shots() -> None:
    scene = ScriptScene(
        scene_id="SC02",
        heading="EXT. PORCH - NIGHT",
        setting="EXT",
        location="PORCH",
        time_of_day="NIGHT",
        line_no=1,
        elements=[
            ScriptElement(kind="action", text="Snow swirls across the porch steps.", line_no=2),
            ScriptElement(kind="dialogue", character="WANDA", text="Stay back.", syllables=3, line_no=3),
            ScriptElement(kind="action", text="CRAIG grips the wooden rail.", line_no=4),
            ScriptElement(kind="dialogue", character="CRAIG", text="Listen to me.", syllables=4, line_no=5),
            ScriptElement(kind="action", text="WANDA lifts the lantern.", line_no=6),
            ScriptElement(kind="dialogue", character="WANDA", text="Not tonight.", syllables=3, line_no=7),
        ],
    )
    book = AxisBook.for_pair("SC02", "WANDA", "CRAIG", a_side="LEFT")
    # max_shots=3 forces the two middle OTS shots to merge into a TWO_SHOT:
    planner = CoveragePlanner(SceneTiming(max_shots=3))
    unit = planner.plan(scene, book)
    assert len(unit.shots) == 3
    mid = unit.shots[1]
    assert mid.coverage == "TWO_SHOT"
    assert "wooden rail" in mid.action and "lifts the lantern" in mid.action


def test_delivery_packager_promo_x264_fallback_bounds_threads_and_uses_adaptive_cap() -> None:
    src = inspect.getsource(DeliveryPackager.build_delivery_kit)
    assert '"-threads", "2"' in src
    assert "adaptive_worker_cap" in src
