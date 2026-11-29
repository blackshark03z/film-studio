# WP S: lane stops (handoff)

Branch `claude/wp-s-lane-3b2ad7`, base `147aab6d`. Not merged, not pushed. Date: 2026-11-29.
Ship context: `SHIP_STABLE_PLAN_20261129.md` step 2.

## Status

| Part | State |
|---|---|
| Items i to iv | Fixed, each with a test that failed before the fix |
| Codex astra high, round 1 (HEAD `9f87bae7`) | 5 High, 9 Medium; fixed in `0cd75be3` |
| Codex round 2 (reviewed `65718d64`) | R1-R6, all fixed (see "Codex round 2"). The two-round cap is used up: **R1/R2 (`lane_intake.py` custody) and the R3/R4/R6 fixes have no independent re-review** |
| Scratch lane run, `wave_scheduler_v1` ON | s4 finished with no hand help, all three faults fired (2 PASS, 2 FLAGGED) |
| N4 late-recovered takes reach `qc-audit` | Fixed (`65718d64`, `aaa16d62`), Codex N4 review done; limits below |
| Item 0: audited stale close (`lane intake --reconcile-stale`) | Implemented, **ships DISABLED** (`STALE_LIVE_CLOSE_ENABLED = False`). Codex stale rounds 1 and 2 both found High. **Do not enable.** The 3 s2 leases are still held |
| Item 3 (overdue reconcile timing) | Cost documented, no code change |
| Item 4 (`acc_993cd6c0` login) | Parked `NEEDS_LOGIN` through the audited CLI, coordinator told |

## Decisions and why

**(i) ACCOUNT_NOT_ACTIVE.** The engine refuses before `record_before_enter`, so there is no film-ledger attempt and the
old intake could not prove the shots unsent. Intake now has a "pre-record refusal" proof: the lane result is
`BLOCKED_NO_ACCOUNTS / ACCOUNT_NOT_ACTIVE`, not simulated, not halted, no sends, no unconfirmed submissions, a clean
send gate, and a lane child set equal to the batch with every child `NOT_SENT_PROVEN` for that reason. It rereads the
ledger under the locks before it commits. Intake lists the proven children in `refused_unsent`.
- Runner: reroutes only when `refused_unsent` equals the child set; retires the account.
- Autopilot: forces `outage_resend_max: 0`, so the runner never reroutes there. The autopilot refunds the refused
  batch (not a send, not an outage; bounded by `REFUSED_UNSENT_MAX = 2`) and plans the shots on other accounts.

**(ii) KF_LEAD_FACE_WEAK on a chain frame.** A first frame under `<project>/assets/chain/` is advisory. The test is the
file location, never a flag on the shot. Designed keyframes stay strict. A large off-identity face is still a finding.
WP D note: `kf_face_check.CHAIN_FRAME_DIR` must match `take_chaining.CHAIN_DIR`.

**(iii) One overdue job.** With `wave_scheduler_v1` ON the run already held the job instead of `STOP_HELD`. Three gaps
were left:
1. The kill at `producer_timeout_s` happened before the producer wrote `lane_result.json`, so the held job could never
   be reconciled. The runner now passes `MUSE_WAIT_CAP_S` (timeout minus a margin) and the Muse client stops waiting first.
2. A custody journal owned by the autopilot's own process held its job forever (Codex H4).
3. A job left `ADMITTED` by a dead runner never got the plain intake (Codex H5).

**(iv) STOP_CHAIN_REFRESH.** A refresh that cannot start (rc `0xC0000142`, 125, 127) is retried after 5, 15 and 45 s,
then only the chained shots are parked. After 2 failed rounds they are `FLAGGED`. A timed-out refresh (600 s) gets one
retry without backoff. Non-transient errors still stop the run. A parked shot is not sent, and a chained shot whose
predecessor PASSed is never sent without its ref (it is `FLAGGED`). When the predecessor is `FLAGGED` or `CAPPED`,
the successor is released and sent unchained on its designed keyframe (existing behaviour, `_chain_wait`).

## Commits and files

