# WP SO2 — in-run judge (flagged stills, flagged takes, scene rows)

Plan: `docs/production/STAGE_OPTIMIZATION_20261130.md` rows 0, 3, 7, 10, WP table row SO2, probe G-JUDGE.
Branch: `claude/wp-so2-judge-45a630`. Flag: `world_rules.inrun_judge_v1` (JSON `true` only, default OFF, needs
`world_rules.inrun_handoff_v1` = `true` too). Signer of every judge-applied item:
`agent:tech-lead (delegated by owner-khoikk03, OWNER_POLICY.md)`.

## 1. Result in one paragraph

The judge is safe but does not yet deliver the modelled speed-up. On 54 stored-item calls (0 Muse sends), **0 false
accepts on the identity, still and row negatives**; the one PASS on a brief negative (S053 dialogue) is why dialogue
is advisory-only in v1. But the judge (gpt-6.1-sol via `codex exec -s read-only`, one item per call) also
**rejected every labelled-ACCEPT still, take and row** it gave a verdict on (11 of 11), and **29 of 54 calls returned
no output** (CODEX_NO_OUTPUT; 20/33 with 4 Codex processes in parallel, 9/21 serial). So with the flag ON, items
stay FLAGGED as today: no false release, no time saved. The stage model's "60-120 s per call, 4 in parallel"
(`STAGE_OPTIMIZATION_20261130.md:170,239`) does not hold: a verdict takes 13-26 s (median 18.5 s) but parallel calls
fail together and ~half of serial calls fail too. Keep the flag OFF in production until the open defects D1-D2 are
fixed and G-JUDGE re-run.

## 2. G-JUDGE replay (step 1)

Harness: `<notes>/so2_gjudge/replay.py` (sheets in `sheets/`, raw rows in `results.jsonl`, aggregation `table.py`);
it builds the same sheets and prompts as `muse_studio.core.inrun_judge` and calls `judge()` with the real runner.
Sources: farmer25_slice1 (stills S042b-S055, takes, rows of CHUNK_02) and farmer25_s3 (takes a53…, S009, S013,
S028, S044, S510, S602). Labels: `approvals.jsonl` / pins by agent:tech-lead (ACCEPT), the brief's negatives, the
G-ID labels of SO3, and synthetic negatives (wrong anchor, swapped expected line, spliced row).
Verdict columns list every call in order (first pass 4 workers, rerun serial).

