# WP SO3: identity verdict on Muse (identity_v1.4)

**Status: identity_v1.4 (coordinator redesign, options 1+2+3, plus the lift floor of §0.6) passes the G-ID bar: 0 false
accepts on farmer25_orig positives and on the s3 S035 positive. Flag stays default OFF. Not merged. Review: astra r1 and r2 ran (cap reached); r2's 4 High + 1 Medium are
fixed with failing-first tests but those fixes are NOT externally reviewed, and 7093875b (advisory floor, found by the
replay) was never astra-reviewed. The coordinator reviews the r2 fixes, 7093875b and the v1.4 commit at merge (no r3).**

- Branch: `claude/wp-so3-identity-2bd717` (base 3f2731fb). origin/main 4df5d975 merged at 63c1a08e (before SO1; a second merge may follow).
- Flag `world_rules.identity_verdict_v1` stays default OFF. With the flag OFF, behaviour is byte-identical (tested).
- Spec: `STAGE_OPTIMIZATION_20261130.md` §4.1 and the SO3 row; `RULE_SCOPE_AUDIT.md` Q1 and test 13.
- §0 is the current result (§0.1–0.5 = v1.3, §0.6 = the v1.4 change and its rerun, which supersedes §0.3–0.4). §1–6 are the v1.1 history (bar FAILED there), kept for the record.

## 0. identity_v1.3: the redesign and its G-ID rerun

### 0.1 Rules (conservative by construction)

identity_v1 may only move a take to IDENTITY_INCONCLUSIVE (held for a signed judge); it never turns an old-gate REJECT
into PASS on measurable evidence.
1. **Still refs:** only stills whose sha256 is in a signed `approvals.jsonl` still row. The take's own keyframe (by
   content sha and by resolved path) and every still of the same chain lineage (connected chain component, also
   through chained shots without characters, `CHAIN_EDGES_KEY`) are excluded. No unsigned `first_frame_path`.
   Stills give confidence only (`still_median`); they never raise a score.
2. **Portrait floor:** the unrounded median against the portrait alone, over quality samples, must be >= FACE_ID_MIN.
3. **Old run rule as a floor:** `judge_face_track` runs twice, on the quality-only samples and on the full sequence
   with every low NON-quality sample masked to None (a matched low-quality sample still seeds the drift run). Either
   REJECT -> REJECT. `_quality_run` adds the run check on quality samples.
4. **< 3 quality samples -> IDENTITY_INCONCLUSIVE**, held out of `passed_clips` (film_qc_engine adds a defect).
5. **Old verdict floors:** old non-PASS/REJECT (SMALL_FACE, UNVERIFIED_BY_DESIGN, ...) -> IDENTITY_INCONCLUSIVE, never
   PASS. Old advisory large-face off-identity REJECT (T2 lead) -> IDENTITY_INCONCLUSIVE, never ADVISORY (S027 fix,
   7093875b). With gap_g4_v1 also ON, the old verdict is G4's: a G4 REJECT stays REJECT and is never held.
6. **Versioning:** `IDV1_VERSION = identity_v1.3` (the gate key changes, so cached v1.2 PASS results are not reused).
   `rejudge` of a stored result from another identity version is held (IDENTITY_INCONCLUSIVE,
   `stale_identity_version`), and the hold is sticky on every later rejudge; a REJECT stays REJECT.

Property test `test_pass_set_is_a_subset_by_construction` (3000 cases): PASS within old PASS + {old REJECT whose
rejecting evidence was low-quality only AND >= 3 quality samples AND both reruns non-REJECT AND portrait floor}.
Its generator (weighted kinds, late-drift mode, advisory takes) was tuned until it caught the known r2 #1 hole; it
is a regression guard, not evidence that no holes remain.

### 0.2 G-ID rerun (0 sends, CPU, whole take judged: `needed_s=None`)

The replay judges the whole take. The r2 #1 counterexample needed a kept window (`needed_s=2.0`), so the replay does
not exercise that path; only the regression test and the property test cover it.

