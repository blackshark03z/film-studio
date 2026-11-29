# WP P - preprod converges (handoff, 2026-11-29)

Plan: `SHIP_STABLE_PLAN_20261129.md` step 1 section 3. Causes: `RETRO_20261129.md` sections 3, 5 and 7.
Branch `claude/wp-p-preprod-100c24`. Not merged, not pushed.

## Verdict (round 2, arm b2, runtime -44 = 4379e8bc)

**Done-criteria NOT met. Verdict BLOCKED (exit 8) after `--max-rounds 1`. S1 open 3 (code 1 / lens 2); round 1 arm b had 12.**

The accept-time gates work live. They turned 9 of 21 lens answers away inside the round, and every one of those
patches would otherwise have become RED_SHOT_OPEN or a new HARD. The director answer was accepted on its first
attempt with 0 HARD. What is left:
- 2 of the 3 open S1 are lens findings on `must_show` beats, which the lens is not allowed to patch.
- 1 is a code PRESENCE_CUT_HIDDEN.
See open defects 1-2.

Speed got worse:

| Wall | min | min per film min |
|---|---|---|
| Preprod only, active | 31.5 | 7.5 |
| Including the bible/chunk agents (406 s) | 38.3 | 9.1 |

The target is 2.0, and round-1 arm b was 4.98 preprod-only. The single director answer took 24.0 min, 76 % of the
wall. That Opus subagent spent 99 tool calls dry-running `preprod finish` and `review` on copies before it wrote the
answer. The task does not ask for that. Lens work was 4.7 min over 2 review rounds, and the 8 code runs about 5 s each.

| | arm b2 (round 2) | arm b (round 1) |
|---|---|---|
| verdict | BLOCKED (exit 8) | BLOCKED (exit 8) |
| S1 open at end, code / lens | 3 (1 / 2) | 12 (6 / 6) |
| r00 keys (S1/S2) | 54 (19/35) | 62 (23/39) |
| r01 keys (S1/S2); new / repeat / cleared | 9 (3/6); 6 / 3 / 51 | 25 (12/13); 13 / 12 / 50 |
| director answers (wall each) | 1: accepted on attempt 1, 1440 s | 2 (1 rejected); the first ran ~15 min, a reject costs 1.5-3 min more |
| lens answers rejected | 9 of 21 (gate), 0 reached the cap | 1 |
| wall, preprod only (min; per film min) | 31.5; 7.5 | 20.9; 4.98 |

Wall notes:
- Clock runs from t0 09:59:30 to the end at 14:31:34, minus the usage-limit stop 10:01:31-14:02:06.
- Director: task written 14:03:50, answer at 14:27:50 (`auto_state.answers[].wall_s` 1440.3).
- Lens wall is taken from file mtimes, because the logged `wall_s` is negative on runtime -44 (defect fixed in 55134a5c):

| Round | Wave 1 (CH01) | Wave 2 (CH02) | Retry of the gate's rejects | Total |
|---|---|---|---|---|
| r00 | 51 s | 41 s | 40 s (4 answers) | 132 s |
| r01 | 63 s | 38 s | 46 s (5 answers) | 147 s |

- `--wave-size 4` with 3 lenses per chapter runs CH01 and CH02 one after the other. That costs about 40 s per review round.
- Setup: a fresh copy of the same pre-round-1 inputs (`D:/film-work/wp_p_arms/b2`). Agents were Sonnet for the lenses and Opus for the director. 0 Muse sends.

### What the gates caught in b2 (each would have stayed open with no round left)

| Review | Patch rejected | Gate |
|---|---|---|
| r00 continuity CH01 | B005 | RED "holding a steaming mug" |
| r00 continuity CH01 | B025 | HARD OPENING_STATE_UNLISTED_CHAR |
| r00 story_flow CH01 | B005 | RED |
| r00 generability CH01 | B010, B019, B012, B029 | RED: mug, readable text, phone, mechanism stops |
| r00 continuity CH02 | B049 | RED, pouring |
| r01 continuity CH01 | B002, B005 | RED: hand on the pinned notice, mug |
| r01 story_flow CH01 | B005 | RED, mug passed |
| r01 story_flow CH01 | B025 | HARD UNLISTED_CHAR, Bryce |
| r01 generability CH01 | B002 | RED |
| r01 story_flow CH02 | B049 | RED, released object + chain |
| r01 generability CH02 | B061 | RED, fist on the pinned bag |

