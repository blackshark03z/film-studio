# WP P - preprod converges (handoff, 2026-11-29)

Plan: `SHIP_STABLE_PLAN_20261129.md` step 1 section 3. Causes: `RETRO_20261129.md` sections 3, 5 and 7.
Branch `claude/wp-p-preprod-100c24`. Not merged, not pushed.

## Verdict

**Done-criteria NOT met.** Both s4 preprod-only arms stop at the enforced `--max-rounds 1` with verdict BLOCKED:
- arm a (s4 flags): 10 S1 open.
- arm b (s3 flags): 12 S1 open.

Active wall time was 23.8 and 20.9 min, i.e. 5.7 and 5.0 wall min per film min (4.2 film min) against the 2.0 target. These figures are **preprod-only and exclude the bible and chunk agents** (about 6.8 min, `agents_total_est` 406 s in s4); counting those agents gives about 7.3 and 6.6.

s4 needed 52.2 min, 3 rounds and still had 13 S1 open. It is not recorded whether those 52.2 min include the bible and chunk agents, so the comparison with s4 is only rough. Neither arm converged.

The code fixes (B012, P1-4, max-rounds, P1-1, P1-2) work and are tested. What blocks convergence now is the model loop itself, below.

## Commits

| SHA | What |
|---|---|
| `96bfefb2` | Main fix plus Codex r1 and r2 fixes. Model-patched beats are never templated (B012). P1-4: a still-row rebuild demotes PASS to STALE before drawing and stops on an unreadable verdict file. `--max-rounds` (default 1, persisted in auto_state, 0 honoured). P1-1 project delete path traversal. P1-2 bench_report `--json` through an alias. |
| `8cbcb90a` | A beat is protected only if a patch wrote one of `preprod.RESTAGE_FIELDS` (action_summary, opening_state, framing, staging). Scene-wide metadata ops (scene_blocking, character_state, story_day) had marked every beat as patched and switched restage off entirely (66/66 in the recompile on runtime -42). **Not Codex-reviewed** (it came after the 2-round cap). |

Runtime tags (local, not pushed):
- `studio-rt-20261129-42` -> 96bfefb2 (superseded, can be pruned).
- `studio-rt-20261129-43` -> 8cbcb90a. The arms and the recompile ran on it.

## Decisions and why

1. **Patched beats are skipped by restage_red, not templated.** The model already decided their content; a code template overwrote it (B012 got a frame-out sentence instead of the cafeteria phone scene). A patched beat that stays RED is raised as `RED_SHOT_OPEN` (S1) for the next model round. With MF2 on, the finding says which RED family and evidence to remove.
2. **Protection = restage fields only (8cbcb90a).** This keeps restage alive for beats the model never touched.
3. **review_gate protection set** = patched ids from the report, plus beats the current lens changed (restage fields only), plus beats that still carry an earlier harvested lens patch with restage fields. This closes Codex r2 H1 (a lens rerun that overwrites an accepted lens patch).
4. **Resume rules.**
   - A resumed `beats.directed.json` is refused when a patched, non-frozen beat in it carries a `restage_note`. An old template could otherwise reach the compiler (Codex r2 H2).
   - A merged resume unions in the previous report's patched ids (Codex r2 H2).
5. **`--max-rounds` default 1, persisted.** A rerun reads the cap from auto_state, and 0 is honoured (Codex r2 M9).
6. **Bridge decision.** A director-added `__mf_` beat is not protected by its parent's patch. Under MF2 it is restaged as itself. A bridge is a new beat the model wrote, but its restage fields count as patched only if a later patch op writes them, so restage may still template it. In arm a, `B028__mf_merge` was restaged this way. Kept, because skipping it would leave the bridge RED with no round left.
7. **Baseline flags = the s3 flag set + `muse_request_10s: true`.** That is arm b (table below). The prepare-time flags are held at s4 values in both arms, because the arms start from s4's prepared answers.

## Recompile trace (s4 copy, 0 sends)

