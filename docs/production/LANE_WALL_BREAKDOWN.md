# Lane wall breakdown — farmer25 redo (WP-S1 part 1)

Source: `projects/farmer25/TIMINGS.jsonl` rows from 2026-11-24T13:00Z (read-only), the per-wave
`films/farmer25/_lane_logs/*/runner_state.json` and the acquire outputs. To reproduce:
`python tools/lane_wall_breakdown.py projects/farmer25/TIMINGS.jsonl --since 2026-11-24T13`.
"Sum" adds every row. "Union" counts overlapping parallel lanes once.

The lanes were active for **5.95 h** of a **11.97 h** span. The other ~6 h had no lane running: that is
agent time between waves (review, promote, re-plan), which part 3 (autopilot) removes.

| Stage | Rows | Sum min | Union min | Note |
|---|---:|---:|---:|---|
| producer (send + Muse wait + download) | 68 | 361.7 | 207.8 | video median 331 s, max 1859 s; stills median 124 s |
| intake (whole step) | 68 | 257.8 | 179.1 | stills 180.5 min over 14 intakes; video 77.3 min over 54 |
| ↳ qc-audit inside intake | — | 211.3 | — | stills 164.3 min (**91 % of stills intake**), video 47.0 min |
| qc-audit lock wait failures (EXIT_3) | 13 | 130.0 | 67.6 | 600 s waits each (cut to 90 s later by T4) |
| qc-audit OK runs | 25 | 64.2 | 63.5 | cached steady state 16-107 s; cache-miss re-evaluations 1132 s and 1408 s |
| wait BUSY (lease ACTIVE on the account) | 333 | 338.6 | 102.7 | parallel lane runs competing for the same accounts |
| spec (re-run on every retry) | 538 | 99.9 | 57.5 | ~12 s each; vid4_a_o1 ran spec 92 times |
| acquire | 530 | 37.0 | 27.0 | 458 refused: 334 busy, 60 cooldown, 34 quarantined, 15 shot-version unresolved |
| wait WAIT / reprobe / prepare | 88 | 40.7 | 25.9 | |

Stills intake: median 639 s, p90 1812 s, max 1816 s. That is about **4.5× the stills render**
(producer median 124 s). Two typical cases:
- 633 s = a 600 s project-lock wait + ~34 s of work;
- 1815 s = a 1408 s whole-project re-evaluation (cache miss) + ~400 s of other steps (kf_check etc.).

## Where the wall goes (per wave)
1. **Intake qc-audit is project-wide.** Every intake re-audits all of the film's shots (~600 clips, 113 MB of
   verified clips), so it waits for the project lock behind other lanes' audits. One cache miss re-evaluates
   hundreds of clips for a wave that delivered 6. → part 2: wave-scoped audit, full audit off the critical path.
2. **Fixed 1800 s step timeout.** It hides runaway audits: a stuck audit holds the wave for 30 min.
   → part 2: a timeout sized to the wave.
3. **Idle time between waves (~6 h of 12 h)** and parallel runs fighting over leases (BUSY + spec re-runs ≈ 160 min
   union). → part 3: one autopilot runner per film, no agent between waves.
4. **3C probe cross-check (2026-11-25, P3C_REPORT.md):** intake + qc-audit 1.7-5.3 min per wave, the largest single
   slice of wave 1; the Muse producer ~1.4 min per slot when batched. One acquire was lost to a budget double count
   (fixed here: `broker_api._with_lane_aliases`) and one to a stale quota probe (autopilot re-probe, WP_PLAN 3C (2)).

## New timing rows (this WP)
`lane intake` now writes one schema-1 row per step to the film's `timings.jsonl`, so the next breakdown needs no
reconstruction:

| stage | covers |
|---|---|
| `intake_stage` | discover + copy the lane's files to staging |
| `intake_design_check` | Muse design check of the delivered results |
| `intake_commit` | the commit under `film_lock` + `film_ledger_lock` (includes the lock waits) |
| `intake_qc` | the qc-audit child (`wait_reason=QC_LOCK_BUSY` on exit 3) |
| `intake_ui` | the UI projection child |
| `intake_kf_check` | stills keyframe check (`resend` = count to resend) |

Muse's own `qc_audit` row and the runner's `lane_*` rows (spec, acquire, prepare, producer, intake, wait with its
reason, reprobe, outage, canary, disk) were already logged and are unchanged.

## Wave barrier and agent gap (coordinator addition A, farmer25 since 2026-11-24T13Z)
- Muse returns one result zip per batch, so the finish time of each item inside a batch is not observable. The
  barrier inside a wave shows as render_wait by batch size. Video, median s (waves): n1 248 (22), n2 393 (3),
  n3 157 (9), n4 86 (1), n5 199 (5), n6 406 (11). A 6-shot wave costs about 1.6× a 1-shot wave, not 6×. Keep waves
  full; there is no per-item streaming gain inside one batch.
- The barrier that costs wall time sits **between** waves. For a shot, the time from the end of its still's intake to
  the first video send was: n 9, median **25 min**, p90 **63 min**, max 63. This is the stills-round barrier plus
  the agent turn. The autopilot's streaming feed removes it: a shot's video wave is queued as soon as its still
  passes kf_check and is promoted.
