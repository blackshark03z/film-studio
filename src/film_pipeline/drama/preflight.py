"""Gate 3 — fail-closed preflight before a drama scene is sent to Dola.

Aggregates the P0 checks; any BLOCK means the scene is not dispatched.
Rules come from the 2026-10-31 handoff (section 5); ``(*)`` limits are
assumptions to re-measure on the first test scene.

``reference_mode="TEXT_ONLY"`` is the no-reference route (a provider that
blocks reference faces): reference checks are skipped, and every character
in frame must instead carry an approved ``CharacterLook`` whose text is in
the prompt. ``generation_index`` > 1 requires a ``GenerationHandoff`` from
the previous generation of the same scene.
"""
from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import Field

from ..core import ContractModel
from .bible import CharacterLook, CharacterReferenceSet
from .continuity import ContinuityState, GenerationHandoff
from .coverage import SceneTiming, SceneUnit
from .choreography import GenerationChoreography
from .feasibility import (FeasibilityLimits, check_cross_cut, check_repetition,
                          check_scene)
from .prompt import SECTION_ORDER, ScenePromptPlan
from .scene_bible import (LocationLook, SceneOccupancy,
                          check_environment)
from .script import ScriptScene
from .storyboard import StoryboardGate

# scene state carried across the cut between two scenes
CONTINUITY_KEYS = ("positions", "props", "looks", "lighting", "time_of_day")


class PreflightLimits(ContractModel):
    max_prompt_words: int = 120          # (*)
    # "Ends with <prop> <state>, held to the last frame." (P13-03); off only for films shipped before it (bytes frozen)
    end_state_in_prompt: bool = True
    # "full" re-describes looks and set (text-only routes and films shipped before P13-04);
    # "start_frame" prompts motion only, the start image carries looks and set
    prompt_style: Literal["full", "start_frame"] = "start_frame"
    # rate each shot GREEN/AMBER/RED for the video model (generability.py); off only for films shipped before P15-01
    generability: bool = True
    # interaction.py: addressees, listener anchors, actor marks/blocking and gaze targets; opt-in (films before P16-02)
    interaction_contract: bool = False
    # scenes whose VIDEO prompt says an off-screen listener stays fully out of frame and, for a shot without dialogue,
    # "No one speaks." (film07 pilot rejects). Listed per scene so scenes with accepted takes keep their prompt hash.
    safeguard_scenes: list[str] = Field(default_factory=list)
    # scenes whose single with an off-frame listener says the eyes stay well clear of the lens and the listener's
    # edge shows only the room (film08 SC02: "just past the lens" gave lens stares and the listener's head at the
    # edge). Per scene for the same reason as safeguard_scenes; a generation id (e.g. "SC02_g11") restages one shot.
    clear_eyeline_scenes: list[str] = Field(default_factory=list)
    # clear-eyeline singles that do NOT say where the off-frame listener stands: the placement phrase and the
    # "stays fully out of frame" safeguard become "Only X is in frame; the frame-Y edge shows only the room."
    # (film08 SC02: 3 of 7 HOLLIS singles still drew ELI at the frame-right edge; every one of those prompts named
    # where ELI stood, which reads to the video model as something to show). Scene or generation ids, as above.
    listener_unplaced_scenes: list[str] = Field(default_factory=list)
    # object-gaze shots set neutral lateral eyeline ("none") when True; False preserves pre-200a34b accepted hashes
    object_gaze_neutral_eyeline: bool = False
    # clear-eyeline singles whose VIDEO prompt removes every off-frame character name/handle (to stop DiT
    # cross-attention from pulling the off-screen listener into the frame edge); start stills stay unchanged.
    de_personify_off_frame: list[str] = Field(default_factory=list)
    # multi-actor shots with prop actions: replace ambiguous "No touching." with "Nobody touches another person."
    interperson_no_touch_ids: list[str] = Field(default_factory=list)
    # off-frame protection: behaves as if every scene id of the film were listed in safeguard_scenes, clear_eyeline_scenes,
    # listener_unplaced_scenes, de_personify_off_frame and interperson_no_touch_ids and object_gaze_neutral_eyeline were true,
    # and a single-person prompt that still names an off-frame character is a CROSS_ATTENTION_LEAK blocker (2026-11-19).
    # None = follow film.json defaults_version (>= 2 is on); an explicit value wins. Expanded once by PreprodSection.
    offframe_protection: bool | None = None
    timing: SceneTiming = Field(default_factory=SceneTiming)
    feasibility: FeasibilityLimits = Field(default_factory=FeasibilityLimits)