Command (on a path-rewritten copy of s4, runtime -43): `preprod finish --audio-mode native_drama --cinematic-cutaways --force`. `--force` was needed because the copy no longer matched the manifest's written hash.

- Replayed patches: lens_patch_r00 .. r03 and director_patch_r01 .. r03.
- 66 beats -> 66 shots: GREEN 48, AMBER 16, RED 2. Patched ids 62/66.
- restaged []. restage_skipped_patched [B005, B010], both RED 'hands on small object' and model-written. In s4 these two were GREEN via the frame-out template; they now surface as RED_SHOT_OPEN.
- B012 has no restage_note. The S012 compiled prompt contains the model text ("…classmate holds up…") and not the template.

## Arms (preprod-only, 0 Muse sends)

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

## Flags per arm

Both arms have these on (34):
a1_fields_v1, addressee_v1, blank_sign_v1, blocking_v1, causal_state_v1, chain_fill_v1, character_state_v1, craft_s2_v1, cut_review_v1, gap_g1_v1, insert_still_v1, location_graph_v1, mf_pipeline_v2, model_first_preprod_v1, payoff_v1, persona_v1, presence_edge_v1, prop_holder_v1, ref_pack_v2, review_s1_v1, scene_axis_v1, scene_row_review_v1, scene_turn_v1, set_facts_guard_v1, shot_grammar_v1, silent_mouth_v1, stale_lock_v1, still_scope_v1, take_chaining_v1, take_drift_gate_v1, treatment_scope_v1, treatment_v1, view_gate_v1, wording_lint_v1.

On in arm a only (22):
ambience_lint_v1, beat_merge_v2, foley_on_action_v1, gap_g2_v1, gap_g3_v1, gap_g4_v1, gap_g5_v1, gap_g6_v1, jl_speech_v1, line_split_v1, muse_io_v1, otio_export_v1, pair_side_v1, presence_widen_v1, scene_boundary_v1, scene_grade_v1, sdh_v1, setup_fill_v1, speed_t_v1, take_verdict_v1, trim_by_quality_v1, wave_scheduler_v1.

On in arm b only (2): director_pass, muse_request_10s.

Totals: arm a = 56 on (the s4 seed); arm b = 36 on.

Non-bool s3 rules were not carried into arm b: max_cast_in_frame 3, music none, visual_style / audio_policy.

**Held prepare flags.** These are kept at their s4 values in both arms, because the arms reuse s4's prepared answers: mf_pipeline_v2, persona_v1, addressee_v1, set_facts_guard_v1, a1_fields_v1, craft_s2_v1, gap_g1_v1.

## Open defects (convergence findings, first is the top blocker)

1. **One model round cannot fix model-written RED.** WP P stops code from templating patched beats (correct for B012), but then a beat whose model text holds a RED family stays RED. RED_SHOT_OPEN is S1, and with `--max-rounds 1` there is no round left: 3 in arm a, 2 in arm b. In arm b the r01 lens patch itself made B005 and B016 RED.
   - Proposed fix: rate every director/lens patch at accept time and reject a patch that makes a beat RED. The model then fixes it inside the same round through the existing reject loop (~2 min) instead of a full round.
   - Owner of the fix: `preprod_director.validate_director_answer` (preprod_director.py:1103) and the review_gate lens patch check.
   - The recompile marked 62/66 beats as patched, so restage_red can act on only 4 of them. Rating at accept time is effectively the only fix left for model-written RED. The lens check already rejects patches that add HARD AXIS / UNLISTED_CHAR findings, but not ones that raise a RED rating.