- Producer end → intake end per wave: median 0.5 min, p90 10.7 min (part 2 targets the tail).

## Sleep / poll / timeout audit on the lane path (addition C)
| where | value | waits for | decision |
|---|---|---|---|
| lane_runner.py:297-310 producer `_step` | no timeout | the Muse producer | gap (GAPS_FOUND): a hung producer holds a lease forever |
| lane_runner.py:489-498, :530 `cond.wait` | ≤ 5 s | the next ready wave / notify | keep (woken by notify) |
| lane_runner.py:1487, 1529-1538 collect | 1, 30, 60, then **180 s** forever (`collect_interval_s`) | an async job (4-8 min) | autopilot plans use 60 s (a cheap read-only poll); runner default unchanged (invariant 2) |
| lane_runner.py:1482 collect deadline | 3600 s | async job | keep |
| lane_runner.py:1490 recover-result `--wait-s` | 45 s | a late result | keep |
| lane_runner.py:1390 intake retry | `backoff_s` 60 × `intake_retries` 2 | a lock / transient | keep |
| lane_runner.py:998 outage resend | 120 × (n+1) s | an outage | off in autopilot plans (`outage_resend_max: 0`); the autopilot circuit breaker replaces it |
| lane_runner.py:1543 busy backoff | min(12 × 2^(k-1), 60) s | a free account | keep |
| lane_runner.py:1698-1704 wait cap | `max_wait_s` 600 | cooldown / quota | keep |
| `max_park_s` 86400, `max_account_waits` 60, `submit_wait_s` 90, `reprobe_after_s` 18000 | | | keep |
| lane_intake.py:116 claim TTL | 3600 s | a crashed intake | keep |
| lane_intake.py:96 NO_RESULT min age | 7200 s | a send that returned nothing | keep (D29c evidence rule) |
| lane_intake.py:117 step timeout | 1800 s; scoped `qc_scoped_timeout(n)` (:133-140) | qc-audit | part 2 |
| lane_intake.py:121 QC lock wait | 90 s | the project lock | keep |
| lane_intake.py:123-124 halt resume / clear | 180 s | halt | keep |
| lane_intake.py:188-189 design check / recheck | 120 / 30 s | Muse design check | keep |
| lane_intake.py:1882 `film_lock` | 30 s | the film lock | keep |
| broker.py:96-98 relogin / probe age | 7200 / 21600 s | account health | keep |
| broker.py:106-107 QUOTA_OUT backoff | 7200 s, cap 86400 | quota reset | keep |
| headless_muse_client.py:493-505 render budget | video max(600, min(2400, 300+240n)) s; stills max(300, min(900, 180+150n)) | the render | keep (ceiling, polled every 2.5 s at :856-863) |
| headless_muse_client.py:48-55, :833 upload settle | min(90, 3 + 4 s/MB) blind sleep | the attachment upload | **keep**: `set_input_files` returns before the upload ends and the client has no readiness signal before send (`_find_attachment_card` ~:615 is the result card). A replacement cannot be proven without real sends; gap line added |
| headless_muse_client.py:996 `expect_download` | 90 s | the result download | keep |
| goto 45 s, 2-3 s settles, `_wait_for_card` 2 s up to 6 s, activity pause 2.5 s | | page events | keep |

No fixed wait on the path is longer than the event it waits for, except the 180 s collect interval against a
4-8 min job (about 90 s lost on average per wave). Autopilot plans use 60 s.

## AMBIGUOUS, disk and T0 (coordinator additions 2 and 4)
- **AMBIGUOUS.** The farmer25 ledger has 51 AMBIGUOUS transitions in attempt history (1227 RESOLVED). Broker
  `child_audit` shows 25 audited reconciles across films: RECONCILE_REQUEST_HELD 13, RECONCILE_LATE_* 6,
  RECONCILE_RESULT 3, RECONCILE_NO_RESULT 3. `account_history` has **0** account quarantines; 3 farmer25 leases
  carry an AMBIGUOUS/quarantine note. Every AMBIGUOUS was cleared by a manual (agent) reconcile, never by an account
  quarantine. The autopilot runs the same reconcile automatically (WP_PLAN part 3, A2).
- **Disk.** Files written on D: in the last 21.2 h (unique inodes, junctions skipped): worktrees 1.4 GB, batch zips
  1.2 GB, MASTER_OUTPUT 1.15 GB, film-work runtime tags 0.6 GB, takes 0.26 GB. That is about **0.23 GB/h** in
  total; the lane's own intermediates (handoff + result zips) are **0.06 GB/h**. The ~6 GB/h peak was not seen in this
  window: it comes from master builds (`MASTER_OUTPUT/_build_*`, ~190 MB per master plus ~35 MB stems each) and
  worktree copies, which are outside the lane. Result zips are hardlinked (nlink 2), so deleting one link frees
  nothing.
- **T0 frame size.** First frames in the film job dirs are 2048x1152 (337), 1280x720 (41), 1920x1080 (22), but every
  PNG inside the handoff zips is 1280x720 (103 of 103): `batch_packager.py:22` `T0_TARGET_SIZES` already normalises
  16:9 to 1280x720 before handoff. Output clips are 1280x720. **No change.**
