# Throughput plan: 5-10 wall min per finished film minute (2026-11-25)

Owner goal (2026-11-25): mass production at 5-10 wall minutes per finished film minute, at quality.
Owner decision: longer shots (7-10 s, fewer cuts) are allowed.

## Baseline (projects/farmer25_sample/BENCHMARK.md)
- Full farmer25 first pass: ~49 wall min / film min (preprod ~8, stills ~10, video ~32).
- CH05-06 face-gate redo: ~270 wall min / delivered film min. Almost all of it was rework.
- About 15 clips per film minute: shots use 4.3 s on average. Silent beats generate 5 s and trim to 3.5 s.
- Yield: 23% of gated takes passed the face gate. 38% of slots were usable (Muse outage).

## Model (video only)
Wall per film min = clips_per_min / (6 x accounts x yield) x 7.7 min per wave.
| Case | Clips/min | Accounts | Yield | Video wall/film min |
|---|---|---|---|---|
| now | 15 | 3 | 0.3 | ~21 |
| T1+T2 | 8 | 9 | 0.75 | ~1.5 |
Sustained production is capped by Muse quota (rolling 24 h per account). With 9 accounts that is about 12-17 wall min
per film min around the clock. More accounts is the Owner's call.

## Code facts (scout 2026-11-25)
- Shot length: `screenplay_compiler.py:696` dialogue 10 s; `:773-774` narration 10 s with trim 7.5; `:779-787` silent
  5 s with trim `target_trim_duration_s` (default 3.5, must be <=5). Prompts say "exactly N seconds" (`:724-728`,
  `:801-807`). Beats have no `duration_s` (`preprod.py:403`, `:1242`). Trim fallback in `film_qc_engine.py:1941`,
  min_dur in `muse_studio/cli.py:1248`, the animatic clamps at 4 s (`animatic_builder.py:222`), assembly reads
  `master_assembler.py:747`.
- Face check runs AFTER stills: `autoprod_orchestrator.py` STAGE_2_5_KEYFRAMES (`:541`) comes before
  STAGE_3_PREFLIGHT (`:580`, `kf_face_check`). Nothing rejects a lead framing (wide, small face, head down) before a
  still is drawn.
- The orchestrator is whole-film stage by stage (`autoprod_orchestrator.py:506-797`), with no per-chapter overlap.
- Lane runner: one thread per account. The busy backoff is 60 s (`lane_runner.py:225`, logged as lane_wait), and
  collect polls every 180 s (`:233`). Per-job qc-audit runs from intake (`lane_intake.py:2203`). The Muse project
  lock waits 600 s and then exits 3 (`muse_studio/cli.py:1069-1108`).

## Workstreams
| WS | Goal | Files | Model | Done = |
|---|---|---|---|---|
| T1 long shots | silent/action beats generate 10 s, trim 7-9 s; beat-level `duration_s`; prompts, trim fallback, min_dur and animatic follow | screenplay_compiler.py, preprod.py, film_qc_engine.py (trim fallback only), muse_studio/cli.py (min_dur only), animatic_builder.py | Sonnet | tests pass; compile of a fixture gives fewer, longer shots; risk measured: lead face hold over 7-9 s on existing 10 s dialogue takes |
| T2 framing gate before stills | compose/preflight rejects or restages lead shots the face gate cannot verify (wide, small face, head down, back) BEFORE STAGE_2_5 | autoprod_orchestrator.py, narrative/director.py or a new framing check module, kf_face_check.py | Opus | a lead shot with a WIDE/small-face framing is flagged before any still; tests |
| T4 control overhead | qc-audit never fails on lock (queue or per-job scope); busy backoff and collect poll tuned (event-driven where possible) | muse_studio/cli.py (qc lock only), lane_runner.py, lane_intake.py qc step | Sonnet | no exit-3 qc under concurrent intakes in a test; poll defaults justified |
| T3 pipelining (after T2 merges) | per-chapter overlap preprod -> stills -> video; all accounts in one plan | autoprod_orchestrator.py, lane plan builder | Opus | a 2-chapter dry run shows overlap |
| B benchmark | fresh 3-5 min chapter end to end on the merged tag | - | Sonnet | BENCHMARK row; gate 15 then 10 wall min/film min |

Rules: each WS runs in its own worktree; the coordinator reviews and merges. Tests never touch ~/.afp or providers.

## Reference: published Black Pilot film (Owner: "quality fairly good")
- Published 2026-11-04, Khoia1k57 channel, made with the old Muse + Antigravity workflow (project `D:\Muse\BLACK_PILOT_EXTENDED_FEATURE_FILM`, deleted in the
  one-project merge; only the published folder and the P0 rebuild `D:\film-work\BLACK_PILOT_P0_20261120` remain).
- 19:33 film from a 58 min source. 160 subtitle cues (94 character dialogue, 66 narration), cue mean 7.0 s / median 7.2 s.
- Cut detection (ffmpeg scene > 0.3): 149 cuts, 150 shots, median 7.5 s, mean 7.8 s; 121 of 150 shots >= 6 s, only 10 < 3 s.
  => about 1 shot per cue, ~7.7 clips per film minute. This is the T1 target structure, already proven at acceptable quality.
- The P0 rebuild of the same story in the current pipeline compiled 246 shots, average trim 4.1 s: 1.6x more clips for the same story.
