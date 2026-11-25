# T5 — Director pass (phase A: design + standalone module)

Owner goal (THROUGHPUT_PLAN.md §T5): fewer face close-ups, ordered cause → action → result chains, gap-fill shots,
staging like a real film. Phase A ships a standalone, tested module; phase B wires it after T1 + T2 merge.

- Module: `src/muse_studio/core/director_pass.py`
- Tests: `src/muse_studio/tests/test_director_pass.py` (21 tests, small fixtures, no real state)
- CLI (dry run, never in place):
  `PYTHONPATH=src python -m muse_studio.core.director_pass --beats IN --bible BIBLE --out OUT [--report R]
  [--max-fill-ratio 0.25] [--no-adjust] [--no-fill]` — refuses `--out`/`--report` equal to `--beats`.

## 1. What already exists (reused, not duplicated)

| Existing code | What it is | How T5 uses it |
|---|---|---|
| `src/film_pipeline/director_blocking.py:71` `DirectorIntent`, `:126` `make_camera_coverage_plan`, `:154` `BlockingSpec`, `:195` `CameraCoveragePlan`, `:245` `validate_director_gates` (B1–B10) | AFP/drama per-shot hashed contracts; no Muse caller | Vocabulary only (screen direction, axis, required action visibility). Not imported: it validates one shot contract, T5 edits a beat list. |
| `src/film_pipeline/drama/coverage.py:158` `CoveragePlanner`, `:27` `_SIZE`, `:32` `_SINGLE_BEATS`, `:187` `_segments` | Drama coverage master → OTS/SINGLE → REACTION per 15-s unit | Same rule order for Muse beats: master first, singles for peaks only, listener reaction on information change. |
| `src/muse_studio/core/staging.py:145` `plan_staging`, `:16` `is_legacy_generated_cutaway` | Optional inserts (reaction / state_insert / source_action) grounded by `source_excerpt`, 20 % cap, only with `--cinematic-cutaways` | T5 does not touch `staging` beats (never re-framed) and its own inserts carry no `staging_plan`, ids `__dp_*` (not the legacy `__reaction` pattern), so `plan_staging` passes them through as plain beats. Same grounding rule: a chain step must quote an exact beat excerpt. |
| `src/muse_studio/core/screenplay_compiler.py:519` `compile_shots`, `:602` `shot_role` default, `:605` `cutaway_type`, `:1084` `audit_coverage` (CU runs :1111, jump cut :1131, CU budget :1149) | Beats → shots_manifest; DOP warnings on shots | Inserted beats set `shot_role` / `cutaway_type` with the compiler's existing values. Beat-level validators mirror `audit_coverage` thresholds so problems are fixed before compile. Compatibility tested (`test_directed_beats_still_compile`). |
| `src/film_pipeline/narrative/director.py:17` `ShotSize`, `:103` `_GRAMMAR`, `:176` rhythm rule (T2-owned, read only) | Shot function → size/movement grammar | Size classes mirror `ShotSize`; not imported (T2 is editing it). |
| `beats.json` fields between beats and compile | `beat_id, shot_id, order, chapter_id, scene_id, location, characters_present, speaker, framing, lens_mm, action_summary, dialogue, camera_angle, contract{addressee, mode, listener_anchor{character, mode, side}}, source_start_s/end_s, target_trim_duration_s, generability, staging, subtext` | All rules read only these + bible `characters` / `locations.look_verbatim` / `props_ledger.state_tracking`. No narration or time-of-day field exists: time comes from a leading cue in `action_summary` ("Three hours later, …"). |

## 2. Contract

Input: beats list (or `{beats: [...]}`) + story bible. Output (`run_director_pass`):

- `beats` — new list, input never mutated, `order` renumbered;
- `added[]` — `{beat_id, class, anchor_beat_id, framing, action_summary, reason, source_excerpt?, source_beat_id?}`;
- `adjusted[]` — `{beat_id, field, before, after, reason}` (also stored in the beat under `director_pass.adjusted`);
- `rejected[]` — fills that a rule found but would not invent, or that the cap dropped;
- `findings_before` / `findings_after`, `stats_before` / `stats_after` (size histogram, CU share, face share,
  longest CU and tight runs), `fill_ratio`.

