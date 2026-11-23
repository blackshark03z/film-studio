# Fast pre-production (stages 1-3a in code + subagents)

Turns an SRT or script into a compiled, generability-rated `shots_manifest.json` in about 20 min for a 25-min film
(about 5 min for 2 min). The LLM work is done by Claude Code subagents reading task files; there is no API key and no
provider. Code does everything a rule can decide. `<P>` = the project folder; pass file arguments as absolute paths.
Prefix: `python -m muse_studio.cli preprod ...` (UTF-8 output).

## Recipe

| # | Step | Command / who | Output |
|---|---|---|---|
| 1 | Prepare | `preprod prepare <P> --srt <abs srt> [--chapters F] [--target-minutes N]` | `preprod/segments.json`, `preprod/chapters/<CH>.md` + name index, per-chapter time budgets, `tasks/bible_task.md`, `tasks/chunk_NN_task.md`, (with a target) `tasks/condense_<CH>_task.md` |
| 2 | Condense (only with `--target-minutes`) | one subagent per `condense_<CH>_task.md`, all in parallel; then `preprod condense-apply <P> [--tolerance 0.25]` | keeps only the chosen segments, rebuilds bible and chunk tasks; chapters off budget or with bad answers are listed for re-run |
| 3 | Bible | one subagent on `tasks/bible_task.md` | `preprod/answers/bible.json` |
| 4 | Beats | one subagent per `tasks/chunk_NN_task.md`, all in parallel (they read the bible answer) | `preprod/answers/chunk_NN.json` |
| 5 | Finish | `preprod finish <P> [--audio-mode ...] [--cinematic-cutaways] [--force]` | validate, merge with contract defaults, coverage, compile, rate, auto-restage RED, recompile -> `beats.json`, `story_bible.json`, `shots_manifest.json`, `generability_review.md`, `preprod_report.json` |
| 6 | Review gate | `preprod review <P>` (exit 2: writes `preprod/review/review_<lens>_<CH>_task.md`) -> one subagent per task, parallel -> `preprod review <P>` again | `PREPROD_REVIEW.json`, `PREPROD_REVIEW.md`; exit 0 = keyframes may start |

Subagent prompt: "Read the task file <abs path to the *_task.md> and do exactly what it says. Write only the answer
JSON file it names." Use the exact task file name; a subagent given a bare chunk name has written to the wrong file.

## Exit codes

`finish`: 0 ok, 2 answers missing, 3 answers rejected, 4 coverage hole, 5 compile or overwrite guard (`--force`).
`review`: 0 clear, 2 lens answers missing (or tasks just written), 3 answers rejected, **6 HARD findings still open:
do not start keyframes**. After 2/3 re-run only the listed answer files.

## Review gate

Runs after the first compile and before any still. Three lenses per chapter: continuity, story flow, generability.
Deterministic checks run first (free); lens agents add what a rule cannot see.

- Patch whitelist (continuity and generability lenses only): `opening_state`, `action_summary`, `framing`, `gaze`,
  `camera_angle`, `subtext`, `characters_present`. Never dialogue or narration. Story flow is report-only.
- One fix round: patches applied to `beats.json` (its sha in `preprod/manifest.json` is refreshed, so `finish` still
  treats the file as its own), recompile, re-rate, restage RED. A HARD that is still failing, or a HARD lens finding with
  no applied patch, stays open (exit 6) and is written to `PREPROD_REVIEW.md`. Fix it upstream, then re-run the gate;
  `--prepare` rewrites the lens tasks after a new `finish`; `--code-only` runs only the rules.
- HARD code classes: `SPEAKER_NOT_PRESENT` (auto-fixed once: speaker added to the cast), `SPEAKER_UNKNOWN`,
  `OPENING_STATE_UNLISTED_CHAR`, `LOCATION_UNKNOWN`, `LOCATION_JUMP`, `SOURCE_TIME_REGRESS`, `PROP_AFTER_REMOVAL`,
  `MUST_SHOW_UNSHOWN`, `LOOK_TOKEN_DRIFT` (primary character only), `LOCATION_LOOK_DRIFT`, `BEAT_WITHOUT_SHOT`,
  `RED_SHOT_OPEN`. WARN: `ADDRESSEE_MISSING` (skipped for hand-pack beats with a `contract`), `CAST_OVER_FRAME`,
  `DAY_NIGHT_CONTRADICTION`, `DUPLICATE_ACTION`, `PROP_NO_CUSTODY`. Each HARD class is a lessons row (L48-L52).
- A green gate means the declared rules hold and the lens agents found nothing, not that the film is good. The Owner or
  `film-creative-review` still judges stills and takes.

## Rules

- `prepare` and the answer folders are the only state: re-running a step with unchanged inputs is safe; a new source or a
  new `--target-minutes` moves stale answers aside.
- Tests and benchmarks run on scratch copies in the OS temp folder, never in a live project or a lane.
- Never read a whole SRT in one agent: the chapter files exist so no agent opens more than one chapter.