| SHA | What | Files (under `src/film_pipeline/agentic/` unless a path is given) |
|---|---|---|
| `379182d8` | i: intake proof, runner reroute | `lane_intake.py`, `lane_runner.py` |
| `ffd8d4f2` | i: autopilot refund | `lane_autopilot.py`, `lane_runner.py` |
| `95cc5ef2` | ii | `src/muse_studio/core/kf_face_check.py` |
| `bbbfdf05` | iii: wait cap | `lane_runner.py`, `src/muse_studio/core/headless_muse_client.py` |
| `88db21d1` | iv: backoff, park | `lane_autopilot.py` |
| `af3aace8` | iii: behavioural repro (test only) | `tests/test_wp_s_overdue_job.py` |
| `9f87bae7` | iv: timed-out refresh | `lane_autopilot.py` |
| `0cd75be3` | Codex r1 fixes | `lane_intake.py`, `lane_runner.py`, `lane_autopilot.py`, `kf_face_check.py` |
| `65718d64`, `aaa16d62` | N4: a late-recovered take reaches qc-audit; Codex N4 F2-F4 | `src/muse_studio/core/late_result.py`, `lane_producer.py` (`reclassify_job`), `lane_intake.py` |
| `bca595fb` | read-only `stale_check` and Activity scan coverage stats | `headless_muse_client.py`, `late_result.py`, `pool_runner.py` |
| `4cbb7bd2` | audited stale close `lane intake --reconcile-stale` | `lane_intake.py`, `cli.py`, `lane_jobs.py`, `docs/muse/AFP_MUSE_LANE_CONTRACT.md` |
| `7002cd7f` | R5: wait cap on the submit-only wait | `lane_runner.py` |
| `2f6e7f3b` | H9: live close ships disabled; stale flags on other verbs are a usage error | `lane_intake.py`, `cli.py` |
| `bc85f8e0`, `f5347397`, `f20badf2` | stale review H1-H8, partial settle, dry-run DB copy | `lane_intake.py`, `headless_muse_client.py`, `late_result.py`, `cli.py` |
| `cb40abba` | R3: producer finished after its runner died is no longer held for ever | `lane_runner.py`, `lane_autopilot.py` |
| `91b5ca66` | R4, R6: a held item keeps its unread result; STOP_HELD follows one fresh check | `lane_autopilot.py` |
| `1a714d1b` | R1, R2: a delivered or dispatched batch never gets a NOT_SENT proof | `lane_intake.py` |

Tests: `tests/test_wp_s_{account_reroute,overdue_job,chain_refresh}.py`,
`src/muse_studio/tests/test_wp_s_chain_frame_face.py`.
`preprod*.py`, `director_wiring.py`, `scene_row_review.py`, `take_chaining.py` and `lane_plan.py` are untouched.

## Test commands

Run from the worktree (Git Bash):

```bash
PYTHONPATH="src;tests" D:/FilmStudio/.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider --tb=short <files>
```

- WP S files plus `test_kf_face_check.py` at `0cd75be3` content: `126 passed in 19.74s`.
- Focused lane and intake suite at `0cd75be3` content (exit 0):
  `1348 passed, 2 skipped, 2 warnings in 388.26s (0:06:28)`.
- At HEAD `1a714d1b` (R1/R2 included; code identical to the tree the first two runs tested):
  - reroute file: `62 passed in 12.63s`;
  - neighbours (`test_s2_lite_*`, `test_round_a_*`, `test_receipt_*`, `test_no_result_reconcile`, `test_late_result_intake`,
    `test_wp_s_late_ledger_intake`, `test_wp_s_stale_close`, `test_request_held_reconcile`, `test_i2_intake_parity`,
    `test_intake_child_utf8`, `test_s5_stills_intake`, `test_s1_intake_timing`, `test_broker_reconcile_audit`):
    `606 passed, 2 skipped in 215.20s (0:03:35)`;
  - focused list (lane runner/autopilot/QC/chaining/wave/halt suites plus the WP S files and the Muse tests
    `test_take_drift_take_v1`, `test_kf_face_check`, `test_wp_s_chain_frame_face`, `test_late_result_recovery`,
    `test_lane_reclassify`, `test_wp_s_late_ledger`, `test_late_result_discovery`, `test_wp_s_stale_check`):
    `1192 passed, 2 warnings in 209.10s (0:03:29)`. The 2 warnings are a `SyntaxWarning` in
    `tests/test_b7a_halt_resume_supervisor.py:238` that exists on base.
  - Together the last two runs cover every file of the focused list below.
- Next step (coordinator): decide on merge. The branch is mergeable only with `STALE_LIVE_CLOSE_ENABLED = False`
  (the shipped value); never turn it on. R1/R2/R3/R4/R6 have no independent Codex re-review (two-round cap used).