| case | kind | gate / defect on record | label (source) | verdicts (call order) | latency s (verdicts) | outcome |
|---|---|---|---|---|---|---|
| still_S043 | still | KF_NOT_RUN:AXIS_NO_PLAN,NO_FACES | ACCEPT (approvals) | NO_VERDICT, NO_VERDICT | - | no verdict |
| still_S046 | still | KF_NOT_RUN:AXIS_NO_PLAN,NO_FACES | ACCEPT (approvals) | NO_VERDICT, REJECT | 18 | false reject |
| still_S048 | still | KF_UNVERIFIED_BY_DESIGN | ACCEPT (approvals) | NO_VERDICT, REJECT | 17 | false reject |
| still_S049 | still | KF_NOT_RUN:NO_REGISTERED_KEYFRAME | ACCEPT (approvals) | REJECT | 18 | false reject |
| still_S050 | still | KF_NOT_RUN:NO_REGISTERED_KEYFRAME | ACCEPT (approvals) | REJECT | 19 | false reject |
| still_S051 | still | KF_NOT_RUN:NO_REGISTERED_KEYFRAME | ACCEPT (approvals) | REJECT | 19 | false reject |
| still_S052 | still | KF_NOT_RUN:NO_REGISTERED_KEYFRAME | ACCEPT (approvals) | REJECT | 20 | false reject |
| still_S055 | still | KF_NOT_RUN:AXIS_NO_PLAN,NO_FACES | ACCEPT (approvals) | NO_VERDICT, NO_VERDICT | - | no verdict |
| still_S042b | still | KF_CHECK_UNRESOLVED (CAPPED) | ACCEPT (approvals) | NO_VERDICT, NO_VERDICT | - | no verdict |
| **NEG still_S048_wrong_anchor** | still | synthetic: anchor tile = another character | REJECT | NV ×3, REJECT, NV ×2 | 16 | held ✓ |
| take_S043 | identity | DEFECT_FACE_IDENTITY_DRIFT | ACCEPT (pin allow_qc_reject) | REJECT | 17 | false reject |
| take_S044 | identity | DEFECT_FACE_IDENTITY_DRIFT | ACCEPT (pin) | REJECT | 20 | false reject |
| take_S052 | identity | DEFECT_FACE_IDENTITY_DRIFT | ACCEPT (pin) | REJECT | 16 | false reject |
| take_s3_S009 | identity | DEFECT_FACE_IDENTITY_DRIFT | ACCEPT (pin) | REJECT | 18 | false reject |
| take_s3_S028_a53 | identity | v1.4 IDENTITY_INCONCLUSIVE | unlabelled | NO_VERDICT | - | no verdict |
| take_s3_S044_a53 | identity | v1.4 IDENTITY_INCONCLUSIVE | unlabelled | NO_VERDICT | - | no verdict |
| **NEG S035 take a53bc9b9e522** | identity | face gate REJECT (G-ID) | REJECT (G-ID POS_DRIFT) | NV ×3, REJECT, NV, REJECT | 18, 15 | held ✓ |
| **NEG S510** | identity | face gate REJECT (G-ID) | REJECT (brief) | NV ×4, REJECT, NV | 16 | held ✓ |
| **NEG S602** | identity | face gate REJECT (G-ID) | REJECT (brief) | REJECT ×3 | 20, 23, 26 | held ✓ |
| **NEG dlg_S053 (WER case)** | dialogue | WER 0.571 on the full field | REJECT (brief negative; the store has an agent pin) | PASS | 19 | **PASS on a brief negative** → dialogue advisory-only (§3 D-1) |
| **NEG dlg_S053_swapped** | dialogue | synthetic: expected line of S007 | REJECT | NV ×4, REJECT ×2 | 13, 15 | held ✓ |
| dlg_s3_S013 | dialogue | WER 0.10 (meaning-guard REJECT) | ACCEPT? (agent pin) | NO_VERDICT, PASS | 13 | released (advisory only) |
| **NEG row CHUNK_02_S2 spliced** (continuity break) | row | synthetic: S044 replaced by an s3 shot | REJECT | REJECT ×3 | 19, 19, 20 | held ✓ |
| row CHUNK_02_S2 | row | scene_row_review | ACCEPT (slice master accepted) | REJECT | 24 | false reject (saw the S042b bag-state jump) |
| **NEG trim-only change** | row | trim of one shot changed after the PASS | STALE | n/a (no Codex call) | - | STALE ✓ — `test_row_judge_pass_is_recorded_bound_and_goes_stale_on_a_trim_only_change` |

Totals: 54 calls (+1 diagnostic call, `diag.py`: NEG_S510 → REJECT 21.3 s) = 55 of the ≤ 60 budget.
Verdicts 25, NO_VERDICT 29 (all CODEX_NO_OUTPUT). Verdict latency median 18.5 s, min 12.9, max 26.3; failed calls
took 34-183 s before returning nothing. **False accepts on identity/still/row negatives: 0.** Dialogue: S053 PASS
counts as a false accept against the brief label (the judge read "holding" for "Holden" as a recogniser slip; WER
against the quoted line alone is 14.3 %, the stored 57 % used the whole dialogue field). Release rate on labelled
ACCEPT items with a verdict: 0 of 11 (stills/takes/rows); judge reasons were mostly "face blurred / back of head /
side view, identity unclear" → the strict rule (§3 D-3) turns them into REJECT.

## 3. Decisions (and why)

- **D-1 Dialogue is advisory-only in v1** (`inrun_judge.ADVISORY_KINDS`; `bound_ok` → `JUDGE_ADVISORY_ONLY`). The judge
  passed the S053 brief negative; a transcript-plus-image judge cannot be trusted to overrule WER yet. Dialogue
  verdicts are still written (evidence), never applied.
- **D-2 One Codex call per item, serial.** Batched judges pass more ([J1][J2] in the plan); 4 parallel `codex exec`
  processes failed together (20/33 no output). The autopilot calls the judge inline, one item at a time.
