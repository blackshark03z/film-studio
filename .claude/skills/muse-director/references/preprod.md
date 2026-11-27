# Fast pre-production (stages 1-3a in code + subagents)

Turns an SRT or script into a compiled, generability-rated `shots_manifest.json` in about 20 min for a 25-min film
(about 5 min for 2 min). The LLM work is done by Claude Code subagents reading task files; there is no API key and no
provider. Code does everything a rule can decide. `<P>` = the project folder; pass file arguments as absolute paths.
Prefix: `python -m muse_studio.cli preprod ...` (UTF-8 output).

## Recipe

| # | Step | Command / who | Output |
|---|---|---|---|
| 1 | Prepare | `preprod prepare <P> --srt <abs srt> [--chapters F] [--target-minutes N]` | `preprod/segments.json`, `preprod/chapters/<CH>.md` + name index, per-chapter time budgets, `tasks/bible_task.md`, `tasks/chunk_NN_task.md`, (with a target) `tasks/condense_<CH>_task.md` |
| 2 | Condense (only with `--target-minutes`) | one subagent per `condense_<CH>_task.md`, in waves; then `preprod condense-apply <P> [--tolerance 0.25]` | keeps only the chosen segments, rebuilds bible and chunk tasks; chapters off budget or with bad answers are listed for re-run |
| 3 | Bible | one subagent on `tasks/bible_task.md` | `preprod/answers/bible.json` |
| 4 | Beats | `preprod axis <P>` (also run by `waves` and `run_with_callable`) copies the bible's screen axis into every chunk brief; then one subagent per `tasks/chunk_NN_task.md`, **in waves** (see Batching), they read the bible answer | `preprod/answers/chunk_NN.json` |
| 5 | Finish | `preprod finish <P> [--audio-mode ...] [--cinematic-cutaways] [--force]` | validate, merge with contract defaults, coverage, compile, rate, auto-restage RED, recompile -> `beats.json`, `story_bible.json`, `shots_manifest.json`, `generability_review.md`, `preprod_report.json` |
| 6 | Review gate | `preprod review <P>` (exit 2: writes `preprod/review/review_<lens>_<CH>_task.md`) -> one subagent per task, in waves (`preprod waves <P> --stage review`) -> `preprod review <P>` again | `PREPROD_REVIEW.json`, `PREPROD_REVIEW.md`; exit 0 = keyframes may start |
| 7 | Director loop (only with `model_first_preprod_v1`) | `preprod auto <P>` drives steps 1-6 and the loop; answer each task it prints, re-run until it exits 0/7/8 (see Model-first preprod) | `preprod/answers/director_patch_rNN.json`, `preprod/director/MODEL_FIRST_REPORT.json` |

Subagent prompt: "Read the task file <abs path to the *_task.md> and do exactly what it says. Write only the answer
JSON file it names." Use the exact task file name; a subagent given a bare chunk name has written to the wrong file.

## Batching: probe, then waves (usage limit)

Ten parallel subagents drained the shared 5-hour usage limit in farmer25. Never fan out a whole stage at once.
`preprod waves <P> [--stage chunks|condense|review] [--wave-size 4] [--limit-hit "<error text>"]` plans it and writes
`preprod/checkpoint.json`: `done`, `pending`, `waves` (bible, then ONE probe unit, then waves of `--wave-size`),
`next_wave`, `usage_limit`. Exit 1 = a wave is pending (its task files are printed), 0 = nothing pending.

1. Run `waves`; start one subagent per task file of `next_wave` (bible first, then the probe, then each wave of 3-4).
2. When the wave has answered, run `waves` again; units with an answer file (and not rejected by `finish`) are skipped.
3. A usage-limit error (`5-hour limit`, `429`, `rate_limit`): stop launching, run `waves ... --limit-hit "<text>"`
   (it records the reset note), and resume with the same command after the reset. Nothing already answered is redone.