Pass-like = any gate status other than REJECT and IDENTITY_INCONCLUSIVE (film_qc_engine adds a defect only for
those two; the other statuses add warnings at most). Treating them all as pass-like is a conservative upper bound
for mover detection; whether a warning still yields verdict PASS was not traced.

| sid (farmer25_orig) | label | old | v1.3 | reason | quality n | q median |
|---|---|---|---|---|---|---|
| S510 | POS_KF | REJECT | **REJECT** | quality_run_below_min | 10 | 0.469 |
| S602 | POS_DRIFT | REJECT | **REJECT** | quality_median_below_min | 4 | 0.356 |
| S604 | POS_DRIFT | PASS | PASS | old miss, unchanged (not worse) | 4 | 0.521 |
| S605 | POS_DRIFT | REJECT | REJECT | quality_median_below_min | 3 | 0.330 |
| S610 | POS_KF | REJECT | REJECT | quality_median_below_min | 4 | 0.386 |

**Bar: PASS.** Checked by label, not only these sids: no farmer25_orig POS_* row moves from non-pass to pass-like;
the only pass-like POS row is S604, unchanged. Three POS rows move the other way (S520 POS_KF, S609 and S611
POS_DRIFT: old PASS -> IDENTITY_INCONCLUSIVE, too_few_quality_samples), i.e. stricter on known misses.
IDENTITY_INCONCLUSIVE is held out of `passed_clips`, so it is not an accept.

Old -> v1.3 per set (rows = takes):

| set | rows | REJECT->PASS | REJECT->INCONCL | PASS->INCONCL | SMALL_FACE->INCONCL | UBD->INCONCL | unchanged / other |
|---|---|---|---|---|---|---|---|
| farmer25_orig | 36 | 0 | 8 | 3 | 6 | 0 | 19 |
| farmer25_slice1 | 30 | 3 | 6 | 2 | 0 | 0 | 19 |
| farmer25_s3 | 151 | 5 | 40 | 5 | 4 | 2 | 95 (incl. 2 PASS->NOT_APPLICABLE) |

### 0.3 s3 REJECT -> PASS movers (all `OLD_EVIDENCE_LOW_QUALITY_ONLY`; no s3 labels, so unverified)

| sid | old median (all samples) | old reason | quality n | q median (portrait) | still median | signed stills |
|---|---|---|---|---|---|---|
| S054 | 0.475 | run_below_min | 9 | 0.480 | 0.563 | 53 |
| S035 | 0.464 | run_below_min | 3 | 0.547 | 0.586 | 52 |
| S044 | 0.328 | run_below_min | 5 | 0.492 | 0.538 | 53 |
| S053 | 0.505 | run_below_min | 9 | 0.498 | 0.570 | 53 |
| S017 | 0.551 | run_below_min | 15 | 0.580 | 0.645 | 9 |

S027 (the v1.2 advisory mover) is gone: now IDENTITY_INCONCLUSIVE `old_advisory_large_face_off_identity`.
No take gained any other pass-like status from a held one (checked with the pass-like set above).
slice1 movers: S052b x2, S044 (same class).

Contact sheet (1238x560, portrait then kept-window quality face crops):
`side-session-notes/local_422d2b37.../so3_gid/s3_movers_sheet_v13.jpg`. Agent read (advisory, not a label): S054, S053,
S017 look like the portrait; S044 is dark but plausible; **S035 is the weakest** (q = 3, the minimum; the face reads
thinner than the portrait). A judge should look at S035 before the flag goes on.

### 0.4 Judge load (IDENTITY_INCONCLUSIVE = 76 of 217 takes)

| old status | orig | slice1 | s3 | meaning |
|---|---|---|---|---|
| PASS | 3 | 2 | 5 | **new load (10)** |
| UNVERIFIED_BY_DESIGN | 0 | 0 | 2 | new load (2): was a warning, now held |
| REJECT | 8 | 6 | 40 | shifted load (54): was a resend, now a judge look |
| INCONCLUSIVE_SMALL_FACE | 6 | 0 | 4 | already judge load (10) |