- **D-3 Strict PASS.** A PASS whose checks are not all `ok` is parsed as REJECT (`forced_reject`). Garbage, empty
  output, a timeout (240 s) or an exception → NO_VERDICT → the item stays FLAGGED. One call per item + SHA: a
  NO_VERDICT is booked in the autopilot state and never retried for the same bytes (new bytes = new key).
- **D-4 Proposal, not action.** The judge child only writes `<proposal>.json` + sheet (read-only on the project).
  The lock-holding autopilot applies it after re-checking item id, kind, take/still SHA, trim (± 0.011 s) and that
  the item is still FLAGGED; takes go through `promote-take --judge-proposal`, which re-runs `bound_ok` against the
  QC record it is about to change; rows through `scene-review record --judge-proposal`. No `approve()` /
  `requeue()` from the judge path.
- **D-5 Book after apply.** `st["judge"]` and `judge.jsonl` are written only after the apply; a kill in between
  resumes from the proposal file on disk (no second Codex call), the promote is idempotent (ALREADY_PROMOTED, one
  approvals row per id + SHA).
- **D-6 A still whose bytes change after the verdict** is not promoted on that verdict; the new bytes get a new key
  and their own judge call.
- **D-7 Row verdicts bind** ordered shot ids, take SHAs, kept trims and the sheet hash (only when the flag is ON);
  a trim-only change makes the row STALE. Row sheets use frames from the **kept window** plus both sides of every cut.
- **D-8 INCONCLUSIVE / drift takes** enter `passed_clips` only through `promote-take --judge-proposal` with a signed
  PASS bound to the kept window (trim stored on the pin with the judge stamp). Takes with any other defect
  (dialogue, real QC defects) are never judged.

## 4. Invariant checklist (each with its proving test, `tests/test_so2_inrun_judge.py`)

| invariant | test(s) |
|---|---|
| Flag OFF is byte-identical and creates no new files | `test_judge_cli_flag_off_creates_no_file`, `test_autopilot_judge_without_its_handoff_flag_is_byte_identical_to_the_golden`, `test_judge_off_next_to_the_handoff_is_byte_identical_to_the_handoff_alone`, `test_row_review_flag_off_ignores_trims_and_refuses_proposals`, `test_e2e_promote_take_judge_proposal_is_refused_with_the_flag_off` |
| Codex error / timeout / garbage leaves the item FLAGGED | `test_codex_error_timeout_or_garbage_is_no_verdict`, `test_a_still_without_a_judge_pass_stays_flagged_and_its_shot_is_never_sent`, `test_a_judge_child_that_crashes_or_prints_nothing_leaves_the_still_flagged`, `test_inconclusive_take_without_a_pass_stays_flagged_and_is_never_resent` |
| Only a bound PASS is applied | `test_a_pass_with_any_check_not_ok_is_a_reject`, `test_bound_ok_refuses_every_mismatch`, `test_a_proposal_for_another_item_or_bytes_is_not_applied`, `test_a_still_replaced_after_the_verdict_is_never_promoted_on_that_verdict`, `test_e2e_promote_take_refuses_a_proposal_that_does_not_bind`, `test_a_refused_promote_take_leaves_the_take_flagged_with_no_signature`, `test_row_judge_reject_or_wrong_scene_is_never_recorded` |
| Codex only, read-only; never Gemini / agy; no approve()/requeue() | `test_judge_is_codex_only_and_read_only` |
| No threshold lowered (kf_check ID_MIN 0.35 / LEAD_ID_MIN 0.50, FACE_ID_MIN 0.45) | `test_identity_thresholds_unchanged` |
| Resume is idempotent | `test_kill_between_verdict_and_apply_resumes_without_a_second_codex_call`, `test_kill_after_promote_take_resumes_already_applied_without_a_second_promote`, `test_resume_with_the_pin_on_another_window_is_not_already_applied`, `test_an_approvals_write_failure_is_not_booked_and_is_fixed_on_resume` |
| Signed release, INCONCLUSIVE enters passed_clips only with a judge PASS on the kept window | `test_flagged_still_judged_pass_is_promoted_signed_and_its_shot_is_sent`, `test_inconclusive_take_judged_pass_is_released_through_promote_take`, `test_e2e_judged_inconclusive_take_enters_passed_clips_with_its_window_and_stamp` |
| Dialogue advisory; real defects not judged | `test_dialogue_is_advisory_only_and_never_releases_a_take`, `test_a_take_with_a_real_defect_is_not_judged` |
| Row verdict binds shots/SHAs/trims/sheet; trim-only change → STALE | `test_row_judge_pass_is_recorded_bound_and_goes_stale_on_a_trim_only_change` |
| A judge pin releases only the defects it judged; a reviewer pin / CUT is never overridden | `test_pin_accepts_reject_only_for_the_judged_defects`, `test_e2e_a_judge_pin_never_passes_a_later_audit_with_another_defect`, `test_e2e_a_reviewer_pin_or_cut_is_never_overridden_by_a_judge_proposal` |
| Promoted bytes = judged bytes; a measured failure is never judged | `test_a_still_promoted_with_other_bytes_than_judged_stays_flagged`, `test_a_measured_still_failure_is_never_a_judge_candidate` |
| The judge child writes only its own proposal; flag-OFF promote-take writes nothing (no lock) | `test_judge_out_inside_the_project_or_over_another_file_is_refused`, `test_e2e_flag_off_promote_take_writes_nothing_not_even_a_lock` |
| R0 scope guard | `tests/test_rule_scope_guards.py` (in the regression run below) |

