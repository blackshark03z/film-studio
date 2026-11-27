# agy work packs — 2026-11-27

Written by the coordinator (Claude session local_422d2b37) for the Owner to hand to agy. agy is run by the Owner
only; Claude never calls Gemini or agy. Claude and Codex (gpt-6.1-sol, read-only) review every pack before it
reaches `main`.

Why these four: they are self-contained, need no provider account and no generation spend, do not touch the files
the s3 sample run or wp-mf2 are changing, and are not on the s3 critical path. The s3 sample stays the top
priority (STATUS.md "SCOPE FREEZE"); these packs move the post-s3 plan forward without using the Claude usage
window.

Recommended order if agy runs one at a time: **D → A → B → C**. D makes every later review faster.

---

## Rules for agy (all packs)

**Where to work**
- Work only in your own git worktree, cut from `main`:
  `git -C D:/FilmStudio worktree add D:/film-work/_wt_agy_<pack> -b agy/<pack> main`
- Never edit files in `D:/FilmStudio` itself. The s3 film is being made in that checkout right now.
- Commit on your branch `agy/<pack>` only.
- Never merge, push, rebase, force-push, `git checkout --`, `git restore`, `git clean` or `git stash`.

**What not to touch**
- Never open, print or copy secrets: `.env`, `auth.json`, cookies, tokens, account / lease / GPM files, anything
  under `projects/*/accounts*` or `account*`.
- Never commit `films/`, `projects/`, `uv.lock`, `.env`, or any media.
- `D:/FilmStudio/projects/*` and `D:/FilmStudio/films/*` are read-only. To experiment, copy what you need to
  `D:/film-work/_agy/<pack>/`.
- No network calls to any AI or video provider: no Muse sends, no Flow, no Gemini API from code. No new paid
  services.
- No new third-party dependency in `pyproject.toml` without saying why in the report. Pack A must not need one.
- Keep free space on D: at or above 5.4 GB. Never delete anything through a junction.

**How to change behaviour**
- New behaviour sits behind a flag in the story bible: `world_rules.<flag>`, ON only when the value is JSON `true`,
  default OFF.
  - Pattern to copy: `src/studio_face/kf_insert.py:33` and `src/muse_studio/core/keyframe_composer.py:627`.
- With the flag OFF, every existing output must stay byte-identical. Add a test that proves it.
- Shared code in `src/studio_face/` needs a test in both suites (`tests/` and `src/muse_studio/tests/`).

**Ground every claim in the code**
- Before you write code, write the plan file `D:/film-work/_agy/<pack>/PLAN.md` with three parts:
  - an invariant checklist: what must not change;
  - the files you will change;
  - every factual claim about the existing code, each with `file:line`.
- An earlier agy study had stale and wrong claims, so every claim is checked against the current code.

**Running tests**
- Run targeted tests only, from inside your worktree:
  ```
  export TMP=D:/film-work/_agy/<pack>/tmp TEMP=D:/film-work/_agy/<pack>/tmp
  export PYTHONPATH="$PWD/src:$PWD/tests:$PWD/src/muse_studio/tests"
  D:/FilmStudio/.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider <test files> tests/test_m3_import_boundary.py
  ```
- Known failure to ignore:
  `tests/test_defect_custody.py::test_real_film06_07_08_reviews_still_load_and_gate4_is_unchanged`.
  Pack D investigates it.

**Report when done**
- Write `D:/film-work/_agy/<pack>/REPORT.md` with:
  - branch name and tip sha;
  - files changed;
  - each test command with the last lines of its output (pass and fail counts);
  - the invariant checklist, ticked;
  - the flag name;
  - what is NOT done.
- Then tell the Owner the pack is done.

**Review loop**
- Claude reviews the diff and runs Codex.
- Findings come back as `D:/film-work/_agy/<pack>/REVIEW_r<n>.md`. Fix them on the same branch and update
  REPORT.md.
- At most 2 review rounds. After that, Claude decides: merge, fix it himself, or drop.

---