def expand_offframe_protection(limits: PreflightLimits, scene_ids: list[str]) -> PreflightLimits:
    """`limits` with off-frame protection spelled out: every scene id added to each opt-in list (existing entries and
    their order kept) and `object_gaze_neutral_eyeline` on. Idempotent."""
    def add(existing: list[str]) -> list[str]:
        return [*existing, *(s for s in scene_ids if s not in existing)]

    return limits.model_copy(update={
        "offframe_protection": True, "object_gaze_neutral_eyeline": True,
        "safeguard_scenes": add(limits.safeguard_scenes), "clear_eyeline_scenes": add(limits.clear_eyeline_scenes),
        "listener_unplaced_scenes": add(limits.listener_unplaced_scenes),
        "de_personify_off_frame": add(limits.de_personify_off_frame),
        "interperson_no_touch_ids": add(limits.interperson_no_touch_ids)})


class PreflightIssue(ContractModel):
    check: str
    severity: Literal["BLOCK", "WARN"]
    detail: str


class PreflightReport(ContractModel):
    scene_id: str
    issues: list[PreflightIssue] = Field(default_factory=list)

    @property
    def verdict(self) -> Literal["PASS", "BLOCKED"]:
        return "BLOCKED" if any(i.severity == "BLOCK"
                                for i in self.issues) else "PASS"


