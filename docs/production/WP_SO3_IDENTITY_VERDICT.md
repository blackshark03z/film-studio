# WP SO3: identity verdict on Muse (identity_v1)

**Status: HELD. The G-ID hard bar FAILED (0 false accepts on known drift positives was required).**

- Branch: `claude/wp-so3-identity-2bd717` (base 3f2731fb). Not merged.
- Flag `world_rules.identity_verdict_v1` stays default OFF. With the flag OFF, behaviour is byte-identical (tested).
- Per the brief, there was no threshold tuning and no astra review: the work stopped at the bar.
- Spec: `STAGE_OPTIMIZATION_20261130.md` §4.1 and the SO3 row; `RULE_SCOPE_AUDIT.md` Q1 and test 13.

## 1. G-ID replay: known positives (farmer25_orig, 0 sends, CPU)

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
- **When the bar failed, the work stopped.** There was no astra review, no tuning, and no origin/main merge. The code is kept on the branch for the coordinator's redesign decision.

## 6. Options for the coordinator (not picked, not implemented)

1. **Admit stills only from signed approvals** (Owner- or judge-signed still records), never from `first_frame_path`. Re-run G-ID after that.
2. **Make the portrait the floor:** a still match may raise confidence, but it never overrides a portrait-median REJECT. This fixes S602; S510 still fails (see option 3).
3. **Keep the old gate's run-drift check as a floor:** an old `run_below_min` REJECT on all frames stays REJECT unless the judge signs, or align the identity_v1 run rule with it. This targets S510.
4. **Drop identity_v1** and keep the old gate. Treat INCONCLUSIVE_SMALL_FACE → sheet review as the only SO3 change (RULE_SCOPE_AUDIT test 13, first half).

## 7. Files changed

- `src/studio_face/face_identity.py`:
  - The identity_v1 judge, multi-ref context and quality metrics were added in 73e0cebf.
  - This WP adds `still_candidates_from_shots` and `still_candidates_for_project`, with an mtime-cached manifest read.
- `src/muse_studio/core/film_qc_engine.py`: an IDENTITY_INCONCLUSIVE gate result produces a `DEFECT_IDENTITY_INCONCLUSIVE` defect.
- `src/muse_studio/cli.py`:
  - `_identity_v1_on`, which `_with_face_gate` passes to the gate as `identity_v1=`.
  - `_qc_audit` gives the reason IDENTITY_INCONCLUSIVE with `inconclusive_takes`.
  - promote-take pins `identity_release` and the trim window.
- `src/film_pipeline/agentic/lane_autopilot.py`: final_audit FLAGs IDENTITY_INCONCLUSIVE (0 sends); `shot_verdict` docstring.
- `tests/test_so3_identity_verdict.py`: 44 tests. They compare against a legacy face_identity loaded from 3f2731fb via `git show`.

## 8. Tests

```
python -m pytest -q -p no:cacheprovider tests/test_rule_scope_guards.py tests/test_provider_boundary_*.py \
  tests/test_so3_identity_verdict.py tests/test_gap_g4_take_qc.py tests/test_s1_autopilot.py \
  src/muse_studio/tests/test_face_identity_gate.py src/muse_studio/tests/test_qc_auto_review.py
-> 292 passed, 11 xfailed in 96.97s
python -m pytest -q -p no:cacheprovider tests/test_so3_identity_verdict.py -> 44 passed
```

The invariants are each covered by a test:
- Measurable drift REJECTs with the flag ON.
- Unmeasurable → INCONCLUSIVE, never in `passed_clips`, and `shot_verdict` is not PASS without a signed promote.
- The kf_check constants are unchanged.
- Other routes keep their old verdicts with the flag ON.
- With the flag OFF, `build_context`, `run_gate`, rejudge and `_qc_eval_shot`'s `face_gate` are byte-identical.
- GATE_VERSION gets the suffix and ref hash only when ON.

## 9. Open defects

- The G-ID bar fails (§1–3). The flag must stay OFF.
- There are no s3 Owner-reject labels, so the s3 REJECT → PASS rows are unverified.
- ruff is not installed in this environment, so lint was not run.
- The astra review was not run because the work stopped at the bar.
- Code tip: 1323d9a2; doc-only commits follow it (the report gives the final HEAD).
- Replay data and scripts (`gid.jsonl`, `ablate.jsonl`, `gid_replay.py`, `ablate.py`, `gid_table.py`) is in the shared notes folder `local_422d2b37…/so3_gid/`.