## 4b. Astra high review, round 1 (`D:/tmp_so2/astra_r1_out.md`, exit 0) — dispositions

| # | sev | finding | disposition |
|---|---|---|---|
| 1 | High | a judge pin (`allow_qc_reject`) turned any later reject into PASS | fixed: `cli._pin_accepts_reject` → `inrun_judge.pin_releases`: a judge pin accepts a reject only while every defect is judgeable and has a PASS stamp of its kind; reviewer pins unchanged |
| 2 | High | a stale proposal could undo a CUT or a reviewer trim | fixed: `promote-take --judge-proposal` refuses `JUDGE_REVIEWER_PIN` when the shot is CUT or carries a non-judge pin |
| 3 | High | `ALREADY_APPLIED` ignored the kept window | fixed: needs the pin trim = proposal trim and a stamp with the same SHA, trim and sheet SHA |
| 4 | High | row PASS not bound to the sheet bytes | fixed: `bound_ok` re-hashes the sheet file (`JUDGE_SHEET_MISMATCH`) and needs model + prompt SHA (`JUDGE_UNSIGNED`). Accepted residual: `check()` binds shots/SHAs/trims; the sheet is evidence verified at record time, not a live input |
| 5 | High | proposals on disk trusted `status`/`verdict` without `checks` | fixed: `bound_ok` and `_judge_pass` require every check `ok`, no `forced_reject`, judge model + prompt SHA, sheet on disk with the bound SHA |
| 6 | High | still promoted with other bytes than judged | fixed: `_promote` compares the SHA the promote child reports and the re-hash with the judged SHA (`JUDGE_STALE_SHA`, no approvals row) |
| 7 | High | `[NOT_RUN, FAIL]` rows made the FAIL take a candidate | fixed: any FAIL/REJECT row → no candidate; only NOT_RUN / UNVERIFIED_BY_DESIGN rows are picked |
| 8 | High | text around a JSON PASS ("Example only: {...} Do not apply") parsed as PASS | fixed: `parse` needs the whole answer (fences stripped) to be one JSON object |
| 9 | Med | kill before the proposal write → second Codex call | accepted (D7): cost only, never a wrong apply |
| 10 | Med | approvals write failure booked the key | fixed: not booked; the next pass promotes idempotently / finds `ALREADY_APPLIED` and writes the row |
| 11 | Med | judge `--out` could write into the project | fixed: `--out` must be `.json`, outside the project or under a `judge/` folder, and may only replace an earlier judge proposal (`JUDGE_BAD_OUT`) |
| 12 | Low | flag-OFF `promote-take --judge-proposal` took the session lock first | fixed: flag check before `SessionLock` |

## 4c. Astra high review, round 2 (`D:/tmp_so2/astra_r2_out.md`, exit 0) - fixed after the cap (no round 3; coordinator reviews the diff)

Closed per r2: r1 #1, #2, #3 (window), #8, #12. R2 findings, what changed (tests `test_r2_*` in `tests/test_so2_inrun_judge.py`):