Lead reasons: too_few_quality_samples 65; old_advisory_large_face_off_identity 2; NO_FACE 2;
OLD_EVIDENCE_LOW_QUALITY_ONLY 2; quality_median_below_min 1; TOO_FEW_FACE_FRAMES 1; old_inconclusive_small_face 1;
held on a non-lead character only 2 (S514, S518).

### 0.5 astra review (gpt-6.2-astra high, read-only, 2-round cap reached)

- **r1** (scope d816789a; 5 High, 3 Medium). Fixed in be4c35f9: seed lost when the matched sample is low quality;
  G4 + identity lifting a G4 REJECT; rejudge of a v1.1 result reusing still scores; rounded median 0.4498 -> 0.450;
  own keyframe under another path; multi-step chain lineage; sha cache keyed on mtime only (size added).
  Not changed by design (same as the old gate; SO3 may not change it): NOT_RUN for a required character with no face;
  OTHER_ID_MIN for non-lead characters.
- **r2** (scope d816789a..be4c35f9; 4 High, 1 Medium). All fixed in a00610c0, each with a test that fails on
  7093875b (the parent of a00610c0): (1) the masked rerun kept blurred matches in the median -> added the quality-only rerun;
  (2) both flags: profiles not measured and a G4 REJECT ignored under INCONCLUSIVE -> profiles passed, G4 REJECT floor;
  (3) second rejudge of a v1.1 result gave PASS -> sticky `stale_identity_version`; (4) same gate key for two rule
  sets -> version bumped to v1.3; (5, Medium) lineage lost through a chained shot without characters ->
  `CHAIN_EDGES_KEY`.
- r2 also ended with Highs, so the stop rule ("no High") was never met. No r3 was run (cap). **The r2 fixes and
  7093875b (advisory floor) have no external review.** The coordinator decides on an r3.
- Prompts and outputs: `so3_gid/astra_r1_*.md`, `so3_gid/astra_r2_*.md`.

### 0.6 identity_v1.4: lift floor after the S035 false accept (commit 84626303)

The tech lead's delegated review of the v1.3 movers sheet: S054, S053, S017, S044 = same man (accepted); **S035
(s3, batch a53bc9b9e522) = OFF-IDENTITY**, a false accept (it lifted on 3 quality samples, the minimum).

Change (tightening only, no threshold loosened):
- `LIFT_MIN_QUALITY_SAMPLES = 5`: an old-gate REJECT lifts to PASS only on >= 5 quality samples. With 3-4 it is held:
  IDENTITY_INCONCLUSIVE, reason `lift_too_few_quality_samples` (signed judge). An old PASS still needs only 3.
- `IDV1_VERSION = identity_v1.4`, so stored v1.3 results are re-held on rejudge (test parametrised with v1.3).
- Tests: `test_s035_an_old_reject_on_three_or_four_quality_samples_is_held_not_lifted` (3 and 4 held, 5 lifts) and the
  property test now asserts movers have >= 5 quality samples (counted independently from the generated kinds). Both
  fail on the a00610c0 module and pass at 84626303.
- G-ID labels: S035 take a53bc9b9e522 added as POS_DRIFT (s3).

G-ID rerun at 84626303 (`gid_v14.jsonl`, 217 takes, 0 sends):

| sid | set | label | old | v1.3 | v1.4 | reason | quality n |
|---|---|---|---|---|---|---|---|
| S510 | orig | POS_KF | REJECT | REJECT | **REJECT** | quality_run_below_min | 10 |
| S602 | orig | POS_DRIFT | REJECT | REJECT | **REJECT** | quality_median_below_min | 4 |
| S604 | orig | POS_DRIFT | PASS | PASS | PASS | old miss, unchanged | 4 |
| S035 | s3 | POS_DRIFT | REJECT | PASS | **REJECT** | lift_too_few_quality_samples | 3 |

