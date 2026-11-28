# WP G2 design: blocking + cut grammar (2026-11-28)

One flag: `world_rules.gap_g2_v1` (JSON `true` only; absent / "true" / 1 = OFF). Helper `blocking.gap_g2_enabled(bible)`;
`director_pass.gap_g2_enabled` re-exports it. It does not need `blocking_v1` for items Q06/C08/lead_face, but the
blocking-derived parts (Q06, S11) are no-ops when `blocking_v1` is off (they live in `resolve`, which only runs under it).
Flag OFF: no new branch executes, outputs byte-identical (test: run `resolve`, `lint`, `run_director_pass` with a
multi-strand / 3-person / dialogue-OTS fixture, flag absent vs `false` vs `"true"`, compare `json.dumps(sort_keys)` to a copy taken
before the change).

Files owned: `blocking.py`, `director_pass.py`. New tests: `src/muse_studio/tests/test_gap_g2_v1.py`.

## Q06 strand per beat, axis locked per scene + strand
- Gap: `scene_keys` (blocking.py:81-104) gives one key per scene_id / (chapter, location) run. An authored `scene_id` shared by an
  intercut (two places, or two groups) puts both strands in one state: `present` accumulates across strands (A's cast
  shows as present in B's frames, a false 3+ group), marks stack depth (`DEPTHS[min(used,2)]`), `loc` (landmarks,
  plate facts) is read once at scene start (blocking.py:223), and the pair-side rule (`_scene_pairs`, :157) is keyed by scene.
- Rule: new `strand_keys(beats, bible)` = `scene_keys` plus a strand suffix. Strand of a beat = authored `beat.strand`
  (str) else its `location` / `location_id` when that differs from the scene's first beat location, else the main strand.
  The first strand seen in a scene keeps the plain key (`SC01`), others get `SC01@<strand>`; a scene with one strand
  returns exactly `scene_keys` (so single-strand films are identical even with the flag ON).
