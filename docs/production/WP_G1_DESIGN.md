# WP G1 "authoring fields" — design (2026-11-28, pre-GO)

Flag: `world_rules.gap_g1_v1` — JSON `true` only, default OFF. Items: F04 Q12 S22 S21 S05 H24
(evidence: `GAP_S2_REMEASURE_20261128.md`). Status: DESIGN ONLY, no code yet (waiting for `GO base=<sha>`).

## Shape of the change
- One new module `src/muse_studio/core/gap_g1.py` (stdlib only) owns every rule: `enabled(bible)`, the finding
  functions, the carry resolvers. Existing files get thin hooks guarded by `gap_g1.enabled(bible)` so a merge
  conflict with the other WPs stays small. No edit to blocking.py, director_pass.py, causal_state.py, ref_pack.py,
  keyframe_composer.py, studio_face/, lane_runner.py, master_assembler.py. screenplay_compiler.py: one pre-loop line and
  one line inside the persona-cue block (Q12), each calling a gap_g1 function.
- Findings are `preprod_review.code_checks` rows (WARN = S2; the model-first director fixes every severity), appended
  at the end of `code_checks` only when the flag is on. Director ops are added to `OPS` only when the flag is on
  (`apply_ops` rejects them with the flag off, as an unknown op does today); the director task text gets one extra
  block `_RULES_G1` appended only when the flag is on.
- Flag OFF = byte-identical. Proof test: a fixture that carries ALL G1 authoring data (motifs, vehicle prop with
  kind/look/state, dict-valued time variants, `emotion_in/out` windows, `scene_weather`, a two-blow beat) is run through
  code_checks, apply_ops, lighting_for, take_chaining states, build_story_bible and the persona cue with the flag
  absent / `false`; the output must equal the output of the same fixture with the G1 data stripped, and contain no G1
  finding code. Flag ON must differ in exactly the intended way (asserted per item).

## F04 motif plant/payoff check
- Field: `treatment.motifs[] = {motif, plant, payoff}` today only goes to `treatment.md`, invisible to review. With the
  flag, `build_story_bible` also copies the rows to `story_bible.motifs[] = {motif, plant, payoff, plant_beat?,
  payoff_beat?}` (text kept verbatim; beat ids optional, authored by the director).
- Validated: `gap_g1.motif_findings(beats, bible)` -> `MOTIF_NO_PAYOFF` (plant text, no payoff), `MOTIF_NO_PLANT`
  (payoff text, no plant), `MOTIF_UNMAPPED` (both texts, `plant_beat`/`payoff_beat` missing), `MOTIF_ORDER`
  (a mapped beat is not in the package, or plant is not before payoff). Hook: end of `preprod_review.code_checks`.
