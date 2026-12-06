"""Dev Package #42: Native Drama/Flow start_frame arrival/departure continuity, shot actions, and non-lip-sync OTS header."""
from __future__ import annotations

from film_pipeline.drama.axis import AxisBook
from film_pipeline.drama.continuity import ContinuityState
from film_pipeline.drama.coverage import CoveragePlanner, SceneTiming
from film_pipeline.drama.prompt import CharacterBrief, compile_scene_prompt
from film_pipeline.drama.script import parse_fountain


FOUNTAIN_SAMPLE = """INT. REPAIR BENCH - NIGHT

Mara steps in from the rain-slick alley carrying a brass gauge.

MARA
Check the zero mark before you sign it.

THEO
I already measured it twice.

MARA
Measure the shoulder, not the tip.

THEO
Wait a second.

Mara sets the brass gauge down and turns toward the alley door.
"""


def test_drama_start_frame_emits_entry_and_exit_motion_and_omits_empty_exit_in_dump() -> None:
    empty = ContinuityState(positions={"MARA": "at the bench"})
    assert "exit_motion" not in empty.as_dict()

    scenes = parse_fountain(FOUNTAIN_SAMPLE).scenes
    book = AxisBook.for_pair(scenes[0].scene_id, "MARA", "THEO")
    timing = SceneTiming(duration_s=15.0, max_shots=6, min_shot_s=1.8, listener_ots_relief=True)
    unit = CoveragePlanner(timing).plan(scenes[0], book)
    briefs = [
        CharacterBrief(name="MARA", appearance="40yo woman in dark rain jacket", handle="the woman"),
        CharacterBrief(name="THEO", appearance="45yo man in shop apron", handle="the man"),
    ]
    start_st = ContinuityState(entry_motion={"MARA": "steps in from the rain-slick alley doorway"})
    end_st = ContinuityState(
        props={"brass gauge": "resting on the steel bench"},
        exit_motion={"MARA": "turns and steps toward the alley exit"},
    )

    plan_sf = compile_scene_prompt(
        unit,
        characters=briefs,
        setting="Warm overhead bench lamp.",
        start_state=start_st,
        end_state=end_st,
        style="start_frame",
        include_shot_actions=True,
    )
    txt_sf = plan_sf.compiled_text.lower()
    assert "arrival motion:" in txt_sf
    assert "steps in from the rain-slick alley doorway" in txt_sf
    assert "departure motion:" in txt_sf
    assert "turns and steps toward the alley exit" in txt_sf
    # Closing action preserved on final shot by coverage.py flows into Shot k (...) when include_shot_actions=True
    assert "turns toward the alley door" in txt_sf


def test_drama_full_prompt_avoids_contradictory_lipsync_header_on_ots_listener_scenes() -> None:
    scenes = parse_fountain(FOUNTAIN_SAMPLE).scenes
    book = AxisBook.for_pair(scenes[0].scene_id, "MARA", "THEO")
    timing = SceneTiming(duration_s=15.0, max_shots=6, min_shot_s=1.8, listener_ots_relief=True)
    unit = CoveragePlanner(timing).plan(scenes[0], book)
    assert any(s.coverage == "OTS_LISTENER" and s.lines for s in unit.shots)

    briefs = [
        CharacterBrief(name="MARA", appearance="40yo woman in dark rain jacket"),
        CharacterBrief(name="THEO", appearance="45yo man in shop apron"),
    ]
    end_st = ContinuityState(exit_motion={"MARA": "turns toward the alley doorway"})
    plan_full = compile_scene_prompt(
        unit,
        characters=briefs,
        setting="Warm overhead bench lamp.",
        end_state=end_st,
        dialogue_language="English",
        style="full",
    )
    assert "lip-synced:" not in plan_full.compiled_text
    assert "off-lip on OTS listener shots" in plan_full.compiled_text
    assert "Departure motion: MARA turns toward the alley doorway." in plan_full.compiled_text