Every rejected answer passed on its retry (see open defect 4 for how).

Carrier gate and B002: MISSING_CARRIER B002 is no longer open. The director put the verbatim source captions under the
caption guard, split across beats where needed. No story-fact caption was dropped.

### Director-task trim (separate change, measured but not run live)

`TASK_S2_DETAIL = False` (4379e8bc) lists only the S1 findings and counts the S2 ones by class. It is off by default,
because S2 continuity rows carry director work (it breaks `test_auto_loop_converges_on_seeded_s1` when on).

On arm b's r01 task the trim removes 39 of 62 findings, i.e. 11.7 KB of 90 KB (13 %). The beat dump is 45.8 KB (51 %)
and stays, because the director does film-wide continuity.

The trim would move only the director-answer wall (input side), and by little: in b2 the wall came from output
(111 ops, 30.5 KB) and from the dry runs. **No change in this run moved the wall down.** The gates moved S1 (12 -> 3)
and the reject counts; the dry-running director moved the wall up.

## Commits

| SHA | What |
|---|---|
| `96bfefb2` | Main fix plus Codex r1 and r2 fixes. Model-patched beats are never templated (B012). P1-4: a still-row rebuild demotes PASS to STALE before drawing and stops on an unreadable verdict file. `--max-rounds` (default 1, persisted in auto_state, 0 honoured). P1-1 project delete path traversal. P1-2 bench_report `--json` through an alias. |
| `8cbcb90a` | A beat is protected only if a patch wrote one of `preprod.RESTAGE_FIELDS` (action_summary, opening_state, framing, staging). Scene-wide metadata ops (scene_blocking, character_state, story_day) had marked every beat as patched and switched restage off entirely (66/66 in the recompile on runtime -42). **Not Codex-reviewed** (it came after the 2-round cap). |
| `bc497bc5` | Round 2. Every director patch and lens patch is rated at accept time (`red_gate`, `_patch_red`). Director patches get the new-HARD gate (`hard_gate`, including `__mf_` merge beats). The carrier gate covers dropped story-fact captions and S1 MISSING_CARRIER. The source, whitelist and caption guards run even when op errors exist (one-pass rejection). Per-answer rows are kept in `auto_state.answers`. The possessive is stripped in story-fact names. |
| `4379e8bc` | The S1-only director task (`TASK_S2_DETAIL`, opt-in; default on = unchanged). The carrier gate judges a merged or split beat on the narration it had. Runtime -44. |
| `55134a5c` | Metrics only. Lens wall is taken before the gate rewrites the task (it was negative), accepted lens answers are logged, and a re-judged answer is logged once. The gate feedback is no longer written twice into the task. `test_craft_s2_v1` flag-off byte test fixed: it had failed since 96bfefb2 because it was outside the suite selection. |
| `1dfa435f` | The lens reject cap is counted per review round. It had been counted per film: after 1 round, b2 had 2 rejects on each CH01 lens, so a second round could hit `MAX_REJECTS` on a single reject. |

Runtime tags (local, not pushed):
- `studio-rt-20261129-42` -> 96bfefb2 (superseded, can be pruned).
- `studio-rt-20261129-43` -> 8cbcb90a. The round-1 arms and the recompile ran on it.
- `studio-rt-20261129-44` -> 4379e8bc. Arm b2 (round 2) ran on it. 55134a5c and 1dfa435f are not in any runtime yet.

## Decisions and why (round 1)

1. **Patched beats are skipped by restage_red, not templated.** The model already decided their content; a code template overwrote it (B012 got a frame-out sentence instead of the cafeteria phone scene). A patched beat that stays RED is raised as `RED_SHOT_OPEN` (S1) for the next model round. With MF2 on, the finding says which RED family and evidence to remove.
2. **Protection = restage fields only (8cbcb90a).** This keeps restage alive for beats the model never touched.
3. **review_gate protection set** = patched ids from the report, plus beats the current lens changed (restage fields only), plus beats that still carry an earlier harvested lens patch with restage fields. This closes Codex r2 H1 (a lens rerun that overwrites an accepted lens patch).
4. **Resume rules.**
   - A resumed `beats.directed.json` is refused when a patched, non-frozen beat in it carries a `restage_note`. An old template could otherwise reach the compiler (Codex r2 H2).
   - A merged resume unions in the previous report's patched ids (Codex r2 H2).