## Pack D — test-suite reliability (branch `agy/test-reliability`)

**Goal.** Every work package can trust a red test. Today two tests fail only under parallel load, one test has
failed for a long time, and the full Muse suite can run longer than 50 minutes.

**Scope**
1. `src/muse_studio/tests/test_round_a_lane_muse.py::test_a_lane_halt_is_sent_to_the_broker` and
   `tests/test_round_a_ledger.py::test_a_ledger_concurrent_record` pass alone but fail when other suites run at the
   same time.
   - Find the shared resource: tmp paths, ports, timing sleeps, global state, or files under the repo.
   - Fix the test isolation or the race in the code.
   - Never widen a timeout or add a retry just to hide the race.
   - If the race is real in product code, say so in the report and add a test that proves the fix.
2. `tests/test_defect_custody.py::test_real_film06_07_08_reviews_still_load_and_gate4_is_unchanged`: find why it
   fails and classify it.
   - (a) The test depends on local files that are not in git. Make it skip with a clear reason when they are
     absent.
   - (b) The code regressed. Report the commit that broke it (`git log -S` / bisect on a copy). Do not fix the
     product code in this pack.
3. Runtime map: write the 30 slowest tests (`--durations=30`) into REPORT.md.
   - Propose a `slow` marker split, or real speed-ups that do not lower what a test checks.
   - Apply only changes that keep every assertion.

**Done when**
- Each of the two flaky tests passes 5 times in a row while the other suite runs in parallel. Show the commands
  and their output.
- The custody test is either fixed as in (a) or reported as in (b).

**Out of scope:** changing product thresholds or deleting tests.

---

## Pack A — OTIO export of the final timeline (branch `agy/otio-export`, flag `world_rules.otio_export_v1`)

**Goal.** A side output of the Muse master: an OpenTimelineIO JSON file of the final edit, so an editor can open
the cut in DaVinci Resolve or Premiere. Plan item LATER "OTIO export" in
`docs/production/FINAL_CRAFT_PLAN_20261127.md`.

**Where the data is**
- `src/muse_studio/core/master_assembler.py` `assemble_project` (line 1037) builds `timeline_items` and
  `timeline_cursor_s`.
- Dissolves are rendered at line ~1684 (`_render_dissolve_runs`).
- Chapter spans: `chapter_spans`. Subtitles: `.srt` at line ~1859.
- The existing CapCut side output (line ~1966, `capcut_draft`) is the model to follow: it writes a sidecar next to
  the master and adds its path to `report`.

**What to build**
- A new module `src/muse_studio/core/otio_export.py` that writes `<master>.otio` as plain JSON in the OTIO schema
  (`Timeline.1`, `Stack.1`, `Track.1`, `Clip.2`, `ExternalReference.1`, `Transition.1`, `Marker.2`,
  `RationalTime.1`, `TimeRange.1`).
  - Do not add the `opentimelineio` package as a dependency.
- Tracks:
  - V1: one clip per timeline item. The media reference points to the normalized clip, with the source range =
    trim in/out. Dissolves become `Transition.1`.
  - A1: master mix.
  - A2 / A3: dialogue and M&E stems, when present.
- Chapter markers. Frame rate taken from the master.
- One call from `assemble_project`, only when the flag is ON. Add `report["otio"]`.

**Tests** (new `src/muse_studio/tests/test_otio_export_v1.py`)
- The schema is well-formed.
- Clip count and order match `timeline_items`.
- Clip durations sum to the master duration within one frame.
- Dissolve in maps to a transition out.
- With the flag OFF, no file is written and `report` is unchanged.
- If `opentimelineio` happens to be installed, read the file back with it; otherwise skip that one test.
- Also run `test_srt_export.py` and `test_v4_post_and_delivery.py`.

**Out of scope:** Resolve round-trip and re-import of edits.

---

## Pack B — SDH subtitles sidecar (branch `agy/sdh-subtitles`, flag `world_rules.sdh_v1`)