Focused suite files. Under `tests/`: `test_lane_runner.py`, `test_speed_t_wall_attr.py`, `test_s1_autopilot.py`,
`test_s1_cap_failfast.py`, `test_s1_qc_scope.py`, `test_s1_review_fixes.py`, `test_wp1_qc_async.py`,
`test_wp1_scheduler.py`, `test_m3_import_boundary.py`, `test_ap1_autopilot_fixes.py`,
`test_astra_post_merge_review.py`, `test_gate_rating_and_stale_audit.py`, `test_s1_chaining.py`,
`test_wave_scheduler_v1.py`, `test_late_result_intake.py`, `test_no_result_reconcile.py`,
`test_wp_s_account_reroute.py`, `test_wp_s_overdue_job.py`, `test_wp_s_chain_refresh.py`,
`test_a6_h1_design_writer_lock.py`, `test_b7a_halt_resume_supervisor.py`, `test_bench_report.py`,
`test_i2_intake_parity.py`, `test_intake_child_utf8.py`, `test_kf_check.py`, `test_lane_qc_parallel_v1.py`,
`test_receipt_identity_reconcile.py`, `test_receipt_status_reconcile.py`, `test_round_a_lane.py`,
`test_round_a_ledger.py`, `test_round_b_halt.py`, `test_s1_intake_timing.py`, `test_s2_lite_cli.py`,
`test_s2_lite_intake.py`, `test_s2_lite_prepare.py`, `test_s5_stills_intake.py`. Under `src/muse_studio/tests/`:
`test_take_drift_take_v1.py`, `test_kf_face_check.py`, `test_wp_s_chain_frame_face.py`.

## Item 0: the 3 held Muse accounts

No state was changed. All 3 leases are still held. sqlite was not edited and no lease was released without a receipt.

| Run / account / job | Evidence | Why no audited flag fits |
|---|---|---|
| ap5 / `acc_7b96073f` / `f9aed309c93e` | lane result `FAILED / SUBMITTED_NO_RESULT`; discover `NO_RESULT`, inconclusive ("nothing scanned") | no conclusive `no_result_check.json` |
| ap6 / `acc_39d43480` / `4e3494513d85` | no `lane_result.json` (prompt send OK 2026-11-26T16:02:34Z) | `recover-result` NOT_APPLICABLE; reclassify gives `RECLASSIFY_NO_RESULT`; both reconcile flags need a readable lane result |
| s2can3 / `acc_aecf92e2` / `693a394e7674` | discover `NO_RESULT`, inconclusive (`named_unresolved`) | the page dialog names 5 other batch ids, so evidence is withheld on purpose (L49 rule, not weakened) |

Retried on 2026-11-29 after the coordinator's go-ahead: same three outcomes, no state change. The reconcile flags
were not run. Command per job:

```bash
D:/FilmStudio/.venv/Scripts/python.exe -m muse_studio.pool_runner recover-result "D:/FilmStudio/projects/farmer25_s2/jobs/<job>" --discover
```

Broker state after (checked 2026-11-29, before the scratch run):

| Account | State |
|---|---|
| `acc_39d43480` | busy, lease `L-s2-ap6_video_0-video-acc_39d43480-1` `ACTIVE` |
| `acc_7b96073f` | busy, lease `L-s2-ap5_video_0-video-acc_7b96073f-1` `QUARANTINED_PENDING_RECONCILE` |
| `acc_aecf92e2` | busy, lease `L-s2can3-s2can3_video_0-video-acc_aecf92e2-1` `QUARANTINED_PENDING_RECONCILE` |