2. **Director patches are not gated for new HARD findings.** Arm a's accepted merge op created OPENING_STATE_UNLISTED_CHAR on `B032__mf_merge`. Lens patches get this check; director patches do not.
3. **The validator reports errors in two stages.** apply_ops reports all op errors, but source_guard, _whitelist_guard and _caption_guard run only once the op errors are clean (preprod_director.py:844-846). Arm a was rejected twice in a row (listener_side, then caption fact). Run the guards on an otherwise valid answer too, so one rejection lists everything.
4. **MISSING_CARRIER B002 conflicts with the caption guard (and arm a also lost the B001 "Bryce" caption to it).** The finding asks for on-screen text carrying 'notice' and the name. The caption guard wants verbatim source text in at most 64 characters, and the arm a director could not fit it, so it dropped the caption. Same S1 in both arms. The code S1 is unfixable by the model as specified.
5. **The director task is too big for the wall budget.** About 90 KB and 113+ ops, with ~12-15 min per Opus answer. One whole-film director answer is most of the 8-min budget by itself. The task could be split per chapter in parallel (like the lens tasks), or limited to the open-finding beats.
6. **Lens patch write path skips finish.** After the r01 lens harvest, shots_manifest is re-rated at review time, but preprod_report is still the one from the director finish. restaged [] and skipped [] do not describe the final state, so a reader of preprod_report gets a stale restage picture. Not a correctness bug in the gate, but misleading.
7. 8cbcb90a has had no independent review.

## Test commands (short output)

```
cd src/muse_studio && python -m pytest -q -p no:cacheprovider tests/test_wp_p_preprod_converge.py tests/test_gap_g8_v1.py tests/test_project_manager.py
83 passed, 1 warning in 14.96s
python -m pytest -q -p no:cacheprovider tests/test_bench_report.py      (repo root)
17 passed in 2.33s
preprod suite touched, rerun on HEAD 8cbcb90a code (repo root, STUDIO_RUNTIME_MANIFEST unset):
T=src/muse_studio/tests; python -m pytest -q -p no:cacheprovider $T/test_autoprod_zero_talk.py $T/test_director_wiring_invariants.py \n  $T/test_gap_g1_motif.py $T/test_gap_g8_v1.py $T/test_kf_staging.py $T/test_preprod_axis.py $T/test_preprod_fast.py $T/test_preprod_review.py \n  $T/test_preprod_waves.py $T/test_review_s1_v1.py $T/test_scene_row_review_v1.py $T/test_stale_lock_d33.py $T/test_wp_mf2_preprod.py \n  $T/test_wp_mf_preprod_carry.py $T/test_wp_mf_preprod_director.py $T/test_wp_p_preprod_converge.py $T/test_project_manager.py tests/test_bench_report.py
470 passed, 1 warning in 125.51s
```


## Codex review (2 rounds = cap; r2 on gpt-6.2-astra high)

- r1 (on the first WP P diff): 5 High, 4 Medium. All fixed in 96bfefb2.
  - High: review_gate overwrote a lens patch of the current round; story_fields patched only one beat id; `--fresh` could move files outside the project; P1-2 temp file wrote through an alias; P1-4 STALE->PASS after an interrupted rebuild.
  - Medium: a protected MF2-off bridge restaged its parent; `--fresh` skipped behind a WAIT; the guard blocked a valid run; `--max-rounds` was not kept across a resume.
- r2 (on 147aab6d + WP P diff): 4 High, 2 Medium. All fixed in 96bfefb2, each with a discriminating test.
  - High: H2 resumed directed beats kept an old template; H2 a merged resume lost the patched ids; H1 a lens rerun overwrote an earlier accepted lens patch; H5 a verdict read error still allowed STALE->PASS.
  - Medium: archive_run mkdir through a linked preprod; `--max-rounds 0` still opened a round.
- No round 3 (cap 2). 8cbcb90a came after r2 and is unreviewed.

## Next step

The coordinator decides whether a WP P2 takes defects 1-3. Proposed order:
1. Accept-time rating and HARD gate for director and lens patches (defects 1 and 2).
2. One-pass validator errors (defect 3).
3. Resolve the MISSING_CARRIER vs caption guard conflict (defect 4).

Then re-run both arms from the same copies. The copies and their r00/r01 answers are kept in `D:/film-work/wp_p_arms`, and the arm metrics script is `arm_metrics.py` in this session's scratchpad. Defect 5 (director task size) is the wall-time lever once the arms converge.
