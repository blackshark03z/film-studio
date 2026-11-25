# Throughput + directing plan: 5-10 wall min per finished film minute, film-like staging (2026-11-25)

Owner goal (2026-11-25): mass production at 5-10 wall minutes per finished film minute, at quality.
Owner decision: longer shots (7-10 s, fewer cuts) are allowed.
Owner 2026-11-25: keep what works in the published Black Pilot film (long shots, 1 clip per cue), but improve the
directing: it has too many face close-ups, action/event chains that are out of order or skip steps, and it is not
staged like a real film. Do not only shoot what the script says: find the gaps and add shots that make the film read
naturally (see T5).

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
| T5 director pass (quality track) | see section below | NEW module only in phase A; wiring after T1+T2 merge | Opus | see below |
| B benchmark | fresh 3-5 min chapter end to end on the merged tag | - | Sonnet | BENCHMARK row; gate 15 then 10 wall min/film min |

Rules: each WS runs in its own worktree; the coordinator reviews and merges. Tests never touch ~/.afp or providers.

## Reference: published Black Pilot film (Owner: "quality fairly good")
- Published 2026-11-04, Khoia1k57 channel, made with the old Muse + Antigravity workflow (project `D:\Muse\BLACK_PILOT_EXTENDED_FEATURE_FILM`, deleted in the
  one-project merge; only the published folder and the P0 rebuild `D:\film-work\BLACK_PILOT_P0_20261120` remain).
- 19:33 film from a 58 min source. 160 subtitle cues (94 character dialogue, 66 narration), cue mean 7.0 s / median 7.2 s.
- Cut detection (ffmpeg scene > 0.3): 149 cuts, 150 shots, median 7.5 s, mean 7.8 s; 121 of 150 shots >= 6 s, only 10 < 3 s.
  => about 1 shot per cue, ~7.7 clips per film minute. This is the T1 target structure, already proven at acceptable quality.
- The P0 rebuild of the same story in the current pipeline compiled 246 shots, average trim 4.1 s: 1.6x more clips for the same story.

## T5: director pass (quality track, Owner 2026-11-25)
Problem (Black Pilot, Owner): too many face close-ups; action chains out of order or skipping steps; not staged like a
real film; the film shoots only what the script says.
Goal: a stage between beats and compile that thinks like a director, adds the missing shots, and is checked by rules.
- Scene geography: each scene has a location map (who and what is where). A new location or time opens with an
  establishing shot, and screen direction is kept (180-degree rule) across cuts.
- Event chains in order: each physical event is shown cause -> action -> result. A badge snatch, for example, is
  approach -> grab -> rip -> reaction -> badge on the floor. No result shown without its cause, no time jumps inside
  one scene.
- Gap-fill: add non-script shots where a real film would have them: arrivals and exits, walking between places, time
  passing, environment, props and hands, onlookers' reactions, the listener during a line. Cap: about 15-25% of shots.
  They are silent or play under narration. No new story events, no new dialogue (story changes stay with the Owner).
- Shot-size variety: a budget per scene (for example CU <= 25%, MS/MCU ~40%, WS/OTS/two-shot ~35%) and no more than 2
  CUs in a row. Dialogue scenes follow master -> OTS -> singles, with close-ups saved for emotional peaks.
- Performance and blocking: characters do physical business during lines (no talking heads), the listener reacts, and
  people move through the set.
- Checks: deterministic validators for the shot-size histogram, consecutive CUs, an establishing shot per location,
  screen direction, and each action event having its setup and result. Failures are reported at preflight, before stills.
- Builds on existing code: `film_pipeline/director_blocking.py` (camera coverage plan), `film_pipeline/drama/coverage.py`,
  muse directing/staging state inserts (`tests/test_directing_staging.py`), `narrative/director.py` shot grammar.
  Phase A maps these and reuses them; no parallel second system.
- Throughput: added shots add screen time as well (~7 s each), so wall per film minute stays about the same.
  Clips per film minute stay around 8.