Re-checked after s4: the three leases are unchanged. s4 itself left no lease held: `acc_524d3622`, `acc_731af8bd`
(the overdue job's account, after the automatic reconcile) and `acc_993cd6c0` are `FREE` in the broker; no halt file.

Follow-up (coordinator or Owner decision): an audited close for a held job that has no conclusive discovery record or
no lane result. Later work on this branch built that close; it ships disabled (see "Item 0: audited stale close").

Broker re-read 2026-11-29 at the end of this work (read-only, by `acc_` id). Leases not final: `acc_39d43480` `ACTIVE`;
`acc_7b96073f` and `acc_aecf92e2` `QUARANTINED_PENDING_RECONCILE`. Accounts `ACTIVE`: `acc_39d43480` `acc_524d3622`
`acc_731af8bd` `acc_7b96073f` `acc_7e5b5970` `acc_aecf92e2` `acc_af885766`. Accounts `NEEDS_LOGIN`: `acc_1dd1bc12`
`acc_2d9dce62` `acc_55398715` `acc_993cd6c0` `acc_bcad6f3c` `acc_c336dd85`. `acc_55398715` changed from FREE to
NEEDS_LOGIN since the earlier read (not by this work).

## Scratch lane run

Runtime: annotated local tag `studio-rt-20261129-wps1` on `52b41298` (code equals `0cd75be3`; the later commit is
docs only), never pushed. Root `C:/Temp/wps_rt`, manifest sha256 `49fecec4cc64bde328eb68a61b036a86e05eb2b6c0d021f41c8daa828c6a995a`,
`studio runtime check` ok. A runtime outside the default root needs `STUDIO_RUNTIME_ROOT` in the autopilot process env
and in the spec env. All sends came from the tag; no film was touched.

Driver (outside the repo, `C:/Temp/wps_rt/drive/drive.py`): the same `run_autopilot(spec)` call as
`afp-film lane autopilot`, plus injected faults: the first 2 `take_chaining refresh` calls return `0xC0000142`, and one
video producer gets a short `producer_timeout_s` with the wait cap the runner derives from it. The dead account is
real (`acc_2d9dce62`, `NEEDS_LOGIN`). `wave_scheduler_v1` is on in the scratch film.

| Run | Film | Wall | Real sends | Outcome |
|---|---|---|---|---|
| s1 | `muse_wps_probe` | 47.6 s | 0 | all 6 `CAPPED`: `RUNTIME_UNAVAILABLE`. My config error (`STUDIO_RUNTIME_ROOT` unset) |
| s2 | `muse_wps_probe` | 131.6 s | 0 | all 6 `CAPPED`: `ACQUIRE_TAKE_REUSED` (defect N1) |
| s3 | `muse_wps_probe2` (fresh) | 363.4 s | 5 | finished unattended, `ITEMS_FLAGGED`: 3 PASS, 3 CAPPED; `held []`, `custody_open []`, no stop reason, final audit rc 0 |
| s4 | `muse_wps_probe3` (fresh) | 822.5 s | 4 | finished with no hand help, `ITEMS_FLAGGED`: 2 PASS, 2 FLAGGED; `held []`, `custody_open []`, no stop reason, final audit rc 0 |

s4 is the run that covers plan step 2 (4 shots, `max_attempts_per_shot` 2, `wave_size` 2). Driver exit 1 is only
`ok: false` / `ITEMS_FLAGGED`, a final result and not a stop. `MA_5_A` and `MA_5_C` PASS. `MA_4_B` and `MA_4_C`
were recovered and registered but are **not usable** (N4).
- **Overdue job.** `7b84c9d5ec3b` (`MA_4_B`, `MA_4_C`, `acc_731af8bd`) got an injected `producer_timeout_s` 110, wait cap
  55. The producer exited by itself (rc 1, 107.4 s, before the kill) with `FAILED / SUBMITTED_NO_RESULT`, children
  `AMBIGUOUS`. The job was held, the other shots went on, and it was never resent.
- **Automatic reconcile.** `reconcile.jsonl`: `recover-result --discover` rc 0 `RECOVERED` at 07:21:11Z (zip sha256
  starts `b40ce3ce`, unpack verified), then `lane intake --reconcile-late-result` at 07:21:25Z (`ok`, `ATTENTION`,
  `REGISTERED`, `qc_state DONE`). The hold cleared with no hand help.
- **Chain refresh.** 2 injected `0xC0000142`, third call real: rc 0, `applied ["MA_5_C"]` (`chain.jsonl` `tries: 3`), no
  stop. The ref `assets/chain/MA_5_A__36091bede206__t9700.png` is in the upload zip of the job that PASSed. A later
  refresh listed `MA_5_C` in `skipped_take_sent` and wrote nothing, so the applied ref stayed.
- **Fix (i) live again.** `acc_993cd6c0` stopped being `ACTIVE` during the run (real, not injected). Job `2128b5e1f0c7`
  (`MA_5_C`): `BLOCKED_NO_ACCOUNTS / ACCOUNT_NOT_ACTIVE`, 0 sends, refunded, replanned as `71ca7acd2ad8` on
  `acc_524d3622`, PASS. `acc_2d9dce62` (`NEEDS_LOGIN`) was routed around too.
- **No double send.** `sends_by_shot` over all lane results: `MA_5_A`, `MA_5_C`, `MA_4_B`, `MA_4_C` once each (total 4,
  same as the run counter).
- **Not covered.** Fix (ii) did not run live: the chain frame went out as an extra reference, and the first frame was the
  designed keyframe. Its proof is the unit test. The kill at `producer_timeout_s` did not happen either (the wait cap
  ended the producer first, which is what the fix intends).
- **Limit.** `reconcile_held` runs only between rounds. The job was held at about 07:13Z and first reconciled at
  07:21Z, about 8 minutes later, not `reconcile_settle_s` (300 s). The round has to end first.
- Fault note: the overdue timeout is injected by the driver (`WPS_OVERDUE_S=110`). s3 used 230 and the job finished
  before it.

Evidence: `C:/Temp/afp_films/muse_wps_probe3/_autopilot/wps_s4/` (`autopilot_state.json`, `reconcile.jsonl`,
`chain.jsonl`), `C:/Temp/muse_wps_probe3/jobs/`, `.../qc_audit_report.json`, `C:/Temp/wps_rt/drive/s4_driver.log` and
`s4_result.json`.

s3 in detail (6 shots, `max_attempts_per_shot` 1, `wave_size` 2):
- **Dead account.** `acc_2d9dce62` was refused at acquire (`NO_ACCOUNT_LEASE ... NEEDS_LOGIN`); the wave took another
  account.
- **Fix (i) ran live, not injected.** `acc_55398715` was FREE at pre-flight but its Muse session was dead. Job
  `adc7bbd80c3a` (`MA_5_C`) returned `BLOCKED_NO_ACCOUNTS / ACCOUNT_NOT_ACTIVE` with 0 sends. The attempt was refunded
  (`refused_unsent: 1`), the account went to `inactive_accounts`, and the shot was replanned as `MA_5_C_v2_t1` on
  `acc_731af8bd`, sent once, PASS.
- **Same account, other refusal shape.** Job `98e7e7a52d8c` (`MA_5_A`) returned `NEEDS_LOGIN` after the attempt was
  recorded. Intake settled it `NOT_SENT` (`LANE_NOT_SENT_PROVEN_SETTLED`), but the shot was `CAPPED` (defect N3).
- **No double send.** `sends_by_shot` over all lane results sums to 5, at most 1 per shot. The run counter says 6
  because it counts `MA_5_A`, which never reached Muse.
- **Chain refresh.** 2 injected `0xC0000142`, third call real, rc 0 (`chain.jsonl` `tries: 3`), no stop. The chain ref
  was **not** applied in s3: `MA_5_A` was `CAPPED`, so `MA_5_C` was released and sent unchained. The next refresh listed
  it in `skipped_take_sent` because the refused batch had the same `input_digest`.
- **Overdue job: NOT exercised.** The chosen job `a449918a743e` finished rc 0 in 124.9 s, under its 230 s kill; its
  render wait (80 s) was under the 115 s cap.
- The other 2 `CAPPED` shots are QC verdicts (`IDENTITY_DRIFT`) with one attempt allowed.

Evidence: `C:/Temp/afp_films/muse_wps_probe2/_autopilot/wps_s3/`, `C:/Temp/muse_wps_probe2/jobs/`,
`C:/Temp/wps_rt/drive/s3_driver.log` and `s3_result.json`.

## N4: late-recovered takes reach qc-audit

Test first: a recovered take went through `qc-audit` and was rejected `LANE_CUSTODY_AMBIGUOUS`; after the fix it is
accepted. `reclassify_job` now resolves the job-dir ledger rows of proven `RESULT` children with evidence (batch id,
result zip sha256), never a bare flip, and keeps any `ineligible_reason`. Codex N4 review: F2-F4 fixed (`aaa16d62`:
slot/shot id gate, one evidence set on a rerun, settle after rejudge); F1 (A to B to A design revert) accepted as the same
exposure as the in-time RESOLVED path.
- Tests: `500 passed in 144.93s` and `13 passed in 12.80s` (N4), `55 passed in 10.78s` (Codex N4 fixes).
- Limit: jobs recovered before the fix (scratch job `7b84c9d5ec3b`) stay as they are; no live proof of a take passing
  qc-audit after a real recovery.

## Item 0: audited stale close (`lane intake --reconcile-stale --operator ID [--dry-run]`)

**It ships disabled.** `STALE_LIVE_CLOSE_ENABLED = False` (`lane_intake.py` ~102). `--dry-run` works and reports what it
would do. A live close is refused with a clear message. The gate is coverage-only: lease held at least 48 h, broker books
hold no result, nothing delivered anywhere in the job dir, a `stale_check.json` at most 2 h old with no candidate task,
equal known page/host UTC offsets, and a complete clean Activity read reaching back at least 1 h before the first send and
showing no task made since it. A send that did create a task stays held by design. An "Error task" is no evidence
(removed after Codex round 1).

Codex stale round 1 (at `4cbb7bd2`): High, keep it OFF. H1/H2 `f5347397`; H3 `f20badf2`; H4/H5 `f5347397` + `f20badf2`;
H6 `f20badf2`; H7/H8 `bc85f8e0`; H9 `2f6e7f3b`; mediums (partial settle, dry-run DB, zip download contract) fixed.
Codex stale round 2 (at `f20badf2`, astra high, read-only): verdict "there is a High in scope; keep
`STALE_LIVE_CLOSE_ENABLED = False`". H1, H2, H4, H9 closed. Still open, all behind the disabled flag (decision, per the
agreed stop rule: no third round, no live close):