A unit is a chunk (`chunks`), a chapter (`condense`) or a chapter with its 3 lens tasks (`review`). In code,
`run_with_callable(..., wave_size=N)` does the same for a pluggable `llm_callable` and returns `stopped="usage_limit"`.

## Exit codes

`finish`: 0 ok, 2 answers missing, 3 answers rejected, 4 coverage hole, 5 compile or overwrite guard (`--force`).
`axis`: 0 every chunk brief carries the bible axis, 5 a brief lacks, reverses or is stale against it (`--check` only verifies).
`review`: 0 clear, 2 lens answers missing (or tasks just written), 3 answers rejected, **6 HARD findings still open:
do not start keyframes**. After 2/3 re-run only the listed answer files.

## Screen axis (L48)

The axis and blocking come from the bible, never from prose or from the agent. `prepare` writes a placeholder
`AXIS:BEGIN..AXIS:END` block into each chunk brief (the bible does not exist yet). Once `answers/bible.json` is valid,
`preprod axis <P>` replaces it with the canonical block: per character `axis_gaze` and the side they stand on when
facing a partner, the face-to-face pairs, and the location `set_facts` verbatim. `preprod waves` and
`run_with_callable` do this before any chunk agent starts, so the brief cannot be hand-written or reversed.
`preprod axis <P> --check` fails (exit 5) on a missing, placeholder or differing block. The review gate then checks
every beat (`AXIS_MISMATCH`, HARD): `opening_state` / `action_summary` side claims, `gaze` and `listener_side`
against the bible. A mismatch blocks keyframes (exit 6); fix the beat, never the bible, unless the bible is wrong.

## Review gate

Runs after the first compile and before any still. Three lenses per chapter: continuity, story flow, generability.
Deterministic checks run first (free); lens agents add what a rule cannot see.

- Patch whitelist (continuity and generability lenses only): `opening_state`, `action_summary`, `framing`, `gaze`,
  `camera_angle`, `subtext`, `characters_present`. Never dialogue or narration. Story flow is report-only.
  With `world_rules.review_s1_v1: true` (JSON true only) story flow may patch the same fields too, and a lens finding of
  a ship-blocking class (time/day/night, opening/state mismatch, arrival/appear/exit, must_show, custody/prop/locked,
  unestablished/unplanted; matched by word on the class name) is HARD: it blocks (exit 6) until its patch is applied or
  the lead waives it in `preprod/review/waivers.json` `{"waivers":[{"key":"<key in PREPROD_REVIEW.md>","reason":"..."}]}`
  (a waiver without a reason waives nothing; a re-worded finding needs a new key). Two patches on one beat field: the
  blocking one wins, the other stays open. `summary.lens` counts HARD/WARN/open per lens. Checks version 4.
- Cache key (D30): `review_state.json` stores `chapter_hashes` and `bible_hash` from the moment the chapter views and lens tasks
  were written. When beats or the bible changed since (a lead edit, a re-run of `finish`), the gate moves that chapter's answers to
  `preprod/answers/stale/`, rewrites views and tasks, exits 2 and reports `stale_lens`; no cached lens verdict is ever reported for
  changed beats, and `lens_pending` keeps keyframes blocked (and `--code-only` at exit 2) until a full run has fresh answers. The
  gate's own patches re-key the state. A state written before D30 has no hashes: run `--prepare` once and move its answers aside.
- Patch check and film-wide must_show (D31, D32): before a lens patch is applied the gate runs the beat checks (axis, opening_state
  cast, location, staging) on the beat as the patch would leave it; a patch that adds a HARD is rejected with the answer file (exit 3,
  `patch rejected: ...`), nothing is written, and the lines are appended to the lens task under `Gate feedback` for the model to answer
  again. The chapter view marks each must_show `covered by B0xx (CHxx, segments ...)` or `NOT covered by any beat`, counted film-wide;
  a must_show finding about an item another chapter already covers becomes WARN `COVERAGE_ELSEWHERE` (no patch). Both unflagged.
