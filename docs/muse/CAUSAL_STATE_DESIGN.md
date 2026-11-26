# Causal state and treatment hand-off (`causal_state_v1`, `treatment_v1`)

Status: design + implementation on branch `claude/pensive-cray-14adff`. It answers the 2026-11-26 whole-pipeline review:
findings 2, 3 and 5 and the missed items M3 and M4. Two flags in `story_bible.world_rules`, both default OFF, and only
JSON `true` counts. With both flags off the compile, the KF plan and the plate plan are byte-identical. Two tests check
this: `test_causal_state_v1.py::test_flag_off_is_byte_identical_to_pre_change_head` (goldens taken against
`git archive HEAD`) and `test_flag_off_never_calls_the_causal_code`. The blocking goldens are unchanged too. Code:
`core/causal_state.py` (pure functions; the only I/O is reading `treatment.md`).

## 1. Defects (agy farmer 3-min)

| # | Defect | Stage that missed it | Fix |
|---|---|---|---|
| 5 (Critical) | The S410 KF prompt says "kicks the bucket sharply over onto its side" (`Scene context: {action_summary}`). The video prompt says "Prop continuity: kicked over on its side…, nails spilling". A `props_ledger` beat entry is the state at the END of the beat. Both prompts used it as the state of the whole shot. | compiler + KF composer | `state_in` / `state_out` per shot (§2) |
| 3 | B418 "swats the phone away and shoves the student back": two physical actions in one shot, where the second depends on the first | compile lint | `MULTI_DEPENDENT_ACTION` (§3) |
| M3 | The beat's generability rating stayed in `beats.json`. Consumers of the manifest never saw it | compiler | `generability` copied into the shot (§4) |
| M4 | The treatment says "locked-off static tripod shots only", but 18/27 shots got a post push/drift/handheld | compiler → master_assembler | `treatment_v1` locked-off (§5) |
| 2 | Climax = close-up with a line of 40 or more chars or ending in "!": S404/S408/S414 (setup taunts) instead of B419–B422 | compiler | `treatment_v1` climax from the curve (§5) |

## 2. `causal_state_v1`: `state_in` / `state_out`

`causal_state.resolve(bible, beats, match_window)` walks the beats in order. The key of a beat is
`prop_source_beat_id` or `beat_id`.

1. `state_in` = `state_out` of the previous beat (carried across the whole film, through scene and chapter changes).
2. Ledger, per prop. A beat-window entry is the END state, so it goes to `state_out`. If the prop has no known state
   yet, the entry also sets `state_in`, because nothing on screen caused it. Exception: when that beat's own
   `action_summary` names the prop with a contact verb or a state verb (`changes_object`: open, drop, tip, spill,
   pick up, put down, …), the entry is the action's result and the start is unknown;
   `state_in` stays empty and the compile warns `STATE_FIRST_AT_CHANGE` (author `state_in` or an earlier entry). A chapter-window entry resets the prop
   once, on the first beat of that chapter that has no beat entry: `state_in` = `state_out` = that value. If the
   carried value differs, the compile warns `STATE_CHAPTER_RESET`.
3. An authored `beat.state_in` (dict entity id → text) overrides the carried value; a different carried value gives
   `STATE_IN_OVERRIDE`. An authored `beat.state_out` overrides last. Keys are `PROP_*` ledger ids or `CHAR_*` ids
   (for states like wet, hurt or holding).
4. `state_change` = the ids whose `state_in` differs from `state_out`.

Invariant (tested): every entity in `shot[n].state_out` is in `shot[n+1].state_in` with the same text, unless a
chapter reset or an authored `state_in` replaces it (both warn). A prop tracked for the first time enters
`state_in` at its first ledger entry, so `state_in` may hold more entities than the previous `state_out`.

Use in the compile when the flag is on (manifest keys `state_in`, `state_out`, `state_change`, `kf_state_in`,
`kf_context`):

- **Video prompt.** The prop notes come from `video_state_note`. An entity that changes gets
  "at the start of the shot <state_in, or 'as in the opening frame' when the opening state names it>; the on-screen
  action changes it to: <state_out>". A stable entity gets its `state_in`. Relevant entities = the props the compiler
  already matches (text, beat or chapter window) plus the keys the beat authors itself. Staged shots
  (`state_insert` / `source_action` / `reaction`) keep their own prop text.
- **Keyframe.** `kf_context` replaces `Scene context: {action_summary}`:
  `Starting state (first frame, before the action): <state_in of the relevant entities not named in opening_state>.`
  The action text stays in the still only when there is no `opening_state`, the shot changes no state and the
  action has no contact or state verb (`changes_object`). Otherwise it is left out, and with no `opening_state` the compile warns
  `CAUSAL_NO_OPENING_STATE`: author the first frame. The KF composer reads `kf_context` only when the current bible
  has the flag on, so a stale manifest compiled under the flag does nothing after the flag is turned off.
  A non-staged hand prop insert uses `kf_context` instead of `prop_continuity`.
- **kf_key.** The part `cs_<sha8(kf_context)>` goes after the blocking fingerprint and before `ps_` (`ps_` must stay
  last for the D2 rekey). Cost: turning the flag on re-keys every still of the project (the KF prompt changed for all
  of them), so every keyframe is redrawn.