| Open | What |
|---|---|
| a | A task already read can be lost: expanding a group re-reads `items` before they reach `seen` (`headless_muse_client.py` ~1372, 1399-1426). The row-loss pattern is on base `147aab6d` too and affects recovery discovery |
| b | The scanner starts at the current viewport and only scrolls down; "no scroll container" looks like the end of the list (`list_end=True`); a never-mounted newer date group stays invisible |
| c | The broker records `RECONCILE_RESULT` / `RECONCILE_LATE_RESULT` in `child_audit`; AFP checks only `CHECK_GO` and accepts a SETTLED spent>0 child as no result |
| d | Race: another writer settling a child at spent 0 between the read and the broker settle is skipped and reported ok |
| e | A newer `recover-result --discover` that sees the task running does not invalidate an earlier clean `stale_check.json` (< 2 h) |
| f | The clock check compares offsets at scan time only; row times use the host zone, so DST differences are not covered |
| g | Stills: keyframe media under `job_dir/recovered/keyframes/` is not detected as delivered |
| h | Lock: an unlocked write path exists if `job_dir.is_dir()` is false and the dir is restored later (`late_result.py` ~152-169, 361-365) |
| i | Medium: a partial settle is reported only on the `--reconcile-stale` call; a plain retry hits "already intaken" and exits 0 while the lease is held. The Python API `intake_job(dry_run=True, reconcile_stale=True)` without a store opens the real `JobStore` |