- Where: `blocking.resolve` calls `strand_keys` instead of `scene_keys` when `gap_g2_enabled`. Authored `scene_blocking`
  is looked up by plain key for the main strand, and by exact `SC01@<strand>` for others (no fallback to the base
  scene's `present`/marks, which belong to the main strand). `loc` is taken from the beat when the key changes, so each strand gets its own
  landmarks. State gets `"strand": <name>` only when the scene has >= 2 strands.
- Consumers: everything reading `states[i]["scene"]` (director_pass bridges / widen / listener fills, `lint`, `report`,
  `_scene_pairs` axis sides) now sees the strand-scoped key, so presence, marks and the axis are per scene + strand.
  Hook for coordinator (not my file): the film QC axis check that groups by scene should group by `blocking.resolve(...)[i]["scene"]`.
- Tests: (1) intercut beats with one scene_id, two locations, alternating casts: OFF -> merged `present`; ON -> each
  strand has only its own cast and its own marks (fails without fix). (2) authored `strand` field splits two groups in
  one room. (3) single-strand scene: ON == OFF. (4) pair-side: the same two characters on opposite sides in strand A and
  on a different axis in B do not collide.

## S11 group / master fill for 3+ characters
- Gap: `lint` GROUP_SHOT_MISSING (blocking.py:651-656) is WARN only; `_plan_bridges` (director_pass.py:1961) only does
  two-person Medium Two-Shot bridges, so 3+ people never get geography.
- Rule: when a strand reaches `present >= 3` (humans only) at beat `t` and no shot at index >= t is a wide
  (`tier == "wide"`) or carries >= 3 of the present cast, plan one fill `group`: "Wide Group Shot" (existing framing
  vocabulary, same as the onlooker fill), `characters_present` = the present cast capped at 4 (the video cast cap; the
  rest stay off frame), `lead_face=False`, GREEN generability, inserted after beat `t` (at `t+1`, run end allowed).
  Action text names the people and their marks' sides ("A on screen-left, B centre, C on screen-right, all in frame").
- Where: new `_plan_groups(beats, runs, blk_states, bible, cast, add)` called in `_plan_fills` next to `_plan_bridges`, only
  with `gap_g2_enabled and blk_states`; `FILL_PRIORITY` gets `"group"` after `"arrival"` (used only when the flag is on;
  the tuple is read for rank, so inserting a name only changes ranks when the flag creates a fill of that class; I keep the
  OFF tuple identical by building the ranked tuple through a helper `_fill_priority(bible)`). `fill_trim_s` default 3.5
  applies via `.get(cls, 3.5)`; request_10s: `group` not in SHORT_USE_FILLS (long use). Skip when 3+ are on a strand
  that already has a wide after the arrival. `_plan_bridges` skips a pair that the group fill (placed at or before
  the bridge cut) already shows, so no bridge + group duplicate.
- blocking.lint: with the flag the GROUP_SHOT_MISSING warning gets `"fill": {"class": "group", "before_beat_id": ...}`
  and is computed per strand. New pure function `group_fill_findings(bible, beats)` returns the same rows for the coordinator
  to surface in preprod_review (one-line hook: `rows += blocking.group_fill_findings(bible, beats)`).
- Tests: 3-person scene with no wide: OFF -> no fill; ON -> exactly one `group` fill after the third arrival,
  characters = the three; a scene that has a wide after the arrival -> none; 2-person scene -> none; the fill obeys the
  cap (`max_fill_ratio`) and `rejected` when dropped; bridge not duplicated.

## C08 size progression per scene
- Gap: `size_drift` (blocking.py:578) compares one rendered still to its plan only; nothing checks the sequence of planned sizes.
- Rule: per scene + strand, over the person shots in order (skip fills and `cutaway_type`), take the ladder rung
  (`planned_step`). An **unmotivated size reversal run** = 2+ consecutive reversals of direction, each step >= 1 rung
  (`blocking.REVERSAL_RUN = 2`; e.g. CU, WS, CU, WS: tight-wide-tight-wide = 4 shots, 3 steps, 2 reversals).
  Implementation note: the first draft said 3 direction changes; the worked example only has 2, so the threshold is 2. Motivated (no finding) when a
  beat in the run carries the author's explicit exception `size_exception` (true, or a non-empty reason string), or is the scene turn
  (`scene_turn_v1` beat), or the run is dialogue shot / reverse shot at equal size (no step changes). Reported once
  per run, WARN `SIZE_REVERSAL` with beat ids, rungs, and the run.
- Where: `blocking.size_progression(bible, beats)` (pure, uses `resolve` keys under the flag, plain scene_keys else);
  `director_pass.validate` appends the rows when `gap_g2_enabled` (findings_before / findings_after); `blocking.lint` also
  includes them. The director pass does not re-frame for it (never-tighten rule; the Owner's size mix stays). The author
  field is documented in the schema docs line of `director_pass` module docstring.
- Coordinator hook: `blocking.size_progression_findings` for preprod_review.
- Tests: tight-wide-tight-wide run -> one finding; the same with `size_exception: true` on one beat -> none; a
  monotone push-in (WS, MS, MCU, CU) -> none; a single reversal (MS, CU, MS) -> none; an exception reason string
  works; flag OFF -> `validate` output equal to before.

## lead_face dialogue beats
- Gap: `_mark_lead_face` (director_pass.py:1428) returns early for any dialogue beat, so a dialogue shot that cannot show
  the speaker's face (OTS over the speaker's own shoulder, profile, from behind) keeps `lead_face_required` unset =
  required, and the strict face gate blocks it (s3: S007/S020/S047/S048/S051).
- Rule (flag on, dialogue beats, `lead_face_required` not authored): derive the speaker (`cast.resolve(speaker)` else the
  sole `characters_present`); set `lead_face_required=false` and record the row when ANY of:
  1. OTS framing (`size_class == "OTS"`) and the speaker is the shoulder owner: `over <speaker>'s shoulder` in
     `framing/camera_angle/action_summary`. An `OTS_FOREGROUND` listener anchor means the listener is the shoulder and
     the speaker faces camera, so the face stays required: only the speaker-as-shoulder text evidence counts;
  2. the speaker is seen from behind / back to camera (`framing_gate._lead_back` reuse);
  3. profile / side-on camera on the speaker (`framing_gate._SIDE_ON_RE` in `camera_angle`, no other named character
     in that camera text, same test as `framing_gate.assess` C_PROFILE).
  Never set for ECU / CU / MCU framings (the shot is about the face: framing_gate RESTAGE owns that case) and never
  overrides an authored value. The non-dialogue path is unchanged. Row reason names the evidence class.
- Where: `_mark_lead_face(beats, bible=None, cast=None)`; call site passes them. `framing_gate` helpers are imported
  lazily inside the new branch (they are private names of a module I do not edit; no change to framing_gate).
  The written `false` has no `framing_gate` provenance, so the gate treats it as declared (never re-assessed), which is the
  intended recorded decision.
- Tests: OTS dialogue over the speaker's shoulder -> false; OTS with the listener as foreground (speaker faces camera) -> stays unset;
  profile camera dialogue -> false; dialogue CU -> unset; authored true / false respected; non-dialogue wide unchanged; flag OFF
  byte-identical (dialogue beats get no mark).

## Test + risk notes
- Test command: the one in the brief; files: `test_gap_g2_v1.py`, `test_blocking_v1.py`, `test_scene_boundary_v1.py`,
  every test importing `director_pass` / `blocking` (found with `rg -l "director_pass|blocking" src/muse_studio/tests tests`),
  plus `tests/test_m3_import_boundary.py`.
- Risk: `resolve` key change under the flag touches `preprod_director.py:657` indirectly only through `scene_keys`, which I leave
  unchanged (no edit there); the strand-scoped key only comes out of `resolve`.
- Not covered / handed to coordinator: surfacing GROUP_SHOT_MISSING fill + SIZE_REVERSAL in preprod_review and the film
  QC axis grouping (not my files); `blocking.lint` has no consumer in `src` besides the CLI today.

## As built (deviations and hooks, 2026-11-28)
- Flag helper: `blocking.gap_g2_enabled`, re-implemented (same rule) in `director_pass.gap_g2_enabled`; JSON `true` only.
- `FILL_PRIORITY` is unchanged. `director_pass._fill_rank()` adds `group` (between arrival and bridge) for the cap sort and
  `_merge`; `order_in_slot["group"] = 2`. No OFF path creates a `group` fill.
- S11 bridge skip: `_plan_groups` runs before `_plan_bridges` and passes `[(before_index, cast set)]`; a bridge is skipped when a
  group fill planned at or before its cut shows both speakers. Known edge: if the cap then drops the group fill, its bridge
  is not re-planned (group outranks bridge in the cap order, so this only happens when the cap is already exhausted by older classes).
- S11 shot counting: with the flag a shot that frames 3+ people also counts as showing the group, and a wide counts only
  when it lists someone (an establishing wide with nobody in frame does not; r2: a wide that lists only an animal or
  extra still counts, the compiler puts the rest of the scene in frame around it). Three or more listed people count in any shot.
- S11 people and timing (Codex review r1, findings 5-7): only people count (`is_cast`: no animals, no extras; an id the
  bible does not know counts as a person). The group row is the first beat that ENDS with 3+ people, its `present` and
  `marks` are the state after the beat's `moves` and `exits`. Limit: 3 people together only during one beat in which a
  person leaves give no warning and no fill.
- Q06: strand names are reported in `states[i]["strand"]` only for scenes with 2+ strands. Strand state (`present`, marks,
  derived, loc) is saved per strand while the base scene stays the same, so A,B,A restores A. The authored opening cast
  of a strand comes on once per scene (review r1, finding 4): a return to it never re-adds a person who left.
- Q06 fills: `director_pass._inherit_strand` copies an authored `strand` from the anchor to every inserted shot at the same
  place (fills and line-split parts), flag on only.
- Q06 consumer not changed (owned by G1): `preprod_director._op_scene_blocking` still accepts only `scene_keys`, so an
  authored `scene_blocking` for `SC@strand` cannot be patched in by the director model.
- Wired (coordinator follow-up): `scene_row_review.scene_key(shot, bible)` drops `@strand` under the flag, so an A,B,A,B
  intercut stays ONE review row (decision: the cuts between strands are what an intercut review judges).
- Wired (coordinator follow-up): `FilmQCEngine.validate_manifest_preflight` holds the first-seen 180-degree lock per
  `shot.blocking.scene` under the flag (chapter when the shot has none). A bible `axis_gaze` still locks the side film-wide.
  The adjacent-pair `AXIS_JUMP_180` check (same chapter + location + character) is unchanged. A shot with no
  `blocking.scene` (review r1 finding 1, r2) is judged against the chapter: it may take the side of any strand the
  character already holds there and is flagged only when it matches none (with no strand yet it keeps the chapter lock),
  so one shot without metadata neither hides a flip nor fails another strand.
- C08: exemption keys are `size_exception` (true or non-empty string), the author's `scene_turn` and `director_pass.scene_turn`; inserted fills and
  `cutaway_type` beats are not part of the sequence. `validate` adds `SIZE_REVERSAL` (WARN) only under the flag.
- lead_face (review r1, findings 2-3): judged on the shot's lead (`studio_face.characters.shot_lead`), not on the speaker;
  a close framing, a camera angle that already says "face is readable" (a restage) and a beat `framing_gate.assess`
  will restage are left alone, so the gate stays on. OTS / from behind / side-on are read against the lead.
- lead_face: the OTS rule uses its own regex on `framing / camera_angle / action_summary` (not `_secondary_re`, which also
  matches soft-focus text). `_names`, `_lead_back`, `_SIDE_ON_RE`, `_other_names` come from `framing_gate` by lazy import.
- Hooks the coordinator wires at merge: `blocking.group_fill_findings(bible, beats)`,
  `blocking.size_progression_findings(bible, beats)` (preprod_review).
- Tests: `src/muse_studio/tests/test_gap_g2_v1.py`; `GOLDEN_OFF` = sha256 of the OFF snapshot, identical when run on
  `git archive 7e5bfa18` (base) and on this branch. On the base tree the flag-on tests fail (checked).