**Goal.** An SDH (subtitles for the deaf and hard of hearing) `.sdh.srt` next to the normal `.srt`. Plan item LATER
"SDH".

**Where the data is**
- `src/muse_studio/core/delivery_packager.py:250` `build_srt_entries` builds dialogue cues: Netflix spec, at most
  42 characters per line, at most 2 lines, trim-aware, Whisper word times.
- It is called at `master_assembler.py:1855` with `srt_shot_specs`.
- Speaker, offscreen / `PHONE` tag, ambience and foley cues live in the shot specs and the sound plan. Find the
  exact fields and cite `file:line` in PLAN.md.

**What to build**
- A separate builder, e.g. `build_sdh_entries`. Do not change `build_srt_entries` output.
- Rules:
  - Speaker label when the speaker is off screen or not the framed face: `[ANNA] ...`, or `[ANNA, ON PHONE]`.
  - Sound cues for story-relevant sounds that have no dialogue over them: `[door slams]`, `[rain]`.
  - Music cue `♪` only where the score starts or stops.
  - Keep the 42 x 2 limits and the minimum gap rules of the normal SRT.
- Written only when the flag is ON.

**Tests** (new `src/muse_studio/tests/test_sdh_v1.py`)
- Offscreen speaker gets a label; an on-screen single speaker does not.
- Sound cue appears only in a gap with no dialogue.
- Line limits hold.
- The normal `.srt` is byte-identical with the flag ON and OFF.
- Also run `test_srt_export.py`, `test_wp_q_delivered_srt.py` and `test_srt_diarizer.py`.

**Out of scope:** translation and multilingual subtitles (they need a model call; decided later).

---

## Pack C — benchmark report for NEXT-11 (branch `agy/bench-report`)

**Goal.** One command that prints the Owner's metric for a finished film: wall minutes per accepted film minute, with
first pass and total (rework) shown apart. The metric is defined in `docs/production/THROUGHPUT_PLAN.md` (Phase 5
and the metric line near 155), with a target of 5–10. It also defines a fixed regression shot set file.

**Existing tools to reuse, not rewrite**
- `tools/bench_stages.py`: per-stage timing from `timings.jsonl` plus lane `runner_state.json`.
- `tools/lane_wall_breakdown.py`: union wall per stage.
- `tools/bench_take_window.py`.
- The master lock file `master_lock.json` (`master_assembler.py:818`), which holds the duration of the delivered
  master.

**What to build**
- `tools/bench_report.py <muse_project> [--json OUT]`.
- Wall time is preprod start → delivery: the union of all stage rows.
- Accepted screen seconds come from the master lock.
- Split first pass from rework using take attempt numbers / redo rows. Cite the fields you rely on.
- Per-stage share of the wall, and the top 5 time sinks.
- `docs/production/BENCH_SHOT_SET.md`: a fixed list of about 12 regression shots (dialogue two-shot, OTS, insert,
  walk-and-talk, crowd, prop hand-off, night, rain, phone call, silent reaction, establishing, credits).
  - Each with the existing shot id it is taken from (farmer25 / Black Pilot films are read-only sources) and what it
    tests.

**Tests** (`tests/test_bench_report.py`)
- A synthetic `timings.jsonl` plus master lock in a tmp dir gives the expected numbers, including overlapping
  parallel rows counted once.
- The tool is read-only: it writes nothing under the project.

**Out of scope:** running a benchmark film (that waits for the s3 sample).

---

## Not given to agy (and why)

| Item | Why it stays here |
|---|---|
| s3 sample run | Needs the Muse accounts and Owner-delegated approvals. |
| wp-mf2, NEXT-12 | Same preprod files s3 depends on. |
| Muse last-frame verify (`take_chaining.py:55`) | Overlaps the paused scene-boundary branch. |
| Paused WPs (NOW-6, NEXT-9, NEXT-10, NEXT-13) | Half-reviewed Claude branches; a second author would split ownership. |
| ADR / voice clone, C2PA signer, video-to-foley, V2V/pose, 3D previz | Need accounts, models or Owner decisions. |