def preflight_scene(*, scene: ScriptScene, unit: SceneUnit,
                    prompt: ScenePromptPlan,
                    reference_sets: list[CharacterReferenceSet],
                    reference_root: Path,
                    storyboard: StoryboardGate,
                    known_characters: list[str],
                    previous_end_state: dict | ContinuityState | None = None,
                    start_state: dict | ContinuityState | None = None,
                    limits: PreflightLimits | None = None,
                    reference_mode: Literal["IMAGE", "TEXT_ONLY"] = "IMAGE",
                    looks: list[CharacterLook] | None = None,
                    generation_index: int = 1,
                    handoff: GenerationHandoff | None = None,
                    location: LocationLook | None = None,
                    occupancy: SceneOccupancy | None = None,
                    choreography: GenerationChoreography | None = None
                    ) -> PreflightReport:
    limits = limits or PreflightLimits()
    report = PreflightReport(scene_id=scene.scene_id)
    start_frame = limits.prompt_style == "start_frame"

    def add(check: str, detail: str, severity: str = "BLOCK") -> None:
        report.issues.append(PreflightIssue(check=check, detail=detail,
                                            severity=severity))  # type: ignore[arg-type]

    if unit.scene_id != scene.scene_id or prompt.scene_id != scene.scene_id:
        add("SCENE_MISMATCH", "script scene, scene unit and prompt disagree")
    issues, _ = check_scene(scene, known_characters=known_characters,
                            limits=limits.feasibility)
    for issue in issues:
        add(f"FEASIBILITY:{issue.rule}", issue.detail, issue.severity)
    for problem in unit.axis_problems():
        add("AXIS", problem)
    for problem in unit.timing_problems(limits.timing):
        add("TIMING", problem)
    by_name = {r.name: r for r in reference_sets}
    in_frame = {c for s in unit.shots for c in s.axis.visible}
    if reference_mode == "IMAGE":
        # every character in frame needs an approved, hash-verified reference
        for name in sorted(in_frame):
            ref_set = by_name.get(name)
            if ref_set is None:
                add("REFERENCE", f"{name}: no reference set")
                continue
            for problem in ref_set.problems(reference_root):
                add("REFERENCE", problem)
        attached = {a["character"] for a in prompt.reference_attachments}
        for name in sorted(in_frame - attached):
            add("REFERENCE", f"{name}: reference not attached to the prompt")
    elif prompt.reference_attachments:
        add("REFERENCE", "TEXT_ONLY route but the prompt attaches references")
    # locked looks: required on the text-only route, checked when given.
    # A character named by the start state is described to the model even
    # when the storyboard keeps them out of frame, so they need a look too
    # (film01 SC03_g2: an unnamed officer replaced DOYLE).
    look_by_name = {lk.character: lk for lk in looks or []}
    stated = set()
    if isinstance(start_state, ContinuityState):
        stated = set(start_state.positions) | set(start_state.looks)
    elif isinstance(start_state, dict):
        stated = set(start_state.get("positions") or {}) | \
            set(start_state.get("looks") or {})
    if looks is not None or reference_mode == "TEXT_ONLY":
        cast_text = prompt.sections.get("characters", "")
        for name in sorted(in_frame | stated):
            look = look_by_name.get(name)
            if look is None:
                add("LOOK", f"{name}: no locked look")
                continue
            for problem in look.problems():
                add("LOOK", problem)
            if not start_frame and look.text not in cast_text:
                add("LOOK", f"{name}: prompt does not carry the locked look "
                            f"text for {look.look_id}")
            ref_set = by_name.get(name)
            if reference_mode == "IMAGE" and ref_set is not None and                     ref_set.look_id != look.look_id:
                add("LOOK", f"{name}: reference shows {ref_set.look_id}, "
                            f"look is {look.look_id}")
    if location is not None:
        setting_text = prompt.sections.get("setting", "")
        for problem in location.problems():
            add("LOCATION", problem)
        if not start_frame and location.text not in setting_text:
            add("LOCATION", f"prompt does not carry the locked location "
                            f"text for {location.look_id}")
        for issue in check_environment(scene, location, [setting_text]):
            add(issue.check, issue.detail, issue.severity)
        if isinstance(start_state, ContinuityState) and                 start_state.location and                 start_state.location != location.look_id:
            add("LOCATION", f"start state is at {start_state.location!r}, "
                            f"location is {location.look_id}")
    if occupancy is not None:
        here = occupancy.present_at(generation_index)
        named = set(in_frame) | stated
        for name in sorted(named - here):
            where = "in frame" if name in in_frame else "named"
            add("OCCUPANCY", f"{name} is {where} but not present in the "
                             f"scene at generation {generation_index}")
        for problem in occupancy.problems():
            add("OCCUPANCY", problem)
        entering_now = {
            ev.character
            for ev in occupancy.events
            if ev.kind == "ENTER" and ev.generation_index == generation_index and ev.character in in_frame
        }
        if entering_now and choreography is not None:
            entry_map = (
                start_state.entry_motion
                if isinstance(start_state, ContinuityState)
                else (start_state.get("entry_motion") or {})
                if isinstance(start_state, dict)
                else {}
            )
            has_arrival_phase = any(
                p.kind == "ARRIVAL"
                or p.motion == "walk_across_room"
                or any(w in p.description.lower() for w in ("enter", "step", "walk", "approach", "arrive"))
                for p in choreography.phases
            )
            for who in sorted(entering_now):
                if not has_arrival_phase and not (isinstance(entry_map, dict) and entry_map.get(who)):
                    add(
                        "UNMOTIVATED_ARRIVAL",
                        f"{who} enters at generation {generation_index} with no ARRIVAL choreography or entry_motion",
                        "WARN",
                    )
    if choreography is not None:
        for issue in choreography.problems(unit.duration_s):
            add(issue.check, issue.detail, issue.severity)
        loop_text = " ".join([prompt.sections.get("shots", ""),
                              prompt.sections.get("setting", "")])
        for issue in check_repetition(loop_text, scene.scene_id):
            add(f"FEASIBILITY:{issue.rule}", issue.detail, issue.severity)
        for cue in choreography.performance:
            if cue.character not in known_characters:
                add("PERFORMANCE", f"{cue.character}: unknown character")
    for problem in storyboard.problems([unit]):
        add("STORYBOARD", problem)
    if prompt.word_count > limits.max_prompt_words:
        add("PROMPT_LENGTH", f"{prompt.word_count} words > "
                             f"{limits.max_prompt_words}")
    present = [k for k in SECTION_ORDER if prompt.sections.get(k)]
    if list(prompt.sections) != list(SECTION_ORDER):
        add("PROMPT_ORDER", f"sections {list(prompt.sections)} not in "
                            f"order {list(SECTION_ORDER)}")
    # start-frame style: the image carries the cast, so the characters section is empty by design
    for required in (("setting", "shots", "prohibitions") if start_frame
                     else ("characters", "setting", "shots", "prohibitions")):
        if required not in present:
            add("PROMPT_SECTION", f"empty section: {required}")
    if generation_index > 1 and handoff is None and             previous_end_state is None:
        add("STATE", f"generation {generation_index} has no handoff from "
                     "the previous generation")
    if handoff is not None:
        previous_end_state = handoff.previous_end
        for issue in check_cross_cut(
                scene_id=scene.scene_id,
                previous_action=handoff.previous_action,
                previous_start=handoff.previous_start,
                previous_end=handoff.previous_end,
                end_state_verified=handoff.end_state_verified):
            add(f"FEASIBILITY:{issue.rule}", issue.detail, issue.severity)
    if isinstance(previous_end_state, ContinuityState):
        previous_end_state = previous_end_state.as_dict()
    if isinstance(start_state, ContinuityState):
        if not start_frame and start_state.describe() and not prompt.sections.get("continuity"):
            add("STATE", "start state is not compiled into the prompt")
        start_state = start_state.as_dict()
    if previous_end_state is not None:
        if start_state is None:
            add("STATE", "previous scene declares an end state; this scene "
                         "declares no start state")
        else:
            for key in CONTINUITY_KEYS:
                if previous_end_state.get(key) != start_state.get(key):
                    add("STATE", f"{key}: previous end "
                                 f"{previous_end_state.get(key)!r} != start "
                                 f"{start_state.get(key)!r}")
            # location compared apart: dict states may omit the key
            if (previous_end_state.get("location") or "") !=                     (start_state.get("location") or ""):
                add("STATE", f"location: previous end "
                             f"{previous_end_state.get('location')!r} != "
                             f"start {start_state.get('location')!r}")
    return report