Tests: Muse `test_wp_s_stale_check.py` `27 passed in 4.17s`; stale close `58 passed in 15.90s`, then `98 passed in
26.76s`, `108 passed in 38.10s`; neighbours `345 passed in 98.87s`.

**The three real cases (nothing was closed, broker unchanged).** Real `recover-result --stale-check` with the branch code
on 2026-11-29 about 12:20Z:
- s2can3 `farmer25_s2:s2can3_video_0:video:acc_aecf92e2` (batch `693a394e7674`): Activity read 55 items, 12 rounds, list end
  NOT reached; one item names the batch: badge Error, "Failed to find 693a394e7674 result files". The send did create a
  task, so it is held by design. The 5 other batch ids on the page are not evidence about this job. Clock check: row
  "1:15 am" Nov 27 matches the send (-4.84 s).
- ap5 `farmer25_s2:ap5_video_0:video:acc_7b96073f` (`f9aed309c93e`): 26 items, list end reached, nothing named, newest task
  11-26 14:22Z, send 15:30:50Z: no task after the send. This is the one case the coverage gate would have closed (dry run
  `would_close`, lease age 247891 s), but the live close is disabled.
- ap6 `farmer25_s2:ap6_video_0:video:acc_39d43480` (`4e3494513d85`): `recover-result` found a result zip (798 bytes, receipts
  only): "media.generate_video upstream unavailable (HTTP 502); no MP4 produced". There is no `lane_result.json`, so there
  is no ingest route and the lease stays held. Side effect: the zip is now in the batch dir. Gap: ingesting a
  failure-only result zip into the job record does not exist.

Broker (read-only): the three leases are still held (`acc_39d43480` ACTIVE lease; `acc_7b96073f` and `acc_aecf92e2`
QUARANTINED_PENDING_RECONCILE). The dry-run results above are not proof now: the check records are older than 2 h.

## Items 3 and 4

**Item 3 (overdue reconcile timing).** `reconcile_held` runs only between rounds, so a held job is first looked at after
the round ends (s4: held about 07:13Z, reconciled 07:21Z, about 8 min, not 300 s). Moving it into the round loop is not
small: it runs `pool_runner` / `lane intake` subprocesses and touches the held/custody state that the waves use. Not done
(scope freeze). Cost: up to one round of extra wall time per overdue job. R4/R6 (`91b5ca66`) fixed the end of that path:
a held item at its last attempt is looked at once more before `STOP_HELD`.