- **take_chaining** (`continuity_states`, flag on, and only for shots that carry `state_in`): wet/dirty/injury facts
  from the shot's `action_summary`, and ledger beat windows of a prop already tracked in the scene, are the END
  state. They apply from the next shot on. Facts from `opening_state` and the first sighting of a prop in a scene
  apply now, unless the prop is missing from the shot's `state_in` (start unknown, `STATE_FIRST_AT_CHANGE`): then its
  window also waits for the next shot. An action fact replaces an opening fact of the same kind from the next shot on. `DERIVATION` is not bumped: with the flag on the compiled prompt changes, so the render fingerprint
  changes, and accepted takes go stale exactly as with any compiler-side design change.

## 3. Compile lint: `MULTI_DEPENDENT_ACTION` (ungated)

`causal_state.dependent_actions(text)` finds contact verbs (kick, shove, swat, slap, punch, grab, throw, knock, …).
It skips non-contact phrases ("catch her breath", "throw a glance", "push on", "jab a finger"), noun uses ("his jab")
and a throw/toss of a punch or a look. Two or more in one beat's `action_summary` give a coverage warning:
`MULTI_DEPENDENT_ACTION (<beat>): N dependent physical actions in one shot (verbs); split into one shot per action
or restage so the effect follows a visible cause.` Calibration: over the agy beats and every `projects/*/beats.json`,
only agy B418 is flagged. The lint is a warning only and never changes a prompt, so it runs on every compile.

## 4. Generability in the manifest (ungated)

`causal_state.beat_generability(beat, multi_action)` copies `beat.generability` (a dict with `level` +
`reason`/`reasons`, or a level string) into `shot.generability = {"level", "reason", "source": "beat"}`. A GREEN beat
that the lint flags becomes AMBER with `source: "beat+compiler-lint"`. The compile never lowers a rating, and with no
rating it adds nothing. `preprod` still writes its own shot rating (`rated_by`) later and overwrites this one.
`lane_autopilot._variant_ok` reads `generability.level`, so both shapes work. Generated staging inserts have no beat
rating, so they get none.

## 5. `treatment_v1`: treatment.md governs post motion and the climax

`causal_state.read_treatment(project_dir)` reads `<P>/treatment.md` (the last parsable ```` ```json ```` dict, plus
the markdown):

- **Locked-off.** A restraint rule (`restraint_rules`, also inside `grammar`, a string or `{"rule"}`) or, when no
  JSON rule matches, any markdown line outside fenced code matching "locked-off", "static tripod/camera", "tripod shots only", "camera never moves", "no camera move(ment)"
  (unless followed by "without") or "never move the camera" sets every shot's `post_camera_motion` to `static`. An
  explicit beat `post_camera_motion` that is not static is overridden, with the warning `TREATMENT_POST_LOCKED`.
  With `shot_grammar_v1` on, the same rule also applies to the post motion and forces the native `camera_motion` to
  `static` (an authored one too, warning `TREATMENT_CAMERA_LOCKED`). `treatment_v1` alone leaves the native motion.
- **Climax.** The JSON `climax_beats`, a scene with `function: CLIMAX` (`beats` / `chapters` / `beat_range`), or an
  `emotional_curve` row that mentions the climax. Otherwise, in the markdown, the lines with "climax" in a section
  whose heading has "curve". Beat ranges (`B419–B422`), beat ids and `CH` ids become windows, matched with the
  compiler's `_match_window_key`, against the parent beat id (the part before `__`, so `BA05__dp_x` matches `BA05`).
When a climax is found, `is_climax_closeup` = the shot's beat (or
  `prop_source_beat_id`) is inside a window, whatever the framing. With no treatment.md, or no climax in it, the old
  line-length rule stays.

Side effects of the climax marking (consumers not edited here): `delivery_packager` puts climax pairs first in the
trailer. `cinema_audio_engine` scores those shots as "escalation". `framing_gate` requires the lead face on climax
single-lead shots. `master_assembler` pushes in on a climax shot only when `post_camera_motion` is empty; the compiler
always writes it.

## 6. Assumed, not enforced

- Ledger texts are states, not actions ("held in Bryce's left hand … as he narrates" is carried verbatim).
- One beat = one shot for state purposes. A director_pass split beat (`__dp_*`) or a staging insert (`__st_*`) has
  the parent's beat number, so it matches the parent's ledger window. After the parent, that is a no-op (the end state
  is already carried). A split placed BEFORE its parent would apply the parent's change one shot early. No agy or
  AP1 split comes before a parent with a ledger window; the compiler does not check this.
- An opening state that names a prop is the first frame as directed. The compiler trusts it to show `state_in` and
  does not check it.
- A prop the action changes is in `props_ledger`. A prop named only in the action ("the bucket tips over") with
  no ledger entry has no state: `state_change` is empty, and the still keeps the action text unless it has a contact
  verb.
- State carries film-wide: no reset on a location change, flashback or time jump unless the ledger has a chapter
  window or the beat authors `state_in`.
- The locked-off regex covers the agy wording. farmer25's "no unmotivated camera move" does not match, by design:
  it allows a motivated move.

## 7. Acceptance (agy copy `D:/film-work/_causal_dry/farmer_agy_3min`, treatment.md copied in, both flags on)

- S410 KF prompt: no kick/spill/knock; it keeps the opening state (bucket upright) and the phone starting state.
  With the flags off the same prompt has "kicks the bucket sharply over onto its side".
- S410 video prompt: "…at the start of the shot as in the opening frame; the on-screen action changes it to:
  kicked over on its side…". S411 KF starts "on its side".
- `MULTI_DEPENDENT_ACTION (B418)` (swats, shoves); B418 is AMBER in the manifest.
- `is_climax_closeup` on S419–S422 only (was S404/S408/S414); `post_camera_motion` = static on all 27 shots (was 18
  non-static).