5. **`--max-rounds` default 1, persisted.** A rerun reads the cap from auto_state, and 0 is honoured (Codex r2 M9).
6. **Bridge decision.** A director-added `__mf_` beat is not protected by its parent's patch. Under MF2 it is restaged as itself. A bridge is a new beat the model wrote, but its restage fields count as patched only if a later patch op writes them, so restage may still template it. In arm a, `B028__mf_merge` was restaged this way. Kept, because skipping it would leave the bridge RED with no round left.
7. **Baseline flags = the s3 flag set + `muse_request_10s: true`.** That is arm b (table below). The prepare-time flags are held at s4 values in both arms, because the arms start from s4's prepared answers.

## Recompile trace (round 1, s4 copy, 0 sends)

Command (on a path-rewritten copy of s4, runtime -43): `preprod finish --audio-mode native_drama --cinematic-cutaways --force`. `--force` was needed because the copy no longer matched the manifest's written hash.

- Replayed patches: lens_patch_r00 .. r03 and director_patch_r01 .. r03.
- 66 beats -> 66 shots: GREEN 48, AMBER 16, RED 2. Patched ids 62/66.
- restaged []. restage_skipped_patched [B005, B010], both RED 'hands on small object' and model-written. In s4 these two were GREEN via the frame-out template; they now surface as RED_SHOT_OPEN.
- B012 has no restage_note. The S012 compiled prompt contains the model text ("…classmate holds up…") and not the template.

## Arms (round 1, preprod-only, 0 Muse sends)

Setup:
- Each arm is a copy of the same pre-round-1 s4 inputs (prepared bible/chunk answers, no auto_state), in `D:/film-work/wp_p_arms/{a,b}`.
- Command: `$RTPY -m muse_studio.cli preprod auto <P> --audio-mode native_drama --cinematic-cutaways --wave-size 4 --max-rounds 1` with `wp_p_rt.env` (runtime -43).
- Agents: lens tasks on Sonnet subagents (6 per round in parallel, about 20-55 s each); director on Opus, as the task asks.

| | arm a (s4 flags) | arm b (s3 flags + muse_request_10s) | s4 reference |
|---|---|---|---|
| verdict | BLOCKED (exit 8) | BLOCKED (exit 8) | BLOCKED |
| director rounds | 1 (cap) | 1 (cap) | 3 |
| active wall min | 23.8 | 20.9 | 52.2 |
| wall min / film min | 5.67 | 4.98 | 12.4 |
| r00 keys (S1/S2) | 65 (19/46) | 62 (23/39) | 73 |
| r01 keys (S1/S2) | 19 (10/9) | 25 (12/13) | - |
| r01 new / repeat / cleared vs r00 | 13 / 6 / 59 | 13 / 12 / 50 | - |
| S1 open at end (repeat of r00) | 10 (1) | 12 (5) | 13 |
| S1 open from code / lens | 6 / 4 | 6 / 6 | - |
| RED shots at end | 3 of 59 | 2 of 78 | - |
| rejected answers | director r01 x2, lens x1 | director r01 x1, lens x1 | - |

Notes on the numbers:
- **Arm a's director needed 3 answers.** The coordinator capped retries at 2, but the pipeline's own `MAX_REJECTS = 3` allows 3 answers before BLOCKED. Two answers were rejected and the third was accepted. To pass the caption guard, that answer dropped two captions: "Bryce" (B001) and "notice" (B002).
- Wall time excludes a usage-limit stop from 07:56:55 to 09:02:25 that hit both arms. Each arm's time = time before the stop + time after the resume.
- The arms start from prepared bible and chunk answers. A full preprod adds those agents: in s4 the estimate was 406 s (`agents_total_est`).
- Time sink: director r01 (Opus, ~90 KB task, 113-116 ops). The first answer took ~12 min in arm a, and arm b's ran ~15 min before the stop. Each rejected answer costs another 1.5-3 min. Lens rounds take ~1 min wall, and finish/compile under 10 s.