**Item 4 (`acc_993cd6c0`).** The headless re-login did not recover it. It was parked `NEEDS_LOGIN` through the audited CLI
and the coordinator was told. `acc_55398715` is FREE in the broker but its registry state says "session expired, lane mode
never logs in" (routed around by fix (i)).

## Codex round 2 (reviewed `65718d64`, `WP_S_codex_out_r2.md`)

| Id | Finding | Result |
|---|---|---|
| R1 High | a `<batch>_result.zip` in the batch dir, or `integrity_failed/` media, still got a NOT_SENT proof (PREPARING and broker-final branches) and a reroute | Fixed `1a714d1b`: `discover` records `result_zips` (names ending `result.zip`; the `_handoff.zip` input is not one); one helper `_delivery_evidence` serves the PREPARING proof and the broker-final branch |
| R2 High | broker final NOT_SENT + PENDING_SEND attempt + dispatch receipt closed the child NOT_SENT and the autopilot could re-pick the shot | Fixed `1a714d1b`: the broker-final branch runs `_send_traces`; any trace gives AMBIGUOUS `CONTRADICTION_NOT_SENT_WITH_EVIDENCE`, so the shot is held. Limit: a runner that died between PENDING_SEND and its RESOLVED mark, with an operator-settled broker NOT_SENT, is now held (fail closed) |
| R3 | producer that finished after its runner died stayed held for ever | Fixed `cb40abba`. Limit: still held if its pid was never recorded, it left no `lane_result.json`, or a kill failure was observed |
| R4 | a held item at its last attempt could end `CAPPED` / `ITEMS_FLAGGED` before its reconcile pass | Fixed `91b5ca66` |
| R5 | wait cap missing on the submit-only wait | Fixed `7002cd7f`. Not built: reopening `LANE_RESULT_MISSING` in the late / no-result reconcile (scope freeze) |
| R6 | `STOP_HELD` could fire before one fresh check | Fixed `91b5ca66` |

Tests (failing first each time): R3 `379 passed in 33.87s`; R4/R6 `589 passed in 59.10s`; R5 `297 passed in 22.20s`;
H3-H6 and dry run `286 passed in 53.75s`, `115 passed in 42.59s`, `293 passed in 56.13s`.

## Codex review

- Round 1 (`gpt-6.2-astra`, high, HEAD `9f87bae7`): 5 High, 9 Medium.
  - H1 runner could reroute despite send evidence. H2 an extra lane child or a halted result passed the batch proof.
    H3 the ledger could change between the proof and the commit. H4 own-process journal held a job forever.
    H5 job left `ADMITTED` after a runner crash.
  - All 5 fixed in `0cd75be3`. Red before the fix: overdue file 13 failed / 12 passed, then 25 passed; the reroute
    tests failed (no proof marker, halted and extra-child results settled `NOT_SENT`, a late ledger attempt accepted).
  - Mediums fixed: M5 (two reroutes took the same wave id), M9 (chain directory matched case-insensitively), and
    the margin part of M6. M5 and M9 each had a failing test first.
- Round 2 (`gpt-6.2-astra`, high, at `65718d64`): R1-R6, all fixed, see "Codex round 2". The stop rule "no High in
  scope" was not re-checked after the fixes: R1/R2 and R3/R4/R6 have no Codex re-review.
- N4 custody pre-review: F1-F4, see "N4".
- Stale close, rounds 1 and 2: High both times, see "Item 0: audited stale close".

## Open defects and limits

Line numbers refer to `9f87bae7`.

| Id | Defect | Where |
|---|---|---|
| M1 | with `max_sends=1`, a refunded shot is still counted until `after_round`, giving `AUTOPILOT_BUDGET` | `lane_autopilot.py` ~1233, ~1706, ~2407 |
| M2 | `spec_takes_v1`: two refused takes refund only one attempt | `lane_autopilot.py` ~1222, ~1925, ~1944 |
| M3 | an inactive account can return through the `_plan_accounts` `or accts` fallback; `inactive_accounts` is lost on a crash; `_stale_probe` probes are not excluded | `lane_autopilot.py` ~1969, ~2371, ~2410, ~2513 |
| M4 | `dep_policy="done"` dependents keep the failed original as a dependency, so the sweep skips them | `lane_runner.py` 912, 817, 2167 |
| M6 rest | a malformed pre-existing `MUSE_WAIT_CAP_S` blocks the safe cap; the client applies the cap to non-lane callers too; an operator override is cut; the cap does not cover setup and upload time | `lane_runner.py` 2094; `headless_muse_client.py` 522, 863, 884 |
| M7 | after a park, a shot may already be in a wave while the refresh reports it as waiting | `lane_autopilot.py` ~1498, ~1565 |
| M8 | "two failed rounds" can be two picks in the same round | `lane_autopilot.py` ~1509, ~2689; `tests/test_wp_s_chain_refresh.py` 54 |