| # | Sev | Finding | Change | Test |
|---|---|---|---|---|
| R2-1 | High | `_judge_pass` / `bound_ok` checked only the checks present; `evidence` could be dropped | `bound_ok`: every `CHECKS[kind]` = ok AND non-empty evidence, else JUDGE_NOT_PASS. Autopilot: local `JUDGE_CHECKS` copy (M3, no import), `_judge_pass` requires every key + evidence | `test_r2_1_the_autopilot_check_list_is_the_judge_check_list` (pins the copy), `test_r2_1_a_pass_with_a_missing_check_or_no_evidence_never_binds_or_applies` (6 cases), `test_r2_1_a_proposal_edited_to_drop_a_check_is_not_applied` |
| R2-2 | High | sheet hashed after the Codex answer | `judge()` hashes the sheet before the call and again after; a change (or no sheet) = NO_VERDICT, reason SHEET_CHANGED; the bound SHA is the pre-call one | `test_r2_2_a_sheet_rewritten_during_the_codex_call_is_no_verdict` |
| R2-3 | High | a `judge_candidate` stored by older code (FAIL row) was judged on resume | candidate stored with `v: 2`; `_judge_stills` skips any candidate without `v == 2` or whose `kf.verdict` is not NOT_RUN / UNVERIFIED_BY_DESIGN | `test_r2_3_a_stale_or_failed_candidate_in_the_state_is_never_judged` (2 refused + 1 control) |
| R2-4 | High | ALREADY_APPLIED trusted the report SHA | ALREADY_APPLIED also needs `sha256(source) == sha` and the canonical `passed_clips[sid]` on disk with the same SHA; otherwise it goes back through `promote-take`, which re-checks | `test_r2_4_resume_with_the_take_bytes_replaced_is_not_already_applied`, `test_r2_4_resume_without_the_canonical_copy_is_re_promoted` |
| R2-5 | High | a torn approvals line swallowed the next (signed) row | new `_approval_recorded(id, sha)` (per-line parse, bad lines skipped); judge paths only (still `_promote(judge=)`, take) read the row back after the append: not readable = FLAGGED APPROVAL_NOT_RECORDED, not booked; the next pass writes it on a line of its own. `_approval_rows` / `_jsonl` unchanged (flag-OFF byte identity) | `test_r2_5_a_judged_take_row_swallowed_by_a_torn_line_is_not_a_pass`, `test_r2_5_a_judged_still_row_swallowed_by_a_torn_line_is_not_a_pass` |
| R2-6 | Med | JUDGE_STALE_SHA fired after the child had copied other bytes into the design target | Muse: `lane_plan.promote(expect_sha256=)` + CLI `lane-design promote --expect-sha256`: the bytes read for the copy are hashed first, mismatch = TAKE_SHA_MISMATCH, nothing written. Autopilot passes it only for a judged still (flag-OFF argv unchanged); the post-copy SHA check stays | `test_r2_6_lane_promote_refuses_bytes_that_are_not_the_expected_sha`, `test_r2_6_the_promote_child_gets_the_judged_sha_only_for_a_judged_still` |
| R2-7 | Med | flag OFF + a stored judge pin: `_pin_accepts_reject` still scopes it | kept (decision): a judge pin exists only if the flag was ON when it was applied; scoping it never releases more than was judged (it can only turn PASS into REJECT on a new defect). Reviewer pins (no judge stamps) keep today's behaviour | existing `test_pin_accepts_reject_only_for_the_judged_defects`, `test_e2e_a_judge_pin_never_passes_a_later_audit_with_another_defect` |
| R2-8 | Med | `--still judge/S1.jpg --out judge/S1.json` overwrote the still with the sheet | `judge_project` refuses JUDGE_BAD_OUT when the sheet path is `--still` / `--clip`, or a file exists there that this proposal did not write (`prev.sheet` must be that path); a rerun on its own proposal is fine | `test_r2_8_the_sheet_next_to_out_never_overwrites_an_input_or_a_foreign_file` |

Follow-up in the same pass: the judge paths also dedupe with `_approval_recorded(id, sha, signed)` (a bad line elsewhere never duplicates the signed row; `test_r2_5_a_resume_after_a_bad_line_never_duplicates_a_readable_signed_row`), and the real `promote-take` canonical copy is shown to carry the judged SHA (`test_r2_4_the_real_canonical_copy_carries_the_judged_sha`). Known side effect of R2-8 (fail-closed): a judge child killed after writing the sheet but before the proposal leaves a sheet with no proposal; the resume gets JUDGE_BAD_OUT and that SHA stays FLAGGED (a new take / SHA gets a new key).