- One fix round: patches applied to `beats.json` (its sha in `preprod/manifest.json` is refreshed, so `finish` still
  treats the file as its own), recompile, re-rate, restage RED. A HARD that is still failing, or a HARD lens finding with
  no applied patch, stays open (exit 6) and is written to `PREPROD_REVIEW.md`. Fix it upstream, then re-run the gate;
  `--prepare` rewrites the lens tasks after a new `finish`; `--code-only` runs only the rules.
- HARD code classes: `SPEAKER_NOT_PRESENT` (auto-fixed once: speaker added to the cast), `SPEAKER_UNKNOWN`,
  `OPENING_STATE_UNLISTED_CHAR`, `LOCATION_UNKNOWN`, `LOCATION_JUMP`, `SOURCE_TIME_REGRESS`, `PROP_AFTER_REMOVAL`,
  `MUST_SHOW_UNSHOWN`, `LOOK_TOKEN_DRIFT` (primary character only), `LOCATION_LOOK_DRIFT`, `BEAT_WITHOUT_SHOT`,
  `RED_SHOT_OPEN`, `AXIS_MISMATCH` (beat contradicts the bible screen axis, L48). `ADDRESSEE_MISSING` (HARD with `addressee_v1`, else WARN; skipped for hand-pack beats with a `contract`),
  `PRESENCE_CUT_HIDDEN` (HARD with `presence_edge_v1`, else WARN; no waiver), `STALE_LOCKED_BEAT` (only with `world_rules.stale_lock_v1`: a beat locked by a still or take whose source was edited keeps its old staging; also exit 6 of `compile`/`finish`; `cli unlock-stale <P> [--apply] [--beats ...]` frees it, L80). WARN: `CAST_OVER_FRAME`,
  `DAY_NIGHT_CONTRADICTION`, `DUPLICATE_ACTION`, `PROP_NO_CUSTODY`. Each HARD class is a lessons row (L50-L54).
- A green gate means the declared rules hold and the lens agents found nothing, not that the film is good. The Owner or
  `film-creative-review` still judges stills and takes.

## Model-first preprod (`model_first_preprod_v1`, default OFF)

### WP-MF2 pre-production fixes (`mf_pipeline_v2`, default OFF)

Opt in separately with `world_rules.mf_pipeline_v2: true` (JSON true only). A re-finish carries the flag.
Missing/false preserves the legacy output and fingerprint; enabling model-first alone does not enable MF2.

- Review re-segments the SRT and checks the selected project segments (including their original full-list rows).
  A stale segment spanning two speaker turns is HARD/S1 `SEGMENT_SPEAKER_MERGE`, never waivable. Condensed-out
  segments do not block. Unreadable/malformed source inputs are HARD `SEGMENT_SOURCE_UNREADABLE`.
  Auto stops BLOCKED without director rounds for these findings: restore the source if necessary, re-run
  `preprod prepare`, condense if used, and the bible/chunk waves. A beat patch cannot split a source segment.
- RED `__mf_` beats restage themselves, preserving their parent. `__dp_*` restaging stays as before.
  `RED_SHOT_OPEN` includes the RED families and evidence. Bridge prop windows match their own exact id or a
  range extending beyond the parent; the parent's single-beat/end-of-range entry does not match the bridge.
  Compilation, causal state, take chaining and reference-pack selection share this matcher.
- Auto fingerprints include the pre-production code SHA plus source/segment inputs, so a code or source-check
  input change invalidates cached finish/review. A code change re-runs all lenses; no code-only shortcut exists.

Offline verification and remaining runtime limits: [WP-MF2 status](../../../../docs/muse/WP_MF2_STATUS.md).

### Model-first director loop

Owner 2026-11-27: preprod ends with zero open findings and no hand edits; code only measures and hands every failure
to the model. Turn it on with `world_rules.model_first_preprod_v1: true` in the bible answer (a re-finish keeps it).
With the flag `finish` also writes the directing flags (blocking, presence, causal/character state, location graph,
prop holder, payoff, addressee, ...) into `world_rules`; an explicit `false` stays.

