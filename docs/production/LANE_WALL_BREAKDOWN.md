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