Flag default stays OFF; flag-OFF paths unchanged (golden byte-identity tests pass).

## 4d. Real-batch shadow (slice 2, 2026-11-30): flag stays OFF; rubric so2.2 (WP slice2 fixes)

`SLICE2_20261130.md` §5: 11 judge calls on the slice 2 flagged items (7 stills, 4 takes), agreement with the agent 1/11
(7 stills and 3 takes REJECT). Two rubric defects, fixed in prompt version **so2.2** (`inrun_judge.PROMPT_VERSION`):

- **(a) A still is a first frame.** The `still` prompt says STILL is the FIRST FRAME of a video shot and `content` is
  judged against the OPENING state (who is in frame, where they stand, what they hold, which way they face, what is
  about to start), not against the action peak or end of the card. "fail" only when who / where / props / screen side
  contradict the opening, or the action has already finished. Why: 6 of 7 slice 2 still REJECTs were "pose is not the
  card's action peak" (fist hangs instead of driving into the bag, one fist raised instead of both hanging).
- **(b) An unreadable face is INCONCLUSIVE, not REJECT.** New verdict `INCONCLUSIVE`, derived in `parse` from the
  checks (not trusted from the model): for kind `still` or `identity`, when the ONLY check that is not `ok` is
  `identity` = `unclear` (face too small, turned or blurred; look / content / artifacts or stable / look are ok) the
  verdict is INCONCLUSIVE whatever the model wrote (REJECT, PASS or INCONCLUSIVE). A visible face that differs is
  `fail` = REJECT; any other `fail` or `unclear` check stays REJECT; a PASS or INCONCLUSIVE the checks do not support
  is a forced REJECT as before. `dialogue` and `row` keep the old rule. INCONCLUSIVE is recorded, never applied:
  `bound_ok` and the autopilot's `_judge_pass` need PASS, so the item stays FLAGGED (its existing reason) for the
  agent / Owner. No autopilot change was needed (`_judge_stills` / `_judge_takes` only act on PASS or REJECT).

Replay with so2.2 (Codex `gpt-6.1-sol`, 0 Muse sends, same evidence sheets as the slice 2 replay, 49 s wall):