Found by the scratch runs. None is introduced by this branch; none is fixed here. Line numbers refer to `0cd75be3`.

| Id | Defect | Where |
|---|---|---|
| N1 | after a refusal before any film-ledger attempt (s1: PREPARE failed), a later autopilot run of the same film reuses `<shot>_v1_t1`, which the broker already holds as a burned child key: every such shot is `CAPPED` `ACQUIRE_TAKE_REUSED` and needs hand help | `lane_autopilot.py` ~1760 (version from film ledger and run state only); `broker.py` ~1126 (child keys per film) |
| N2 | a run-level PREPARE fault (`RUNTIME_UNAVAILABLE`) caps every shot instead of stopping the run once | autopilot settle of `PREPARE_FAILED` |
| N3 | `NEEDS_LOGIN` after the attempt is recorded, proven `NOT_SENT` by intake, still counts as sent and as an attempt (`sent_any = bool(jd)`, same as base for this case): with `max_attempts_per_shot` 1 the shot is `CAPPED` `NOT_REGISTERED` and is not re-routed. Same class as item (i), other refusal path | `lane_autopilot.py` ~1205, ~1247 |

**N4: a late-recovered take never passes QC** (found by s4). **FIXED in `65718d64` / `aaa16d62`; this paragraph is the
original finding, kept for the record. See "N4: late-recovered takes reach qc-audit".**
- After recovery, `jobs/7b84c9d5ec3b/lane_result.json` says `COMPLETED / ALL_SLOTS_RESULT` with both children
  `RESULT`, and the film ledger rows are `RESOLVED / RESULT_RECEIVED`. The job-dir ledger
  `unconfirmed_submissions.json` still says `UNCONFIRMED`, `result_eligible: false` for both.
- `qc-audit` then rejects both: `LANE_CUSTODY_AMBIGUOUS`, "submission still UNCONFIRMED in batch 7b84c9d5ec3b"
  (`src/muse_studio/cli.py` `_lane_custody_block`). The autopilot ends them `FLAGGED RECONCILED_NO_VERDICT`
  (`_consume_reconciled`). Picture quality of the two clips was not judged.
- Not caused by this branch: the gate and the `RECONCILED_NO_VERDICT` path are in base `147aab6d`, the branch does not
  change `cli.py`, `late_result.py` or `lane_producer.py`, and `late_result.py` never writes that ledger
  (`reclassify_job` docstring: "The job-dir ledger is read, never written").
- Where the gap is: the lane contract (`docs/muse/AFP_MUSE_LANE_CONTRACT.md`, "After the record") says the lane's own
  progress, `RESULT_RECEIVED` included, lives in the job-dir ledger only. The late-recovery path does not record it
  there. The QC rule works as written (`test_custody_block_rules` pins that `UNCONFIRMED` blocks).
- Suggested fix (done as described in the N4 section): `late_result.recover_job` / `reclassify_job` resolve the rows of proven `RESULT` children,
  as `parallel_pool_engine.py` ~1927 does in a normal run, keeping any `ineligible_reason`. It changes custody records,
  so it needs a Codex pre-review.
- Missing check: `tests/test_late_result_intake.py` covers intake only. No test runs a recovered take through
  `qc-audit`. (Added with the fix.)
- I know of no supported hand route: `promote-take` also refuses a take without lane custody
  (`test_promote_take_refuses_a_take_without_lane_custody`). What a later run does with these two shots was not tested.

Limits:
- The broker settle-not-sent runs before the film-ledger lock. If an attempt appears in that window, the broker child
  stays `NOT_SENT` while the job is held `AMBIGUOUS`. The job is not resent by intake.
- `refused_unsent` is not stored. A repeated intake ("already intaken") gives no reroute (fail closed).
- A producer that is killed with no `lane_result.json` stays held (the ap6 case above).
- The outage resend id (`_o<n>`) has the same unreserved-id window as M5. It is older than this branch and unchanged.