- `preprod auto <P> [--srt F] [--wave-size 4] [--no-director] [--force]` = prepare -> bible/chunk waves -> finish ->
  review -> director loop -> report. Exit 2 = WAIT: it prints the task files to answer (same subagent prompt as above);
  answer them, run it again. It resumes from `preprod/director/auto_state.json`. It refuses when takes exist unless
  `--force`.
- Director round N: `preprod/director/director_task_rNN.md` lists ALL open findings (code + every lens, every severity,
  key `source|class|beat|shot`) over the whole film. **Run it on one subagent with model opus**; it writes
  `preprod/answers/director_patch_rNN.json`: one patch for all findings plus cross-chunk continuity (presence in/out,
  prop custody and places, time of day, travel, unplanted elements, duplicate beats, must_show, addressee).
- Patch ops: `set` (whitelisted beat fields only), `merge`, `split`, `insert_bridge` (silent beat), `location_graph`
  (edges for every location change, `time_variants` for every time of day), `character_state`, `must_show`
  (plant/payoff/carrier_shot), `prop` (`locations` and/or `holder_tracking` {beat or chapter id: character id or
  "none"} of a props_ledger entry), `scene_blocking` (present + marks per scene),
  `owner_question` (anything that would change the source words or meaning), `waive` (S2/S3 only, with a reason).
  Source text (dialogue, narration, segment use) is never patchable: such a patch is rejected and the task re-issued
  (3 rejects -> stop). Every segment stays used exactly once; unchanged beats keep their ids.
- Story facts (item 2): with the flag a money / deadline / stake fact that no spoken line, voice-over or on-picture text
  carries (typically the narration of a SILENT_ACTION shot) is HARD `MISSING_CARRIER` on its beat. The model fixes it
  with `set` `scene_card_overlay` (one line, at most 64 characters, only facts the source states; an invented number
  is rejected) and may add a silent `insert_bridge` close-up of the document. A card the master cannot show long
  enough to read (25 chars/s, window at most 2.6 s) is HARD `CAPTION_UNREADABLE`. A HIGH fact stated only by a line
  condense dropped is HARD `CONDENSE_DROPPED_FACT` on the next kept beat (a pipeline loss, never waived): the model
  restores it in that line's words (the caption guard reads `segments_full.json`). `assemble` then runs the story-fact
  audit on the master (cards credited from its `master_lock.json`, carriers only from shots in its timeline): a HIGH
  fact without a carrier (condensed-out ones included), a card too short to read, an unread SRT or an unverified lock
  fails the master (exit 1, `STORY_FACT_MISSING`, report `MASTER_OUTPUT/story_fact_audit.json`).
- Carried into each compiled shot (flag on only; director_pass inserts excluded): `must_show` [{index, what, roles:
  plant/payoff/carrier}], `enters` / `exits` from the beat blocking, `prop_holder` {prop: {in, out}} (prop_holder_v1),
  `addressee` and `listener_anchor` {mode, side, character}.
- Patches are replayed by every `finish` in order (`lens_patch_r00`, `director_patch_r01`, `lens_patch_r01`, ...); one
  that no longer applies stops `finish` with exit 5 naming the file.
- Loop: at most 3 rounds; a round with the same open findings stops early. Exit 0 PASS (none open), 7 WARN (S2/S3 open
  or waived), 8 BLOCKED (S1 open), 3 answer rejected, 5 error. The one-line summary names the verdict, open S1/S2/S3,
  waivers and owner questions; `MODEL_FIRST_REPORT.json` keeps the per-round counts. Never report a BLOCKED film as done.

## Rules

- `prepare` and the answer folders are the only state: re-running a step with unchanged inputs is safe; a new source or a
  new `--target-minutes` moves stale answers aside.
- Tests and benchmarks run on scratch copies in the OS temp folder, never in a live project or a lane.
- Never read a whole SRT in one agent: the chapter files exist so no agent opens more than one chapter.