- Interaction with T2: wides and back/insert shots are allowed and needed. A lead in a wide is marked
  `lead_face_required: false` when identity is carried by costume and continuity. The face gate must not push the
  film to close-ups.
- Phases: A = design doc + standalone module + tests (no edits to T1/T2 files). B = wiring into compile/preflight after
  T1+T2 merge. C = benchmark chapter judged with the film-creative-review rubric against Black Pilot, Owner decides.

## Order (keep it simple) — revised 2026-11-25 ~14:00 after the Owner's "Muse can do 10 s" finding
Control rules (Owner: "tránh rối tung"):
- At most 3 code workstreams in flight. A new finding never starts work by itself: it goes into the Intake list
  below and is triaged only at the end of the current phase.
- One merge gate per phase: Codex read-only review with no HIGH, the coordinator's test run, then push and a runtime tag.
- Nothing from outside (external skills, audit ideas) enters the pipeline without a cheap real probe that proves
  it beats what we run now. Unproven = stays in Intake.
- Pre-check before implementation (Owner 2026-11-25). Phase 1 needed 9 Codex rounds; 6 of its 7 HIGHs were
  invariants the brief never stated (resume keeps pending work, old projects not blocked, flag OFF = baseline,
  never report OK with work pending, Owner framing rule), 2 of them introduced by a fix. So:
  (a) every executor brief carries the invariant checklist below, each invariant with a test written first;
  (b) a Codex read-only pre-review of the brief/design (one run, stop rule) for risky WPs only: gates or QC
      verdicts, lane/state/resume, orchestrator, more than one module, or any Muse spend (probe batch design).
      Small mechanical fixes skip it. The post-implementation Codex review stays: it catches code bugs.
  Invariant checklist: resume/restart restores every pending obligation; existing projects with approved
  stills/takes are never blocked, renumbered or re-sent; flag OFF behaves as baseline; any change to an evaluated
  result bumps its cache/engine version; no run reports OK while work is pending or failed; Owner rules hold
  (never tighten framing, request 10 s, no new story); a fix re-checks the invariants, not only the finding.

Phase 1 — finish what is in flight (no new work)
  T1 long shots, T2 framing gate, T4 overhead: fix the Codex findings, re-review, merge, push, tag -12.
  T5-A director pass is merged (module only, not wired).
Phase 2 — find out what we got wrong about Muse (read-only, runs during phase 1)
  M-audit (Codex): every pipeline constant that depends on a Muse capability, against the evidence in
  docs/muse/research/Bao-cao-tong-hop-kiem-chung-Muse-FINAL.md, our own takes and memory muse-video-limits.
  S-review: the 4 external Muse skills (Owner 2026-11-25), each idea marked ADOPT / HAVE / REJECT / UNPROVEN.
  Output: one ranked gap list, written into this file under Phase 3. No code yet.