Inserted beat shape: `beat_id = <anchor>__dp_<class>N`, `dialogue: null`, `speaker: null`, `source_start_s =
source_end_s =` anchor start (zero source time; plays under the anchor's audio or ambience),
`source_reference: "director_pass gap-fill (no source line)"`, `generability` GREEN/AMBER with reason,
`target_trim_duration_s` 2.5–5 s, `lead_face_required`, and provenance
`director_pass: {inserted: true, class, anchor_beat_id, reason, story_event: false, new_dialogue: false}`.
Re-running on its own output drops earlier inserts first, so inserts never stack.

## 3. Scene geography

- Runs = consecutive beats with the same location, chapter and time (a leading time cue opens a new run).
- **Establishing**: a run that is the first visit to a location in the chapter, or opens a time jump, needs a WS/EWS
  in its first 2 shots (a medium wide shows a person, not the geography). Otherwise insert an environment-only
  `Wide Establishing Shot` (24 mm, `characters_present: []`, text from the location `look_verbatim` first sentence +
  `lighting_mood` + the time cue). Class `time` when a time cue triggered it, else `establish`.
- **Movement**: the same character ends run A and opens run B in the same scene number (SC04_DOOR → SC04_CABIN),
  with no time cue, no exit/arrival verb and no "In/At <place>" opener → insert a `Wide Shot` of the character
  entering B (it also establishes B). Travel direction is fixed per pair of places: A→B left-to-right, B→A
  right-to-left, for the whole film.
- **Screen direction**: per scene, a character's side comes from "Name … screen-left/right" in `camera_angle` /
  `action_summary` (skipping gaze or reach phrases) and `contract.listener_anchor.side`. A change with no crossing
  verb in between is `SCREEN_DIRECTION_FLIP` (finding only; fixing it needs a staging decision).

## 4. Event chains (cause → action → result)

Detected from `action_summary` with a verb table (grab, snatch, rip, toss, drop, push, slap, …):

| Finding | Rule |
|---|---|
| `CHAIN_RESULT_WITHOUT_ACTION` | "has/had just *tossed* …" or "already *dropped*" with no present-tense form of that verb in the 3 previous beats of the scene |
| `CHAIN_SETUP_WITHOUT_ACTION` | lunge / reach / approach with no action verb in this beat or the next 2 |
| `CHAIN_ACTION_WITHOUT_SETUP` | contact verb (grab, slap, shove …) with no setup in this beat or the previous one |
| `CHAIN_ACTION_WITHOUT_RESULT` | release verb (toss, drop, throw …) with no result phrase or repeat of the object in the next 3 beats |

Fill: a **chain step** is inserted only when the result beat itself names actor + verb + object ("Pamela, bored, has
just tossed the ID lanyard onto the galley counter" → "Pamela tosses the ID lanyard onto the galley counter.", placed
right before the result, Medium Wide so the hands stay small, AMBER, with `source_excerpt`). Anything a rule cannot
name (a setup with no visible action, "has given him, …" with no object) goes to `rejected` + findings.

LLM step (behind `DirectorPassConfig.use_drafter`, injected `drafter` callable, stubbed in tests): only for
setup-without-action gaps. A draft must have `action_summary`, `source_excerpt`, `source_beat_id`; the excerpt must be
an exact substring of that beat; a draft with `dialogue`/`narration` is rejected. Off by default.

## 5. Gap-fill rules (15–25 % cap)

All fills are silent (no line, no narration of their own), add no story event, and play under the anchor's audio.

| Class | When | Shot |
|---|---|---|
| `time` / `establish` | §3 | Wide Establishing, empty set |
| `movement` | §3 | Wide, character walks in, fixed travel direction |
| `arrival` | a character joins a run mid-way, was not present or named at this place earlier in the chapter nor in the 2 previous runs, no arrival verb, not on a phone/PA/remote contract mode | Wide, walks in and stops |
| `chain_step` | §4 | Medium Wide, grounded |
| `listener` | 3rd consecutive line of one speaker, addressee (contract or the only other present) in the scene | Medium Shot (not CU), silent listening, `cutaway_type: reaction` |
| `onlooker` | lunge/shove/shout in a run where a crowd is named and no crowd wide follows within 2 shots | Wide Group, no lead |
| `prop_insert` | a line names a ledger prop not shown nearby and `state_tracking` gives its resting state | Insert 100 mm, object alone, no hands |

Cap: `max(1, floor(max_fill_ratio × source beats))`, default 25 %; priority time > establish > chain_step > movement
> arrival > listener > onlooker > prop_insert. The pass never pads to reach 15 %; it reports `fill_ratio`.

## 6. Shot-size budget

Per scene (`scene_id`), beats with `staging`, a `cutaway_type` or in `frozen_beat_ids` (approved stills) are never
re-framed:

1. **Dialogue master first**: an exchange (≥3 lines, ≥2 speakers) with no OPEN shot (OTS/two-shot/wide) before the
   first line → that line becomes `Medium Two-Shot` when ≥2 characters are present.
2. **CU ≤ 25 %** (scenes ≥ 4 beats; else 1): CUs ranked by peak score (tears, freezes, breath, silence, jaw,
   realises…, +1 silent, +1 last beat of scene, +1 short or exclaimed line); the top ones keep CU, the rest loosen.
3. **Face share ≤ 50 %** (MCU+CU+ECU): loosen the weakest MCUs.
4. **Runs**: ≤ 2 CU in a row, ≤ 3 MCU/CU in a row; break at the weakest shot.

Loosen = OTS if the line has an `OTS_FOREGROUND` listener anchor, else Medium Shot, else Medium Wide — never the same
framing as a neighbour of the same single person at the same place (that is a jump cut, also a `JUMP_CUT` finding).

## 7. Blocking / business during lines

`TALKING_HEAD` (INFO): a dialogue beat whose action has ≤ 8 words and no business verb (walk, turn, hold, pour,
adjust, look, …) once names are removed. Phase A reports it; adding business text is a story-adjacent rewrite, so
phase B sends these to the beat author (LLM, grounded in the location `set_facts` and prop ledger) rather than
inventing it in rules. `LONG_MONOLOGUE_NO_LISTENER` and `DIALOGUE_NO_MASTER` are reported and partly fixed (§5, §6).

## 8. `lead_face_required` (for T2)

- Set to `false` on silent WS/EWS/MWS/insert beats and on beats framed from behind ("from behind", "walks away",
  "back to camera"): identity rides on costume, silhouette and continuity, so T2's face gate must not reject them.
- Inserted fills: `false` for establish/time/movement/arrival/chain_step/onlooker/prop; `true` for the listener.
- Never set on dialogue beats or beats that already carry the key: T2 keeps its default there.

## 9. Phase B plug-in (after T1 + T2 merge)

1. After beats are final (preprod), before `compile_shots`: run the pass, write `beats.directed.json` +
   `director_pass_report.json`, compile from the directed file. Gate behind a flag first (`--director-pass`).
2. Copy `findings_after` (WARN) into the preflight report; `CHAIN_*` and `SCREEN_DIRECTION_FLIP` block nothing in
   phase B, they are review items.
3. Pass `frozen_beat_ids` = beats with approved stills/takes, so re-runs never re-frame approved work.
4. T2's face check reads `lead_face_required` from the shot (compile must copy the key through).
5. T1's `duration_s` / trim: fills carry `target_trim_duration_s` and zero source time; T1's timing must treat them
   as silent under the anchor's audio.
6. Muse sends: fills are GREEN/AMBER by construction; chain steps (AMBER) go through the normal still review.

## 10. Black Pilot P0 dry run (copy, not in place)

Input: copy of `D:/film-work/BLACK_PILOT_P0_20261120/beats.json` + `story_bible.json` in a scratch folder.

| | before | after |
|---|---|---|
| shots | 243 | 274 (+31, fill 12.8 %) |
| CU / MCU / MS / OTS / TWO / MWS / WS | 32 / 81 / 57 / 17 / 19 / 9 / 28 | 30 / 73 / 65 / 17 / 19 / 15 / 55 |
| CU share / face share | 13.2 % / 46.5 % | 10.9 % / 37.6 % |
| MISSING_ESTABLISHING / FACE_SHARE / CU_BUDGET | 21 / 6 / 2 | 0 / 0 / 0 |
| compiler `audit_coverage` warnings on compiled shots | 0 | 0 |

Added by class: establish 12, time 7, movement 5, arrival 3, listener 3, chain_step 1. Framing adjusted: 10.
`lead_face_required=false` marked on 37 existing beats. Left as findings: 5 setups without a visible action (incl.
B081, Pamela's lunge, the badge grab is never shown — drafter or Owner), 2 screen-direction flips (B067, B094),
71 talking heads, 12 monologues whose listener is not in the scene (phone calls).