**Bar: PASS** (no POS_* row in any set moves from non-pass to pass-like; S604 unchanged).

S035 ends as REJECT, not IDENTITY_INCONCLUSIVE: its lead is advisory (`lead_face_required: false`). In v1.3 the PASS
track skipped the advisory step; held now, the old advisory rule runs and finds a large off-identity face run, so the
take REJECTs exactly as the old gate did. slice1 S052b (also advisory, 4 quality samples) goes the same way. Only two
takes changed between v1.3 and v1.4: S035 and S052b, PASS -> REJECT.

s3 REJECT -> PASS movers at v1.4 (all accepted by the tech lead's sheet review):

| sid | old median | quality n | q median | still median |
|---|---|---|---|---|
| S054 | 0.475 | 9 | 0.480 | 0.563 |
| S044 | 0.328 | 5 | 0.492 | 0.538 |
| S053 | 0.505 | 9 | 0.498 | 0.570 |
| S017 | 0.551 | 15 | 0.580 | 0.645 |

slice1 movers at v1.4: S052b (the other take, q 9) and S044 (q 5). Unlabelled.

IDENTITY_INCONCLUSIVE = **76 of 217** (unchanged: the two v1.4 changes became REJECT, not holds). Split as in §0.4:
12 new holds (10 old PASS + 2 old UNVERIFIED_BY_DESIGN), 54 old REJECT (shifted), 10 old SMALL_FACE (already load).

## 1. (v1.1 history) G-ID replay: known positives (farmer25_orig, 0 sends, CPU)

The replay re-ran the stored takes through two gates:
- **old**: the base gate at 3f2731fb, which is YuNet+SFace against the portrait. FACE_ID_MIN 0.45.
- **new**: identity_v1 ON, using refs = portrait + accepted stills, with the quality filter.

Labels come from the drift positives (cf766f4b, L67): POS_DRIFT is a drifted take and POS_KF is a keyframe off-identity. "No own KF" means the same run with the shot's own keyframe removed from the stills.

| shot | label | old | new | med new | q | new, no own KF |
|---|---|---|---|---|---|---|
| S502 | POS_DRIFT | REJECT | IDENTITY_INCONCLUSIVE | – | 1 | – |
| **S510** | POS_KF | REJECT | **PASS** | 0.524 | 10 | PASS |
| S518 | POS_KF | REJECT | IDENTITY_INCONCLUSIVE | 0.619 | 10 | – |
| S520 | POS_KF | INCONCLUSIVE_SMALL_FACE | IDENTITY_INCONCLUSIVE | – | 0 | – |
| **S602** | POS_DRIFT | REJECT | **PASS** | 0.591 | 4 | PASS |
| S604 | POS_DRIFT | PASS (missed already) | PASS | 0.637 | 4 | PASS |
| S605 | POS_DRIFT | REJECT | REJECT | 0.446 | 3 | – |
| S609 | POS_DRIFT | INCONCLUSIVE_SMALL_FACE | IDENTITY_INCONCLUSIVE | – | 0 | – |
| S610 | POS_KF | REJECT | IDENTITY_INCONCLUSIVE | 0.461 | 4 | – |
| S611 | POS_DRIFT | INCONCLUSIVE_SMALL_FACE | IDENTITY_INCONCLUSIVE | – | 0 | – |
| S613 | POS_DRIFT | REJECT | IDENTITY_INCONCLUSIVE | – | 0 | – |

Scored as pre-registered:
- **New false accepts: 2.** S510 and S602 go from REJECT to PASS. Removing the own keyframe still gives PASS for both.
- **S604 is a false accept under both gates.** The old gate already missed it, so it is listed apart from the regressions.
- **IDENTITY_INCONCLUSIVE is not a false accept** (S502, S518, S520, S609, S610, S611, S613): those takes are held for a signed verdict.
  - S502, S518, S610 and S613 lose an old REJECT, so they now need a judge verdict where the gate used to reject them.

## 2. Ablation: is it the stills or the quality filter? (0 sends)

Same takes, identity_v1 quality filter, **portrait refs only** (`still_candidates={}`):

| shot | label | old | new (portrait + stills) | portrait only + quality | median | q |
|---|---|---|---|---|---|---|
| S510 | POS_KF | REJECT | PASS | **PASS** | 0.469 | 10 |
| S602 | POS_DRIFT | REJECT | PASS | REJECT | 0.356 | 4 |
| S604 | POS_DRIFT | PASS | PASS | PASS | 0.521 | 4 |
| S610 | POS_KF | REJECT | INCONCLUSIVE | REJECT | 0.386 | 4 |
| S605 | POS_DRIFT | REJECT | REJECT | REJECT | 0.330 | 3 |

Two different causes:
- **The stills cause S602.** With portrait refs only, its median is 0.356 and it REJECTs. With stills it PASSes, because all 4 quality samples win on `KF_S601.png`.
- **The identity_v1 judge rule causes S510, not the stills.** The old gate had median 0.469 (min 0.364, 10 face frames) and rejected on `run_below_min`: a run of consecutive frames below the line. The median was already above FACE_ID_MIN 0.45.
  - With portrait refs only plus the quality filter, the median is again 0.469 over 10 quality samples, but the verdict is PASS. The identity_v1 run check, which needs QUALITY_RUN_SAMPLES 3 consecutive quality samples below the line, does not fire where the old run check did.
  - S602, for comparison: old median 0.347, rejected on `median_below_min`.
  - The filter drops the small, blurred and turned faces. Those are the frames where this drift scored lowest.

Measured: portrait-only + quality filter still false-accepts S510 (and S604). Not tested: stills without the quality filter.

Caveat: the face-to-character assignment can change when the reference set changes, so these per-shot medians are not strictly paired.

## 3. Diagnosis

1. **The reference set is contaminated.** Still candidates are read from the manifest `first_frame_path`, which does not prove the still was approved. The spec says *approved* stills.
   - In farmer25_orig, every Andre keyframe was admitted at STILL_MIN_COS 0.50 (cos 0.551–0.871 vs the portrait).
   - That includes the keyframes of known positives: S510 (0.726), S602 (0.551), S613 (0.593), S601 (0.638), and others.
   - Taking the max cosine over about 20 refs widens what counts as the same face. A drifted face only needs to match one drifted keyframe.
2. **The run-drift check is weaker under identity_v1.** S510 has the same median as before (0.469). The old gate caught it by a below-line run; the identity_v1 run rule (3 consecutive quality samples) does not. The cause could be the run definition or the frames the filter drops; that split was not measured.
3. **Throughput cost.** Unlabelled rows are counted in §4. About 71 takes become IDENTITY_INCONCLUSIVE across the sets: 61 were REJECT and 10 were PASS. Every one of those needs a signed judge verdict, so the gens-per-film-minute gain the WP targeted would move into judge work.

## 4. Unlabelled sets (slice1, s3), old → new

Full replay: 217 rows written (candidates without a usable batch were skipped), 0 errors. Stored takes, whole-take window.

| set | old → new | takes |
|---|---|---|
| slice1 | REJECT → PASS | 4 |
| slice1 | REJECT → INCONCLUSIVE | 8 |
| slice1 | PASS → INCONCLUSIVE | 2 |
| slice1 | REJECT → REJECT | 2 |
| s3 | REJECT → PASS | 15 |
| s3 | REJECT → INCONCLUSIVE | 44 |
| s3 | REJECT → REJECT | 30 |
| s3 | PASS → INCONCLUSIVE | 5 |
| s3 | INCONCLUSIVE_SMALL_FACE → PASS | 1 |

- **There are no s3 Owner-reject labels.** STATUS.md lists "identity gate S009/S015/S022/S044/S052" as open Owner items: gate rejects waiting on the Owner, not Owner rejects. Ground truth for these takes is unknown.
  - Some s3 S044 takes go REJECT → PASS. S009 and S052 mostly stay REJECT; S015 and S022 become INCONCLUSIVE.
- **Ablation on the REJECT → PASS rows** (the first 13 s3 rows; the last 2 were written after the ablation ran): with portrait refs only plus the quality filter, s3 S044 (2 takes), s3 S014__dp_listener1 and one slice1 S052b go back to REJECT. The rest still PASS.

## 5. Decisions and why

- **The flag is default OFF and only JSON `true` turns it on.** On any other route, identity_v1 is off.
  - The route predicate (`cli._identity_v1_on`) accepts only `video_provider` absent, `""` or `"muse"`. Route names are not hard-coded in neutral modules (R0 guards pass).
- **Thresholds were not changed.** The quality floors (score 0.80, face h 0.12, Laplacian sharpness 15, ≥ 3 samples, yaw only when the character has no profile refs) and STILL_MIN_COS 0.50 were pre-registered in 73e0cebf, before the replay, without looking at labels.
- **identity_v1 governs over gap_g4** when both are ON (one verdict per take).
- **INCONCLUSIVE is held, not resent and not kept:**
  - `_qc_audit` gives the reason IDENTITY_INCONCLUSIVE. Such a take never goes into `passed_clips`, and `shot_verdict` is FAIL.
  - The lane FLAGs it with 0 sends, both in the wave and in final_audit.
  - Release needs `promote-take --allow-qc-reject --why`. That pins `identity_release` and the engine trim window, so a later engine window cannot widen what the judge looked at.
- **v1.1: when the bar failed, the work stopped** (no tuning). v1.3 decisions are in §0.1; thresholds are still unchanged.
- **v1.3 decisions:** any signed still approval counts (Owner or judge); an old small-face INCONCLUSIVE is never promoted
  to PASS; with G4 ON the old verdict is G4's and a G4 REJECT is never held; NOT_RUN and OTHER_ID_MIN keep the old
  gate's handling (SO3 may not change them); a stale-version rejudge is held and the hold is sticky.

## 6. (v1.1 history) Options for the coordinator: 1+2+3 were picked and implemented as v1.3 (§0)

1. **Admit stills only from signed approvals** (Owner- or judge-signed still records), never from `first_frame_path`. Re-run G-ID after that.
2. **Make the portrait the floor:** a still match may raise confidence, but it never overrides a portrait-median REJECT. This fixes S602; S510 still fails (see option 3).
3. **Keep the old gate's run-drift check as a floor:** an old `run_below_min` REJECT on all frames stays REJECT unless the judge signs, or align the identity_v1 run rule with it. This targets S510.
4. **Drop identity_v1** and keep the old gate. Treat INCONCLUSIVE_SMALL_FACE → sheet review as the only SO3 change (RULE_SCOPE_AUDIT test 13, first half).

## 7. Files changed (base 3f2731fb..tip)

- `src/studio_face/face_identity.py` (+481): identity_v1.3 judge (`judge_identity_track` quality-only + masked reruns,
  portrait median floor, `_quality_run`), `judge_take` old-verdict floors (G4, advisory), sticky stale `rejudge`,
  `IDV1_VERSION`, `LIFT_MIN_QUALITY_SAMPLES` (v1.4), signed-still refs (`signed_stills_for_project`, `_sha256` cache on path+mtime+size), own-KF and
  lineage exclusion (`_lineage`, `CHAIN_EDGES_KEY`), `still_candidates_from_shots` / `still_candidates_for_project`.
- `src/muse_studio/core/film_qc_engine.py` (+5): IDENTITY_INCONCLUSIVE -> `DEFECT_IDENTITY_INCONCLUSIVE`.
- `src/muse_studio/cli.py` (+41): `_identity_v1_on`; `_with_face_gate` passes `identity_v1=`, `still_candidates` and
  `signed_stills`; `_qc_audit` reason IDENTITY_INCONCLUSIVE with `inconclusive_takes`; promote-take pins
  `identity_release` and the trim window.
- `src/film_pipeline/agentic/lane_autopilot.py` (+7): final_audit FLAGs IDENTITY_INCONCLUSIVE (0 sends).
- `tests/test_so3_identity_verdict.py`: 69 tests (incl. the property test and the r1/r2/S027 regressions);
  legacy comparisons load face_identity from 3f2731fb via `git show`.

## 8. Tests

```
python -m pytest -q -p no:cacheprovider tests/test_rule_scope_guards.py tests/test_provider_boundary_*.py \
  tests/test_so3_identity_verdict.py tests/test_gap_g4_take_qc.py tests/test_s1_autopilot.py \
  src/muse_studio/tests/test_face_identity_gate.py src/muse_studio/tests/test_qc_auto_review.py
-> 317 passed, 11 xfailed in 55.63s   (at 84626303)
python -m pytest -q -p no:cacheprovider tests/test_so3_identity_verdict.py
-> 69 passed in 15.59s
G-ID replay: python gid_replay.py <worktree> gid_v13.jsonl ; python tab.py gid_v13.jsonl   (so3_gid/, 0 sends)
```

The invariants are each covered by a test:
- Measurable drift REJECTs with the flag ON; the old run rule and portrait median floor hold on quality samples.
- PASS set within old PASS + the low-quality-only class (property test, 3000 cases).
- Unmeasurable -> INCONCLUSIVE, never in `passed_clips`, and `shot_verdict` is not PASS without a signed promote.
- G4 REJECT and old advisory REJECT are never lifted; stale-version results stay held.
- The kf_check constants are unchanged; other routes keep their old verdicts with the flag ON.
- With the flag OFF, `build_context`, `run_gate`, rejudge and `_qc_eval_shot`'s `face_gate` are byte-identical.
- GATE_VERSION gets the suffix and ref hash only when ON.

## 9. Open defects

- Slice 2 replay (2026-11-30, `SLICE2_20261130.md` §5): v1.4 turns 4 of 12 rejected video candidates into
  PASS/INCONCLUSIVE; 8 rejects on agent-accepted takes (S051, S052, S053: face turned/blurred/close) remain; S050 goes
  PASS -> INCONCLUSIVE. Flag stays OFF; the next lever is the SO2 rubric (b), not another threshold.
- r2 fixes (a00610c0), 7093875b and the v1.4 lift floor (84626303) have no external review (astra cap reached). The
  coordinator reviews them at merge.
- s3 labels: only the tech lead's sheet review (S035 off-identity, 4 movers accepted). slice1 movers are unlabelled.
- A lift on exactly 5 quality samples (S044, s3 and slice1) is the new edge; no labelled case tests it yet.
- The replay judges whole takes (`needed_s=None`); the kept-window path is covered only by unit/property tests.
- Judge load: 12 new holds (10 old PASS + 2 old UNVERIFIED_BY_DESIGN) out of 217 takes; 54 old REJECTs become holds.
- Residual cache risk: a still rewritten with the same mtime and size keeps its old sha (and signed status).
- ruff (uvx ruff 0.17.6, no repo config): E,F,W,B with E501 ignored -> 0 findings on SO3-added lines (10 fixed in
  0feee111: B023 x2, B905 x8). The default-ALL rule set is not used by the repo, so it was not applied.
- origin/main 4df5d975 merged at 63c1a08e (no rebase); a second merge after SO1 lands is the coordinator's call.
- Replay data, scripts, astra prompts/outputs and the contact sheet are in `local_422d2b37.../so3_gid/`
  (`gid_v14.jsonl`, `gid_v14_table.txt`, `gid_v13.jsonl`, `gid_v13_table.txt`, `tab.py`, `sheet.py`, `gid_replay.py`, `s3_movers_sheet_v13.jpg`); v1.1 data
  (`gid.jsonl`, `ablate.jsonl`) stays there too.