Phase 3 — one batch of fixes, ranked (decided 2026-11-25 from the M-audit D:/film-work/_codex/muse_audit_out.md and
  the S-review). Owner confirmed 2026-11-25: Muse renders every
  shot at 10 s natively; shorter or longer clips are the Muse agent cutting or joining renders. So a 5 s request
  is a 10 s render cut down by the agent (farmer25: 274 clips at 5.0 s), and we then trimmed again to 3.5 s: about
  two thirds of each paid render thrown away on silent shots. Rule from now: always request 10 s and choose the
  window ourselves (inserts and reactions too: a short use is our edit, not a short request).
  3A quick logic fixes, one executor, no Muse spend:
     - request 10 s for every shot (`screenplay_compiler.py:151-222` silent_clip_plan: drop the 5 s request; inserts,
       reactions, close-ups keep their short trim 2.5-4.5 s chosen from the 10 s take; prompt timing written for
       10 s). Keeps T1's trim rules; the `long_shots` flag then only controls the long 8 s trim on silent beats.
     - lines of 3 characters or fewer treated as silent (`film_qc_engine.py:1729`, ASR gate `:1821`): "No." / "Go!" must
       take the dialogue path (audit row 4).
     - one word budget: chunker ~20 words (`preprod.py:450`) vs ingestor 26 (`script_ingestor.py:177`) vs compiler
       capacity 2.4 w/s over ~8.5 s (`screenplay_compiler.py:115-144`); 26 words overruns the clip (row 10).
     - read the effective lease cooldown (`broker.py:260`, `AFP_LEASE_COOLDOWN_S`, default 60 s) and quota
       `reserve_pct` 10% / per-account caps (`broker.py:98-107`, `:725`) on the real accounts; change only what is
       wrong (rows 8, 17).
     - warn when the keyframe/video refs drop a present character (`characters_present[:2]`,
       `keyframe_composer.py:423`, `:480`) instead of failing silently (row 3).
  3B beats sized for 7-10 s screen time at the chunker (row 1), together with T5-B wiring of the director pass.
     Measured on P0 (2026-11-25): 137 dialogue beats (median 11 words, ~4.6 s), 106 silent (2-5 s trims). Joining
     same-speaker lines rarely fits 8.5 s, so the lever is a deterministic post-chunk pass, not the LLM prompt:
     business + the same character's line in one clip, and silent chains of up to 3 beats in one 10 s render
     (prototype 243 -> 210). Old merge failed because "close" matched Medium Close-up and silent pairs needed
     identical text. Brief: D:/film-work/_codex/brief_p3b.md (Codex pre-review). Merge stays OFF until 3C proves
     the merged shot types; the director pass goes ON for new projects. Fill trims raised for 10 s requests.
  3C one probe batch, at most 2 x 6 slots on one account, settles the open capability questions together
     (adds from 3B: 2-3 ordered silent actions in one 10 s clip; a character's business then their line):
     one 10 s silent clip with 2-3 timed sub-beats vs
     separate clips (low-risk actions); text-to-video for an empty establishing shot vs keyframe-first; dialogue
     18/24/30 words (full words, speech tail); the already-coded six-part prompt arm; ask the agent in text whether
     `--last-frame-image` exists.
  3D decided by 3C results only: takes per shot by risk instead of one global K (row 9); trim window chosen on the
     performance, not only ASR start-0.25/end+0.6 (row 12); endpoint chaining for same-action shot pairs (row 11);
     a text-to-video route for shots with no identity to hold (row 5).
  Not now: portrait 9:16 end to end (row 18, no portrait film planned); old Flow/Vilao routing in
  capability_router.py (row 19: document as not on the Muse lane path, no code change).
Phase 4 — T3 pipelining (per-chapter overlap), after the T5-B wiring, because both touch the orchestrator. Includes
  the audit's preprod barriers (plates and anchors run one after the other, `parallel_pool_engine.py:949-1049`) and
  taking QC/UI off the account path (`lane_intake.py:2114-2129`) (rows 6, 7).
Phase 5 — benchmark chapter B: one fresh 3-5 min chapter on the merged tag. Wall min per film min (gate 15, then
  10) and a creative review against Black Pilot. The Owner judges. Measured end to end on one chapter: all wall time
  from preprod to delivery, every take and rework, accepted screen seconds; first pass and total reported apart (row 20).

### Intake (triaged at phase ends only)
- S-review done 2026-11-25 (report D:/film-work/_codex/skill_review_4.md): ADOPT none. masonmosen = weak evidence
  (1 take per case; its own snapshot claim retracted); sonlovinbot = `--last-frame-image` not in our measured tool
  schema, character-sheet-first refs REJECTED by our farmer25 A/B; LuoJiangYong targets Seedance, not Muse; the
  4th link is a LINE marketing invite, not a skill. Kept as UNPROVEN for the phase-3 probe batch:
  P1 silent 10 s clip with 2-3 timed sub-beats (low-risk actions only; 3 shots x current vs timed; pass = >=2/3
  beats in order on >=2/3 shots, face gate not worse) — highest impact; P2 the already-coded six-part prompt arm;
  P3 ask the Muse agent in text whether `--last-frame-image` exists (no video spend); P4 absolute colour wording.
  Two speakers in one clip stays REJECTED (R50 lip-sync mis-assignment).