- Fix path: director op `motif {index, plant?, payoff?, plant_beat?, payoff_beat?}` (beat ids must exist, plant before
  payoff, text only from the film's own wording) rewrites `bible.motifs[index]`; replay re-applies it like `must_show`.
- Consumed: `treatment.md` motifs list is rewritten from `bible.motifs` at `finish` (flag ON) so the treatment and
  the checked rows cannot disagree.
- Tests: no payoff / no plant / unmapped / order findings fire; the `motif` op clears them; flag OFF no code appears.

## Q12 emotion_in / emotion_out
- Field: `characters[].character_state[window]` gains `emotion_in` / `emotion_out` (same windows as injury/wet/...:
  beat id or chapter id). `_op_character_state` accepts them only with the flag (`CHAR_ATTRS` unchanged, so
  `causal_state._char_ledger` ignores them — asserted by a test, no causal_state edit).
- Carry: `persona.emotion_carry(bible, beats) -> {(beat_id, char_id): emotion}`: walking beats in order, a window's
  `emotion_in` applies to that beat, its `emotion_out` is the carried state for every following beat until another
  window sets one; a chapter window applies at the chapter's first beat (reset).
- Consumed: `screenplay_compiler` persona-cue block (needs `persona_v1`): precedence authored `performance` /
  `visible_behavior` > carried emotion (`persona.emotion_behaviour(char, emotion)` when the character's `emotion_line`
  names it, else "carrying <emotion>") > the text-matched cue (P04 weak path). Flag OFF: unchanged.
- Fix path: director task text asks `character_state` windows with `emotion_in/out` when a beat changes a mood.
- Tests: op accepts/rejects, carry across 3 beats and a chapter reset, compile prompt of beat N+2 carries beat N's
  `emotion_out`, authored `performance` still wins, flag OFF prompt identical, causal ledger ignores the keys.

## S22 vehicle / animal ledger
- Field: `props_ledger[]` entry gains `kind` (`object|vehicle|animal`), `look`, `state` (state at first sighting).
  Schema text + `validate_bible` (flag ON): invalid `kind` = error; `kind` vehicle/animal without `look` or `state` = error
  (answer rejected, the model rewrites). `build_story_bible` keeps the three fields and, for vehicle/animal, sets
  `description = look` (the compiler's existing "Prop detail: <description>" then repeats the same look in every shot
  where the id matches — kept by id across scenes, no compiler edit).
- Review: `ENTITY_LEDGER_FIELDS` (vehicle/animal entry missing look/state, or a ledger entry whose name/keywords are a
  vehicle/animal word without `kind`), `ENTITY_NOT_IN_LEDGER` (a beat names a vehicle/animal word that no ledger entry
  covers; once per noun, first beat).
- Fix path: op `prop` accepts `kind/look/state` (the "needs locations and/or holder_tracking" rule relaxed when one
  of them is given); new op `add_prop {id, name, kind, look, state, keywords}` for the unledgered entity.
- State carry: `gap_g1.seed_entity_states(bible, beats)` (end of `apply_ops`, flag ON) writes
  `state_tracking[<first beat naming it>] = state` when no window exists at/before that beat, so the first shot shows the
  state through the existing prop-state path; later states are authored `prop_states` as today.
- Tests: schema/validate errors, build keeps fields + description, review findings, `add_prop`/`prop` clear them, seeding,
  two scenes both carry the same look.

## S21 one blow + reaction per shot
- Rule: `gap_g1.combat_findings(beats)` -> `BODY_ACTION_MULTI_BLOW` when one beat's `action_summary` holds >= 2 distinct
  blow verbs (punch/hit/strike/slap/kick/shove/tackle/lunge/swing/stab/headbutt/elbow/knee, with block/dodge/duck
  counted as a reaction, not a blow); one blow + its reaction is fine.
- Fix path (same flag): the director prompt block says: split it — `set` the beat to the first blow + reaction and
  `insert_bridge` after it for the next blow + reaction (or `split` by segments when the beat has several). The
  existing generability AMBER rating is untouched; the new finding is what drives the split.
- Tests: finding fires for two blows, not for blow + reaction, not for a hug/handshake; a `set` + `insert_bridge`
  patch applied through `apply_ops` leaves no `BODY_ACTION_MULTI_BLOW`.

## S05 authored weather
- Field: (a) per scene: `bible.scene_weather = {scene_key: text}` via op `scene_weather {scene_id, weather}` (key =
  `blocking.scene_keys`, as `scene_blocking`); (b) per variant: `location_graph...time_variants[v] = {..., weather}`
  (see H24).
- Consumed: `take_chaining` weather precedence with the flag: explicit `continuity.weather` > `scene_weather[beat.scene_id]`
  > the shot's time-variant `weather` > keyword inference > inherit (inference becomes the fallback only). The value
  lands in the state's `weather`, which is the one `Continuity (...)` sentence of both the still and the video prompt.
  The variant plate prompt (`location_graph.variant_plate_slots`) adds `Weather: <text>` from the same variant.
- Review: `WEATHER_UNAUTHORED` (flag ON, exterior scene — location look not matching take_chaining's indoor test — with
  neither `scene_weather` nor a variant weather): the director fixes it with `scene_weather`.
- Tests: precedence order, still and video continuity sentence both carry it, plate prompt carries it, finding + op,
  flag OFF states identical (also `DERIVATION` unchanged).

## H24 light source / practicals per variant
- Field: `time_variants[v]` may be an object `{light, source, practicals[], weather}` besides today's string. `location_graph.parse`
  keeps `g.variants[loc][v]` as ONE composed text (`<light>; motivated by <source>; practicals: a, b`) so every
  existing consumer (`lighting_for`, variant plate prompt) carries it unchanged — and only with the flag; with the flag
  OFF a dict value parses to "" as today.
- Consumed: `lighting_for` -> compiler `lighting_mood` (still + video prompt). The "<time> light" fallback stays only for a
  variant with no authored text.
- Review: `LOCATION_LIGHT_SOURCE_MISSING` for a variant a shot uses that has no authored source/practicals (string-only or
  empty), so the fallback is a finding, not silent. `_op_location_graph` already validates through `parse`, so the director's
  `location_graph` op carries the object form.
- Tests: parse composes, `lighting_for` returns source + practicals, compiled prompt has them instead of "night light",
  finding fires for a string-only variant and clears for an object, flag OFF dict parses to "" (unchanged).

## Test files (new)
`src/muse_studio/tests/test_gap_g1_*.py`: `_motif`, `_emotion`, `_entity`, `_combat`, `_weather_light`, `_flag_off`.
Run: the new files + test_wp_mf_preprod_director, test_preprod_review, test_location_graph_v1, test_take_chaining,
test_wp_c_r_addressee_persona, test_wp_e_character_state, test_wp_j_payoff_carriers, test_wp_mf_preprod_carry,
tests/test_m3_import_boundary.py.

## Open choices (made here, say if wrong)
- Findings are WARN (S2); none is HARD, so no G1 rule can block a film that has the flag ON by itself.
- Q12 cue needs `persona_v1` (the cue lives in that block); not made independent.
- S22 `description` is overwritten by `look` only for vehicle/animal with the flag.