Open S1 at the end:
- **arm a:**
  - RED_SHOT_OPEN x3: B010, B046, B061 (model text holds the RED family: "grip on the mug", hands on a pinned prop)
  - OPENING_STATE_UNLISTED_CHAR on `B032__mf_merge` (created by the director's own merge op)
  - PRESENCE_CUT_HIDDEN B058
  - MISSING_CARRIER B002
  - lens: OPENING_STATE_VS_ACTION B017, PROP_CUSTODY B025, MISSING_STEP_OPENING_STATE B046, HANDS_SMALL_PROP B046
- **arm b:**
  - RED_SHOT_OPEN B005, B016 (both written by the r01 generability lens patch: "holding a steaming coffee mug", "dropped")
  - PRESENCE_CUT_HIDDEN x3: B015, B032, B057
  - MISSING_CARRIER B002
  - lens: PROP_CUSTODY B035, B010, B046; PROP_STATE_CHANGE_MID_SHOT B005; PROP_STATE_CONTINUITY B043; PROP_STATE_HANDS_SMALL_PROP B046

**Flag readback.** I diffed world_rules after the first finish against `arm_flags.json`:
- arm a: only `muse_request_10s` and `director_pass` differ (absent in the s4 seed = expected).
- arm b: no diff.

**Lens churn and option (c).** Churn is lower: 13 new keys in r01 per arm, and 50-59 of the r00 keys cleared. Option (c) (the gate counts only code S1 codes; lens findings advisory) was **not run as a separate arm**. Counterfactual from the same open lists: 6 code S1 remain in each arm, so (c) would still be BLOCKED at 1 round. (c) alone does not reach convergence. The code S1 causes below come first.

## Flags per arm (round 1)

Both arms have these on (34):
a1_fields_v1, addressee_v1, blank_sign_v1, blocking_v1, causal_state_v1, chain_fill_v1, character_state_v1, craft_s2_v1, cut_review_v1, gap_g1_v1, insert_still_v1, location_graph_v1, mf_pipeline_v2, model_first_preprod_v1, payoff_v1, persona_v1, presence_edge_v1, prop_holder_v1, ref_pack_v2, review_s1_v1, scene_axis_v1, scene_row_review_v1, scene_turn_v1, set_facts_guard_v1, shot_grammar_v1, silent_mouth_v1, stale_lock_v1, still_scope_v1, take_chaining_v1, take_drift_gate_v1, treatment_scope_v1, treatment_v1, view_gate_v1, wording_lint_v1.

On in arm a only (22):
ambience_lint_v1, beat_merge_v2, foley_on_action_v1, gap_g2_v1, gap_g3_v1, gap_g4_v1, gap_g5_v1, gap_g6_v1, jl_speech_v1, line_split_v1, muse_io_v1, otio_export_v1, pair_side_v1, presence_widen_v1, scene_boundary_v1, scene_grade_v1, sdh_v1, setup_fill_v1, speed_t_v1, take_verdict_v1, trim_by_quality_v1, wave_scheduler_v1.

On in arm b only (2): director_pass, muse_request_10s.

Totals: arm a = 56 on (the s4 seed); arm b = 36 on.

Non-bool s3 rules were not carried into arm b: max_cast_in_frame 3, music none, visual_style / audio_policy.

**Held prepare flags.** These are kept at their s4 values in both arms, because the arms reuse s4's prepared answers: mf_pipeline_v2, persona_v1, addressee_v1, set_facts_guard_v1, a1_fields_v1, craft_s2_v1, gap_g1_v1.

## Open defects (after round 2; the first is the top blocker)

1. **Lens S1 on a `must_show` beat cannot be fixed by the lens.** Open: generability SMALL_PROP_CLOSEUP_MOTION B010 (the knuckles tighten on the mug) and SMALL_PROP_HANDS_CLOSEUP B046 (the glove goes on). In both, the lens wrote `patch: null` because the beat is a must_show. Only the director (must_show / framing) or a rule can close them.
   - Proposed fix: either (a) a lens finding on a must_show beat that carries no patch goes to the director as an S1 work item (it never blocks the lens), or (b) the generability lens rates a must_show hand action S2 when the beat is framed so the action reads (the code RED rating already covers hands).
   - Where: `preprod_review` S1 judgement.
2. **Code S1 PRESENCE_CUT_HIDDEN B032 remains** (a repeat from r00). The director answered with Medium Shots on B014/B034/B038/B059 but left B032. This is the one code S1 a second director round would get.
3. **The director answer takes 24 min because it dry-runs the pipeline.** The general-purpose Opus subagent copied the project, ran `validate_director_answer`, `preprod finish` and `review --code-only`, and iterated (99 tool calls) before it wrote the answer. Quality was high (first-try accept, 0 HARD, 0 RED), but this is 76 % of the wall.
   - Lever: the printed subagent prompt (or the task's `## Answer` section) says "write the answer; do not run the pipeline - the reject loop judges it in seconds". Measure that against the reject loop's extra attempts (about 1.5-3 min each).
   - The S1-only trim (13 % of the task) is the smaller lever.
4. **The gates push lenses to drop findings instead of fixing them.** After a RED rejection, most lens retries dropped the finding (B002, B005, B025) rather than writing a non-RED patch. The issue (who holds the mug; a props line "under Andre's scarred right hand" that contradicts the action; props is not a patchable field) stays in the beat with no finding.
   - Candidate fix: a finding dropped on a beat whose patch was rejected is re-raised as S2 with the rejection text, so the director sees it.
5. **Lens waves run in series.** `--wave-size 4` with 3 lenses per chapter puts CH02 in a second wave, about 40 s per review round. Wave size 6, or waves counted per chapter, would run them together.
6. **Fixes not yet in a runtime:** 55134a5c (lens wall, double feedback) and 1dfa435f (per-round reject cap). The next arm needs runtime -45 or later.
7. **Lens patch write path skips finish** (from round 1, unchanged).
8. Codex has not reviewed round 2 (out of credits); 8cbcb90a is also unreviewed.
9. Leftover on disk: `D:/film-work/_rt/_retired` (2 small manifest files). Deleting it was denied in this session.

Closed in round 2 (round-1 defects):
- Model-written RED is rejected at accept time.
- Director patches get the new-HARD gate.
- One-pass rejection: guard errors are reported together with op errors.
- B002 carrier vs the caption guard: B002 is carried and nothing was dropped.

## Test commands (short output)

```
python -m pytest -q -p no:cacheprovider src/muse_studio/tests/test_wp_p_preprod_converge.py      (repo root)
34 passed in 8.28s      (on 1dfa435f)
python -m pytest -q src/muse_studio/tests/ -k "preprod or review or director or story_fact or craft_s2" -p no:cacheprovider
748 passed, 3347 deselected, 1 warning in 94.87s        (on 1dfa435f)
round-1 touched-suite list (see git history of this file) on 4379e8bc: 518 passed, 1 warning in 146.97s
arm b2: source wp_p_rt44.env && $RTPY -m muse_studio.cli preprod auto D:/film-work/wp_p_arms/b2 \
  --audio-mode native_drama --cinematic-cutaways --wave-size 4 --max-rounds 1        -> exit 8 BLOCKED, S1 3
```

## Codex review (round 1; 2 rounds = cap; r2 on gpt-6.2-astra high)

- r1 (on the first WP P diff): 5 High, 4 Medium. All fixed in 96bfefb2.
  - High: review_gate overwrote a lens patch of the current round; story_fields patched only one beat id; `--fresh` could move files outside the project; P1-2 temp file wrote through an alias; P1-4 STALE->PASS after an interrupted rebuild.
  - Medium: a protected MF2-off bridge restaged its parent; `--fresh` skipped behind a WAIT; the guard blocked a valid run; `--max-rounds` was not kept across a resume.
- r2 (on 147aab6d + WP P diff): 4 High, 2 Medium. All fixed in 96bfefb2, each with a discriminating test.
  - High: H2 resumed directed beats kept an old template; H2 a merged resume lost the patched ids; H1 a lens rerun overwrote an earlier accepted lens patch; H5 a verdict read error still allowed STALE->PASS.
  - Medium: archive_run mkdir through a linked preprod; `--max-rounds 0` still opened a round.
- No round 3 (cap 2). 8cbcb90a came after r2 and is unreviewed.

## Next step

The coordinator decides whether a P3 runs. Proposed order, by effect on the done-criteria:
1. Defect 3 (the director's dry runs). This is the only lever that can bring the wall near 2 min per film min.
2. Defects 1 and 2: must_show lens S1, and PRESENCE_CUT_HIDDEN after the director pass.
3. Defect 5 (wave size), a run flag.

Then cut a new runtime (defect 6) and re-run arm b from the same pre-round-1 copy. The arm copies are in `D:/film-work/wp_p_arms` (b2 = round 2).