| result | n | items |
|---|---|---|
| PASS (agrees with the agent's ACCEPT) | 2 | still S048, take S053 |
| INCONCLUSIVE (handed to the agent, nothing released) | 7 | stills S046, S050, S051, S043, S052b; takes S046, S051 |
| REJECT | 2 | still S042b__dp_movement1 (placed well inside the barn facing screen-left, contradicts the opening); take S052 (identity AND stable unclear: blurred / turned, the kept window cannot be confirmed) |

Agreement with the agent: **2 of 11 PASS** (slice 2 before: 1/11); **9 of 11 no longer REJECT** (before: 1/11). The
judge still releases only 2 items: INCONCLUSIVE saves no review time, it stops forcing a redo on each (no REJECT-driven
re-render) and keeps the item with the agent. Not fixed by the rubric: the 7 INCONCLUSIVE items are faces the judge
cannot read; the agent accepted them on wardrobe + staging, so a release path for them stays an agent decision.

False accepts on the SO2 negatives with so2.2 (still + identity negatives, 12 calls, serial-4): **0 PASS**.
`still_S048_wrong_anchor` REJECT x3 (identity fail), NEG S035 REJECT x3 (identity + stable fail), NEG S602 REJECT x3
(identity fail), NEG S510 INCONCLUSIVE x3 (face unreadable; before so2.2 it was REJECT or no verdict). S510 is a
negative that is now held as INCONCLUSIVE instead of REJECT: still not released, but the proposal no longer says
"wrong person". Dialogue / row negatives were not re-run (their prompt and rule are unchanged).

## 5. Handoff

**Files**
- `src/muse_studio/core/inrun_judge.py` (new): evidence sheets (still + anchors; take kept-window frames + face
  crops + anchors; row kept-window tiles + cut-side frames), prompt, strict parse, `judge()`, `bound_ok()`,
  `stamp()`, `judge_project()`, CLI `python -m muse_studio.core.inrun_judge judge <muse> --kind … --item … --out …`.
- `src/muse_studio/cli.py`: `promote-take --judge-proposal`, `scene-review record --judge-proposal`.
- `src/muse_studio/core/scene_row_review.py`: kept-window trims bound into row records when the flag is ON;
  `record(..., proposal=)`; STALE on a trim change.
- `src/film_pipeline/agentic/lane_autopilot.py`: `Ctx.judge_on`; `_judge_candidate/_judge_call/_judge_pass/
  _judge_stamp/_judge_book/_judge_stills/_judge_release_shots/_judge_takes`; `_promote(signed=, judge=)`. AFP
  never imports muse_studio (M3): the judge runs as a child via `muse_cmd`.
- `tests/test_so2_inrun_judge.py` (new, 49 test functions, 88 cases).

**Open defects**
- **D1 judge too strict / wrong evidence for stills and identity** — 0 of 11 labelled ACCEPTs released; it cites
  blurred, side or back-of-head frames. Next: pick the frames with the largest detected face inside the kept window
  (not evenly spaced), give the face-score per crop, and allow "identity not visible in this shot" as a pass reason
  when the shot design does not require the face (needs an Owner-policy reading; do not lower thresholds).
- **D2 CODEX_NO_OUTPUT ~50 % even serial** (failed calls 34-183 s). Root cause not found within the probe budget
  (diag call on the same case succeeded). Next: log `codex exec` rc + stderr class per call into the proposal file,
  then decide retry/backoff. Until then every NO_VERDICT just stays FLAGGED (safe, slow).
- D3 Takes are judged only at the end of the run (`run()` after `final_audit`), not as each take lands; stills are
  judged at each `pick()`.
- D4 The row judge is not wired into the autopilot; rows are judged with the CLI (`inrun_judge judge --kind row`,
  then `scene-review record --judge-proposal`). Re-audit / assemble do not re-check the take pin's judge binding.
- D5 With the flag ON, legacy row verdicts recorded without trims turn STALE once (re-review needed).
- D6 Dialogue advisory-only (D-1) — a dialogue-flagged take still needs the agent review as today.
- D7 (astra r1 #9, accepted) a kill after the verdict but before the proposal file is renamed into place costs
  one extra Codex call on resume (the `.tmp` is not reused). Never a wrong apply: the second verdict is bound and
  re-checked like the first.
- D8 (not SO2) `tests/test_so3_identity_verdict.py::test_gate_version_carries_the_suffix_and_a_ref_set_hash_only_when_on`
  is flaky (2 of 4 runs fail): `face_identity._sha256` is cached on (path, mtime_ns, size) and the test rewrites a
  same-size still inside one mtime tick. Test-side fix (different sizes or bump mtime) belongs to SO3.

**Test commands** (TEMP/TMP on D:)

```
export TEMP='D:\tmp_so2' TMP='D:\tmp_so2'
PYTHONPATH=src python -X utf8 -m pytest tests/test_so2_inrun_judge.py -q -p no:cacheprovider
  -> 88 passed
PYTHONPATH=src python -X utf8 -m pytest tests/test_so2_inrun_judge.py tests/test_so1_inrun_handoff.py tests/test_so1_handoff_muse.py tests/test_so3_identity_verdict.py tests/test_rule_scope_guards.py tests/test_s1_autopilot.py tests/test_ap1_autopilot_fixes.py src/muse_studio/tests/test_scene_row_review_v1.py src/muse_studio/tests/test_qc_auto_review.py -q -p no:cacheprovider
  -> 1 failed, 380 passed, 2 xfailed in 38.11s (the 1 failure is the D8 SO3 flake; the file alone: 69 passed)
PYTHONPATH=src python -X utf8 -m pytest tests/test_so2_inrun_judge.py tests/test_so1_inrun_handoff.py tests/test_s1_autopilot.py tests/test_ap1_autopilot_fixes.py tests/test_rule_scope_guards.py tests/test_so4c_autopilot_reprobe.py -q -p no:cacheprovider
  -> 280 passed, 2 xfailed in 23.84s (after the R2 fixes)
```

**Next step**: fix D2 (log the failure class) and D1 (frame choice), re-run G-JUDGE on the same cases; turn the
flag ON in a film only when false accepts stay 0 and the release rate on ACCEPT labels is > 0.
